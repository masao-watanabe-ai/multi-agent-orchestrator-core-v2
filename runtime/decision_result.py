"""
runtime/decision_result.py
---------------------------
v2 contract models for runtime integration.

The Orchestrator receives a DecisionResult from an external Decision Runtime Core
and executes the selected flow. It never constructs decisions internally.

    Runtime decides. Orchestrator executes. Ledger records.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from runtime.models import ExecutionInstance
    from trace.model import TraceEvent


@dataclass
class DecisionResult:
    """Authoritative decision produced by an external Decision Runtime Core.

    The Orchestrator must not construct this object internally.
    It is received, validated, and executed — never produced.

    Attributes
    ----------
    decision_id:
        Stable identifier for this specific decision record.
    trace_id:
        Correlation id linking this decision to its originating interaction.
    decision_type:
        Category of decision (e.g. ``"approval"``, ``"routing"``).
    selected_flow_id:
        The ``flow_id`` the orchestrator is authorized to execute.
    outcome:
        The runtime's declared outcome (e.g. ``"approved"``, ``"rejected"``).
    confidence:
        Optional runtime confidence score (0.0–1.0).
    reason:
        Optional human-readable explanation of the decision.
    boundary_results:
        Pre-computed routing results for boundary nodes, keyed by node id.
        The orchestrator reads these; it does not re-evaluate them.
    human_gate_required:
        When ``True``, the runtime expects a human gate in the flow.
    payload:
        Arbitrary data the runtime passes into the execution context.
    """

    decision_id:         str
    trace_id:            str
    decision_type:       str
    selected_flow_id:    str
    outcome:             str
    confidence:          float | None       = None
    reason:              str | None         = None
    boundary_results:    dict[str, bool]    = field(default_factory=dict)
    human_gate_required: bool               = False
    payload:             dict[str, Any]     = field(default_factory=dict)


@dataclass
class RuntimeDecisionRef:
    """Reference to a DecisionResult used inside node config.

    Carries a pointer to the originating ``decision_id`` so execution traces
    can be correlated back to the runtime record without re-embedding the
    full decision.
    """

    decision_id:  str
    payload_keys: list[str] = field(default_factory=list)


@dataclass
class RuntimeBoundaryResult:
    """A single boundary routing result produced by the runtime.

    Stored in ``DecisionResult.boundary_results``.  The boundary node reads
    this value and routes; it does not re-evaluate the underlying condition.

    Attributes
    ----------
    node_id:
        The boundary node this result applies to.
    result:
        ``True`` routes to ``true_next``; ``False`` routes to ``false_next``.
    reason:
        Optional explanation from the runtime.
    """

    node_id: str
    result:  bool
    reason:  str | None = None


@dataclass
class ExecutionRequest:
    """Input envelope for ``start_from_decision()``.

    Wraps a ``DecisionResult`` with the initial execution context.
    """

    decision_result: DecisionResult
    context:         dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecutionResult:
    """Summary of a completed (or suspended) orchestrator execution.

    Intended for Ledger ingestion.  Must NOT be fed back into decision logic.

    Attributes
    ----------
    execution_id:
        Matches ``ExecutionInstance.instance_id``.
    decision_id:
        The ``DecisionResult.decision_id`` that authorized this execution.
    trace_id:
        The ``DecisionResult.trace_id`` for cross-system correlation.
    status:
        Terminal status string (``"succeeded"``, ``"failed"``, ``"waiting"``).
    output:
        Final execution context values after all nodes completed.
    trace_events:
        Ordered list of ledger records produced during execution.
    """

    execution_id:  str
    decision_id:   str
    trace_id:      str
    status:        str
    output:        dict[str, Any]       = field(default_factory=dict)
    trace_events:  list[dict[str, Any]] = field(default_factory=list)


def to_execution_result(
    instance: "ExecutionInstance",
    decision_result: DecisionResult,
    trace_events: list["TraceEvent"] | None = None,
) -> ExecutionResult:
    """Build an ``ExecutionResult`` from a completed ``ExecutionInstance``.

    Parameters
    ----------
    instance:
        The ``ExecutionInstance`` returned by ``start_from_decision()`` or
        ``resume()``.
    decision_result:
        The ``DecisionResult`` that authorized this execution.
    trace_events:
        Ordered list of ``TraceEvent`` objects collected during execution.
        Pass ``collector.list_events()`` here.

    Returns
    -------
    ExecutionResult
        Ready for Ledger ingestion.
    """
    from trace.ledger_adapter import to_ledger_record

    records: list[dict[str, Any]] = []
    if trace_events:
        records = [to_ledger_record(e) for e in trace_events]

    # Strip internal __runtime__ key before exposing as output
    output = {k: v for k, v in instance.context.items() if not k.startswith("__")}

    return ExecutionResult(
        execution_id=instance.instance_id,
        decision_id=decision_result.decision_id,
        trace_id=decision_result.trace_id,
        status=instance.status.value,
        output=output,
        trace_events=records,
    )
