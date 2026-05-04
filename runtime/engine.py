"""
runtime/engine.py
-----------------
Synchronous execution engine for Multi-Agent Orchestrator Core v2.

    Runtime decides. Orchestrator executes. Ledger records.

The engine receives a DecisionResult from the Decision Runtime Core and
executes the authorized flow.  It never produces decisions internally.

Supported node types
--------------------
runtime_decision_reference
                — copy runtime payload values into context and advance
condition       — lightweight execution branching (not business-rule evaluation)
action          — dispatch a Task and suspend the instance (WAITING)
human_gate      — suspend for human input; resumed via HumanApprovedEvent /
                  HumanRejectedEvent
boundary        — route based on runtime-provided boundary result (v2) or
                  expression fallback (v1 legacy only)
decision        — [DEPRECATED v1] static context writes; use
                  runtime_decision_reference in new flows

All other types raise :class:`UnsupportedNodeTypeError`.

Public API — v2
---------------
start_from_decision(flow, decision_result, context, *, dispatcher, emitter)
                                                        -> ExecutionInstance
resume(flow, instance, event, *, dispatcher, emitter)   -> ExecutionInstance

Public API — v1 (deprecated)
-----------------------------
start(flow, context, *, dispatcher, emitter)            -> ExecutionInstance

Trace events emitted
--------------------
flow.started          — instance created, execution about to begin
execution.authorized  — flow authorized by Decision Runtime Core (v2 only)
flow.succeeded        — all nodes completed inline
flow.waiting          — an action/human_gate suspended the instance
flow.failed           — an exception or failure event halted the instance
flow.resumed          — resume() called on a WAITING instance
node.started          — a node began executing
node.succeeded        — a node completed successfully
node.waiting          — action/human_gate node suspended (WAITING state)
node.failed           — a node raised or received a failure event
action.dispatched     — a Task was dispatched by an action node
boundary.triggered    — a boundary node evaluated (payload: next_id)
human_gate.approved   — a HumanApprovedEvent was processed
human_gate.rejected   — a HumanRejectedEvent was processed
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Union

from dsl.compiler import FlowDefinition, NodeDefinition
from execution.dispatcher import DispatcherProtocol
from nodes.action import action as action_node
from nodes.decision import boundary as boundary_node
from nodes.decision import condition as condition_node
from nodes.decision import decision as decision_node
from nodes.decision import human_gate as human_gate_node
from nodes.decision import runtime_decision_reference as runtime_decision_reference_node
from runtime.decision_result import DecisionResult
from runtime.models import ExecutionInstance, NodeExecutionState, NodeState
from runtime.resume import (
    HumanApprovedEvent,
    HumanRejectedEvent,
    TaskCompletedEvent,
    TaskFailedEvent,
)
from trace.emitter import TraceEmitterProtocol
from trace.model import TraceEvent

# Internal sentinel returned by _execute_node when the instance should suspend
_WAIT = object()

# Union type for all accepted resume events
ResumeEvent = Union[TaskCompletedEvent, TaskFailedEvent, HumanApprovedEvent, HumanRejectedEvent]


# ---------------------------------------------------------------------------
# Internal runtime metadata carrier
# ---------------------------------------------------------------------------

@dataclass
class _RuntimeMeta:
    """Carries Decision Runtime Core correlation ids through the engine internals."""
    decision_id:      str
    trace_id:         str
    selected_flow_id: str


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class UnsupportedNodeTypeError(NotImplementedError):
    """Raised when the engine encounters a node type it cannot handle.

    Attributes
    ----------
    node_type:
        The unsupported type string.
    node_id:
        The id of the node that triggered the error.
    """

    def __init__(self, node_type: str, node_id: str) -> None:
        super().__init__(
            f"Node type {node_type!r} is not supported by this engine "
            f"(node_id={node_id!r}).  "
            "Supported types: action, boundary, condition, decision (deprecated), "
            "human_gate, runtime_decision_reference."
        )
        self.node_type = node_type
        self.node_id = node_id


class InstanceMismatchError(ValueError):
    """Raised when a resume event's instance_id does not match the instance.

    Attributes
    ----------
    event_instance_id:
        The ``instance_id`` carried by the event.
    instance_id:
        The ``instance_id`` of the target ``ExecutionInstance``.
    """

    def __init__(self, event_instance_id: str, instance_id: str) -> None:
        super().__init__(
            f"Event instance_id {event_instance_id!r} does not match "
            f"ExecutionInstance.instance_id {instance_id!r}."
        )
        self.event_instance_id = event_instance_id
        self.instance_id = instance_id


class NodeNotWaitingError(ValueError):
    """Raised when resume targets a node that is not in WAITING state.

    Attributes
    ----------
    node_id:
        The id of the node that was targeted.
    actual_state:
        The node's current :class:`~runtime.models.NodeState`.
    """

    def __init__(self, node_id: str, actual_state: NodeState) -> None:
        super().__init__(
            f"Node {node_id!r} is not in WAITING state "
            f"(current state: {actual_state!r})."
        )
        self.node_id = node_id
        self.actual_state = actual_state


class FlowMismatchError(ValueError):
    """Raised when a DecisionResult authorizes a different flow than the one provided.

    The Decision Runtime Core selects a specific flow.  Executing a different
    flow would bypass the runtime's authorization.

    Attributes
    ----------
    flow_id:
        The ``flow_id`` of the :class:`~dsl.compiler.FlowDefinition` passed
        to :func:`start_from_decision`.
    selected_flow_id:
        The ``selected_flow_id`` carried by the
        :class:`~runtime.decision_result.DecisionResult`.
    """

    def __init__(self, flow_id: str, selected_flow_id: str) -> None:
        super().__init__(
            f"Flow id {flow_id!r} does not match "
            f"DecisionResult.selected_flow_id {selected_flow_id!r}. "
            "The Decision Runtime Core authorized a different flow. "
            "Execute only the flow the runtime selected."
        )
        self.flow_id = flow_id
        self.selected_flow_id = selected_flow_id


# ---------------------------------------------------------------------------
# Public API — v2
# ---------------------------------------------------------------------------

def start_from_decision(
    flow: FlowDefinition,
    decision_result: DecisionResult,
    context: dict[str, Any] | None = None,
    *,
    dispatcher: DispatcherProtocol | None = None,
    emitter: TraceEmitterProtocol | None = None,
) -> ExecutionInstance:
    """v2 entrypoint.  Execute a flow authorized by the Decision Runtime Core.

    Validates that *flow* matches the runtime's selection, injects runtime
    metadata into the execution context, emits an ``execution.authorized``
    trace event, then runs the execution loop.

    The orchestrator does not construct decisions here.  It executes them.

    Parameters
    ----------
    flow:
        Compiled :class:`~dsl.compiler.FlowDefinition` to execute.  Its
        ``flow_id`` must match ``decision_result.selected_flow_id``.
    decision_result:
        The :class:`~runtime.decision_result.DecisionResult` produced by the
        Decision Runtime Core.  This is the sole source of decision authority.
    context:
        Optional initial execution context.  A shallow copy is stored on the
        instance.  ``"__runtime__"`` is a reserved key injected automatically.
    dispatcher:
        Required when the flow contains ``action`` nodes.
    emitter:
        Optional trace sink.

    Returns
    -------
    ExecutionInstance
        ``status`` is one of ``SUCCEEDED``, ``WAITING``, or ``FAILED``.

    Raises
    ------
    FlowMismatchError
        If ``flow.flow_id != decision_result.selected_flow_id``.
    UnsupportedNodeTypeError
        If a node with an unsupported ``type`` is encountered.
    ValueError
        If an ``action`` node is reached but *dispatcher* is ``None``.
    """
    if flow.flow_id != decision_result.selected_flow_id:
        raise FlowMismatchError(flow.flow_id, decision_result.selected_flow_id)

    rt = _RuntimeMeta(
        decision_id=decision_result.decision_id,
        trace_id=decision_result.trace_id,
        selected_flow_id=decision_result.selected_flow_id,
    )

    now = datetime.now(tz=timezone.utc)
    ctx = dict(context) if context else {}
    # Inject a JSON-serializable snapshot of the runtime data for node use.
    # Reserved key; nodes read from here; they do not write to it.
    ctx["__runtime__"] = {
        "decision_id":      decision_result.decision_id,
        "trace_id":         decision_result.trace_id,
        "selected_flow_id": decision_result.selected_flow_id,
        "outcome":          decision_result.outcome,
        "boundary_results": dict(decision_result.boundary_results),
        "payload":          dict(decision_result.payload),
    }

    instance = ExecutionInstance(
        instance_id=str(uuid.uuid4()),
        workflow_id=flow.flow_id,
        created_at=now,
        updated_at=now,
        status=NodeState.RUNNING,
        context=ctx,
    )

    _emit(emitter, instance.instance_id, None, "flow.started",
          {"workflow_id": flow.flow_id}, rt=rt)
    _emit(emitter, instance.instance_id, None, "execution.authorized", {
        "decision_id":      decision_result.decision_id,
        "trace_id":         decision_result.trace_id,
        "selected_flow_id": decision_result.selected_flow_id,
        "outcome":          decision_result.outcome,
    }, rt=rt)

    return _run_loop(flow, instance, flow.start_node, dispatcher, emitter, rt=rt)


# ---------------------------------------------------------------------------
# Public API — v1 (deprecated)
# ---------------------------------------------------------------------------

def start(
    flow: FlowDefinition,
    context: dict[str, Any] | None = None,
    *,
    dispatcher: DispatcherProtocol | None = None,
    emitter: TraceEmitterProtocol | None = None,
) -> ExecutionInstance:
    """[DEPRECATED — v1 only]  Use :func:`start_from_decision` in v2.

    This entrypoint allows execution without a ``DecisionResult``, bypassing
    the Decision Runtime Core.  It is retained for backward compatibility only.

    v2 flows must use :func:`start_from_decision` to ensure all executions
    are authorized by the runtime.  Using ``start()`` directly means the
    orchestrator operates without runtime authorization — a v1 pattern that
    violates the v2 constraint "Runtime decides. Orchestrator executes."

    Parameters
    ----------
    flow:
        Compiled :class:`~dsl.compiler.FlowDefinition` to execute.
    context:
        Initial execution context.  A shallow copy is stored on the
        instance so the caller's dict is not mutated.  Defaults to ``{}``.
    dispatcher:
        Required when the flow contains ``action`` nodes.
    emitter:
        Optional trace sink.

    Returns
    -------
    ExecutionInstance
    """
    now = datetime.now(tz=timezone.utc)
    instance = ExecutionInstance(
        instance_id=str(uuid.uuid4()),
        workflow_id=flow.flow_id,
        created_at=now,
        updated_at=now,
        status=NodeState.RUNNING,
        context=dict(context) if context else {},
    )
    _emit(emitter, instance.instance_id, None, "flow.started", {"workflow_id": flow.flow_id})
    return _run_loop(flow, instance, flow.start_node, dispatcher, emitter)


# ---------------------------------------------------------------------------
# Public API — resume (shared by v1 and v2)
# ---------------------------------------------------------------------------

def resume(
    flow: FlowDefinition,
    instance: ExecutionInstance,
    event: ResumeEvent,
    *,
    dispatcher: DispatcherProtocol | None = None,
    emitter: TraceEmitterProtocol | None = None,
) -> ExecutionInstance:
    """Resume a WAITING ``ExecutionInstance`` using an external task event.

    Validates the event, updates the suspended node's state, and continues
    execution from ``node.next``.

    Parameters
    ----------
    flow:
        The same :class:`~dsl.compiler.FlowDefinition` used to start
        *instance*.
    instance:
        The WAITING :class:`~runtime.models.ExecutionInstance` to resume.
        Mutated in-place.
    event:
        A :class:`~runtime.resume.TaskCompletedEvent`,
        :class:`~runtime.resume.TaskFailedEvent`,
        :class:`~runtime.resume.HumanApprovedEvent`, or
        :class:`~runtime.resume.HumanRejectedEvent`.
    dispatcher:
        Required when further ``action`` nodes follow the resumed node.
    emitter:
        Optional trace sink.

    Returns
    -------
    ExecutionInstance
        Updated instance.  ``status`` is one of ``SUCCEEDED``, ``WAITING``,
        or ``FAILED``.

    Raises
    ------
    InstanceMismatchError
        If ``event.instance_id != instance.instance_id``.
    NodeNotWaitingError
        If the targeted node is not currently in ``WAITING`` state.
    """
    if event.instance_id != instance.instance_id:
        raise InstanceMismatchError(event.instance_id, instance.instance_id)

    ns = instance.node_states.get(event.node_id)
    actual_state = ns.state if ns is not None else NodeState.PENDING
    if actual_state != NodeState.WAITING:
        raise NodeNotWaitingError(event.node_id, actual_state)

    node = flow.nodes_by_id[event.node_id]

    # Restore runtime correlation if this instance was started via start_from_decision
    rt = _rt_from_context(instance.context)

    _emit(emitter, instance.instance_id, event.node_id, "flow.resumed",
          {"event_type": type(event).__name__}, rt=rt)

    if isinstance(event, TaskFailedEvent):
        _finish_node_state(ns, NodeState.FAILED, error=event.error)  # type: ignore[arg-type]
        _emit(emitter, instance.instance_id, event.node_id, "node.failed",
              {"error": event.error}, rt=rt)
        _emit(emitter, instance.instance_id, None, "flow.failed", rt=rt)
        instance.status = NodeState.FAILED
        instance.updated_at = datetime.now(tz=timezone.utc)
        return instance

    if isinstance(event, HumanRejectedEvent):
        _finish_node_state(ns, NodeState.FAILED, error=event.reason or "rejected by human")  # type: ignore[arg-type]
        instance.context[event.node_id] = {
            "approved": False,
            "reason":   event.reason,
            "approver": event.approver,
        }
        _emit(emitter, instance.instance_id, event.node_id, "human_gate.rejected",
              {"reason": event.reason, "approver": event.approver}, rt=rt)
        _emit(emitter, instance.instance_id, None, "flow.failed", rt=rt)
        instance.status = NodeState.FAILED
        instance.updated_at = datetime.now(tz=timezone.utc)
        return instance

    _finish_node_state(ns, NodeState.SUCCEEDED)  # type: ignore[arg-type]

    if isinstance(event, HumanApprovedEvent):
        instance.context[event.node_id] = {
            "approved": True,
            "approver": event.approver,
        }
        _emit(emitter, instance.instance_id, event.node_id, "human_gate.approved",
              {"approver": event.approver}, rt=rt)
    else:
        # TaskCompletedEvent: store payload["result"] under node_id
        instance.context[event.node_id] = event.payload.get("result")

    return _run_loop(flow, instance, node.next, dispatcher, emitter, rt=rt)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _run_loop(
    flow: FlowDefinition,
    instance: ExecutionInstance,
    start_id: str | None,
    dispatcher: DispatcherProtocol | None,
    emitter: TraceEmitterProtocol | None = None,
    *,
    rt: _RuntimeMeta | None = None,
) -> ExecutionInstance:
    """Execute nodes from *start_id*, updating *instance* in-place."""
    current_id = start_id
    instance.status = NodeState.RUNNING

    try:
        while current_id is not None:
            node = flow.nodes_by_id[current_id]
            result = _execute_node(node, instance, dispatcher, emitter, rt=rt)
            if result is _WAIT:
                _emit(emitter, instance.instance_id, None, "flow.waiting", rt=rt)
                instance.status = NodeState.WAITING
                instance.updated_at = datetime.now(tz=timezone.utc)
                return instance
            current_id = result  # type: ignore[assignment]

        _emit(emitter, instance.instance_id, None, "flow.succeeded", rt=rt)
        instance.status = NodeState.SUCCEEDED

    except Exception:
        _emit(emitter, instance.instance_id, None, "flow.failed", rt=rt)
        instance.status = NodeState.FAILED
        instance.updated_at = datetime.now(tz=timezone.utc)
        raise

    instance.updated_at = datetime.now(tz=timezone.utc)
    return instance


def _execute_node(
    node: NodeDefinition,
    instance: ExecutionInstance,
    dispatcher: DispatcherProtocol | None,
    emitter: TraceEmitterProtocol | None = None,
    *,
    rt: _RuntimeMeta | None = None,
) -> str | None | object:
    """Run a single node and update ``instance.node_states``.

    Returns the next node id, ``None`` (end of flow), or ``_WAIT``.
    """
    ns = _start_node_state(node.id, instance)
    _emit(emitter, instance.instance_id, node.id, "node.started",
          {"node_type": node.type}, rt=rt)

    try:
        if node.type == "action":
            if dispatcher is None:
                raise ValueError(
                    f"Action node {node.id!r} requires a dispatcher. "
                    "Pass dispatcher= to start_from_decision() or resume()."
                )
            task = action_node.run(node, instance.instance_id)
            dispatcher.dispatch(task)
            _emit(emitter, instance.instance_id, node.id, "action.dispatched",
                  {"task_id": task.task_id, "worker": task.payload.get("worker")}, rt=rt)
            _finish_node_state(ns, NodeState.WAITING)
            _emit(emitter, instance.instance_id, node.id, "node.waiting", rt=rt)
            return _WAIT

        if node.type == "human_gate":
            human_gate_node.run(node)
            _finish_node_state(ns, NodeState.WAITING)
            _emit(emitter, instance.instance_id, node.id, "node.waiting", rt=rt)
            return _WAIT

        next_id = _dispatch(node, instance.context)

        if node.type == "boundary":
            _emit(emitter, instance.instance_id, node.id, "boundary.triggered",
                  {"next_id": next_id}, rt=rt)

        _finish_node_state(ns, NodeState.SUCCEEDED)
        _emit(emitter, instance.instance_id, node.id, "node.succeeded", rt=rt)
        return next_id

    except Exception as exc:
        _finish_node_state(ns, NodeState.FAILED, error=str(exc))
        _emit(emitter, instance.instance_id, node.id, "node.failed",
              {"error": str(exc)}, rt=rt)
        raise


def _dispatch(node: NodeDefinition, context: dict[str, Any]) -> str | None:
    """Route synchronous nodes to their handlers."""
    if node.type == "boundary":
        return boundary_node.run(node, context)
    if node.type == "condition":
        return condition_node.run(node, context)
    if node.type == "decision":
        return decision_node.run(node, context)
    if node.type == "runtime_decision_reference":
        return runtime_decision_reference_node.run(node, context)
    raise UnsupportedNodeTypeError(node.type, node.id)


def _rt_from_context(context: dict[str, Any]) -> _RuntimeMeta | None:
    """Reconstruct _RuntimeMeta from a v2 instance context, or return None."""
    rt_ctx = context.get("__runtime__")
    if rt_ctx is None:
        return None
    try:
        return _RuntimeMeta(
            decision_id=rt_ctx["decision_id"],
            trace_id=rt_ctx["trace_id"],
            selected_flow_id=rt_ctx["selected_flow_id"],
        )
    except KeyError:
        return None


def _start_node_state(
    node_id: str, instance: ExecutionInstance
) -> NodeExecutionState:
    ns = NodeExecutionState(
        node_id=node_id,
        state=NodeState.RUNNING,
        started_at=datetime.now(tz=timezone.utc),
        attempt=1,
    )
    instance.node_states[node_id] = ns
    return ns


def _finish_node_state(
    ns: NodeExecutionState,
    state: NodeState,
    *,
    error: str | None = None,
) -> None:
    ns.state = state
    ns.finished_at = datetime.now(tz=timezone.utc)
    ns.error = error


def _emit(
    emitter: TraceEmitterProtocol | None,
    instance_id: str,
    node_id: str | None,
    event_type: str,
    payload: dict[str, Any] | None = None,
    *,
    rt: _RuntimeMeta | None = None,
) -> None:
    """Fire a trace event if *emitter* is not ``None``."""
    if emitter is None:
        return
    emitter.emit(TraceEvent(
        instance_id=instance_id,
        node_id=node_id,
        event_type=event_type,
        timestamp=datetime.now(tz=timezone.utc),
        payload=payload or {},
        decision_id=rt.decision_id if rt else None,
        trace_id=rt.trace_id if rt else None,
        runtime_authorized=rt is not None,
        selected_flow_id=rt.selected_flow_id if rt else None,
    ))
