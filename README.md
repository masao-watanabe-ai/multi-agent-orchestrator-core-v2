# Multi-Agent Orchestrator Core — v2

**Execution layer for Decision Runtime OS.**

This system executes decisions. It does not produce them.

All decisions originate from an external Decision Runtime Core and arrive as
`DecisionResult` objects. The orchestrator's sole responsibility is to
faithfully execute the instructions those results carry, record every step to
the Ledger, and suspend when human input is required.

---

## Architectural Position

```
Interaction → Signal → Runtime → DecisionResult → Orchestrator → Execution → Ledger
```

| Stage | Owner | Responsibility |
|---|---|---|
| Interaction | External system | Receives user or system input |
| Signal | AI layer | Produces a structured signal; no decision logic |
| Runtime | Decision Runtime Core | Sole decision authority; emits `DecisionResult` |
| DecisionResult | Runtime output | Carries routing and execution instructions |
| Orchestrator | This library | Executes the `DecisionResult`; no policy evaluation |
| Execution | Workers / adapters | Performs the work dispatched by the orchestrator |
| Ledger | Append-only log | Immutable record of every execution event |

The orchestrator occupies exactly one position in this chain: between
`DecisionResult` and `Execution`. It must not expand into adjacent positions.

---

## Strict Constraints

**The Orchestrator is NOT a decision-making system.**

The following are explicitly forbidden inside this library:

- Embedding business rules in node definitions or engine logic
- Evaluating policies, scoring thresholds, or approval criteria
- Performing autonomous decision logic of any kind
- Constructing a `DecisionResult` internally
- Treating trace output as decision authority

If logic that decides *what should happen* appears anywhere in this codebase,
that logic belongs in the Decision Runtime Core, not here.

---

## Node Semantics — v2

Node types carry execution semantics only. None of them may encode policy,
evaluate business rules, or produce decisions.

| Type | v2 Role | Suspends? |
|---|---|---|
| `runtime_decision_reference` | Writes a `DecisionResult` payload into the execution context and advances. Formerly `decision`. | No |
| `condition` | Lightweight execution branching only — routes control flow based on context values already set by the runtime. Must not evaluate business rules. | No |
| `boundary` | Reflects a runtime result at a compliance or policy boundary. Must NOT evaluate logic; the runtime has already decided. | No |
| `action` | Execution trigger. Dispatches a `Task` to an external worker and suspends the instance (`WAITING`). | Yes |
| `human_gate` | Execution suspension awaiting human input. The human provides input; the runtime interprets it. | Yes |

### Deprecated

`decision` (v1 type) is deprecated. Use `runtime_decision_reference` for any
node that writes runtime-sourced data into the execution context.

The name `decision` implied that the orchestrator was producing a decision.
It was not — it was recording one. The rename makes this explicit.

---

## Runtime Integration

The orchestrator consumes `DecisionResult` objects. It never constructs them.

```python
from runtime.models import DecisionResult, ExecutionInstance
from runtime.engine import start_from_decision

# The runtime has already decided. Hand the result to the orchestrator.
decision_result: DecisionResult = runtime_core.evaluate(signal)

instance: ExecutionInstance = start_from_decision(
    decision_result=decision_result,
    context={},
    dispatcher=dispatcher,
)
```

`DecisionResult` is the authoritative instruction set. The orchestrator maps
it to a flow and begins execution. Any field on `DecisionResult` that the
orchestrator cannot map to an execution step must be ignored, not interpreted.

---

## Installation

```
git clone https://github.com/<owner>/multi-agent-orchestrator-core
cd multi-agent-orchestrator-core
pip install -e ".[dev]"
```

Python 3.9 or later required.

---

## DSL

Flows are defined as directed node graphs. The DSL validates structure; it
does not encode logic.

```python
from dsl.compiler import compile_dsl
from dsl.validator import validate

dsl = {
    "flow_id": "approval_flow",
    "start_node": "record_decision",
    "nodes": [
        {
            "id": "record_decision",
            "type": "runtime_decision_reference",
            "next": "amount_boundary",
            "set": {"approved": True, "threshold": 1000},
        },
        {
            "id": "amount_boundary",
            "type": "boundary",
            "true_next": "manual_review",
            "false_next": "auto_execute",
            "expression": "amount > threshold",
        },
        {"id": "manual_review", "type": "human_gate"},
        {"id": "auto_execute",  "type": "action", "worker": "payment_worker"},
    ],
}

validate(dsl)
flow = compile_dsl(dsl)
```

`validate` checks structure: duplicate ids, unknown node types, dangling
transition references. It does not validate business logic — there is none
to validate here.

---

## action → WAITING → resume

When the engine reaches an `action` node it dispatches a `Task` to an
external worker and suspends with status `WAITING`. Execution resumes when
the worker reports a result.

```python
from execution.dispatcher import InMemoryDispatcher
from runtime.engine import start, resume
from runtime.models import NodeState
from runtime.resume import TaskCompletedEvent

dispatcher = InMemoryDispatcher()
instance = start(flow, context={"input": "data"}, dispatcher=dispatcher)
# instance.status == NodeState.WAITING

event = TaskCompletedEvent(
    instance_id=instance.instance_id,
    node_id="auto_execute",
    payload={"result": {"confirmation_id": "abc123"}},
)
instance = resume(flow, instance, event, dispatcher=dispatcher)
# instance.status == NodeState.SUCCEEDED
```

A `TaskFailedEvent` halts the instance with `status = FAILED`.

---

## human_gate

`human_gate` suspends execution and waits for human input. The human
provides approval or rejection. The runtime — not this library — is
responsible for interpreting what that input means for the broader decision.

```python
from runtime.resume import HumanApprovedEvent, HumanRejectedEvent

# Human approves — execution continues to node.next
event = HumanApprovedEvent(
    instance_id=instance.instance_id,
    node_id="manual_review",
    approver="alice",
)
instance = resume(flow, instance, event)

# Human rejects — instance halted with status = FAILED
event = HumanRejectedEvent(
    instance_id=instance.instance_id,
    node_id="manual_review",
    reason="policy violation",
    approver="alice",
)
instance = resume(flow, instance, event)
```

---

## boundary

`boundary` reflects a routing outcome already determined by the runtime.
It does not evaluate whether a threshold should exist or what it means for
the business — that belongs to the Decision Runtime Core.

```python
from dsl.compiler import NodeDefinition

NodeDefinition(
    id="amount_boundary",
    type="boundary",
    true_next="manual_review",
    false_next="auto_execute",
    config={"expression": "amount > threshold"},
)
```

Supported expression operators: `>`, `<`, `==`, `!=`.
The right-hand side may be an integer, float, boolean (`true`/`false`),
`null`, a quoted string, or a bare identifier resolved from context.

`boundary` must only route. Routing logic embedded here that makes a
substantive determination — rather than reflecting one already made —
violates the v2 constraint.

---

## Trace and Ledger

Trace events are execution records. They are not decision records.

```python
from trace.collector import InMemoryTraceCollector
from trace.ledger_adapter import to_ledger_record

collector = InMemoryTraceCollector()
instance = start(flow, context, emitter=collector)

for event in collector.list_events():
    record = to_ledger_record(event)
    ledger.append(record)
```

`to_ledger_record` converts any `TraceEvent` to a plain dict suitable for
append-only storage. The Ledger is write-once: no event may be modified or
deleted after it is written.

Trace output must not be fed back into decision logic. It is evidence of
what the orchestrator did, not authority for what it should do next.

### Event types

| Event | Trigger |
|---|---|
| `flow.started` | `start()` called |
| `flow.succeeded` | All nodes completed |
| `flow.waiting` | Action or human_gate suspended the instance |
| `flow.failed` | Exception or failure event halted the instance |
| `flow.resumed` | `resume()` called |
| `node.started` | A node began executing |
| `node.succeeded` | A node completed successfully |
| `node.waiting` | Action / human_gate node suspended |
| `node.failed` | A node raised or received a failure event |
| `action.dispatched` | Task dispatched (payload: `task_id`, `worker`) |
| `boundary.triggered` | Boundary node routed (payload: `next_id`) |
| `human_gate.approved` | `HumanApprovedEvent` processed |
| `human_gate.rejected` | `HumanRejectedEvent` processed |

Collector helpers:

```python
collector.list_events(instance_id)       # all events for one instance
collector.by_type("boundary.triggered")  # filter by event type
collector.event_types()                  # ordered list of type strings
```

---

## State Persistence

`ExecutionInstance` state can be persisted across process boundaries.

```python
from state.store import InMemoryStateStore, JsonFileStateStore

store = InMemoryStateStore()          # tests / single-process
store = JsonFileStateStore("/tmp/execution_state")  # multi-process / restarts

store.save_instance(instance)         # raises ValueError if already saved
instance = store.load_instance(instance_id)
store.update_instance(modified)       # raises KeyError if not found
```

`JsonFileStateStore` writes one `<instance_id>.json` per instance. Context
and output values must be JSON-native types.

Typical WAITING → save → load → resume cycle:

```python
instance = start(flow, context, dispatcher=dispatcher)
# instance.status == NodeState.WAITING
store.save_instance(instance)

# process restarts or time passes

instance = store.load_instance(instance.instance_id)
event = TaskCompletedEvent(
    instance_id=instance.instance_id,
    node_id="auto_execute",
    payload={"result": 42},
)
result = resume(flow, instance, event, dispatcher=dispatcher)
store.update_instance(result)
```

---

## Running Examples

```
python examples/simple_sync/run.py
python examples/async_action/run.py
python examples/human_review/run.py
python examples/boundary_escalation/run.py
```

| Example | What it shows |
|---|---|
| `simple_sync` | `runtime_decision_reference` + boundary completing synchronously with trace output |
| `async_action` | Action node dispatches a task; `TaskCompletedEvent` and `TaskFailedEvent` paths |
| `human_review` | `human_gate` suspended for review; both approved and rejected paths |
| `boundary_escalation` | Boundary routes to human_gate; state persisted with `JsonFileStateStore` |

---

## Running Tests

```
pytest
pytest -v
```

| File | Coverage |
|---|---|
| `tests/test_engine.py` | Core engine: start / resume / error cases |
| `tests/test_action.py` | Action node dispatch and Task construction |
| `tests/test_resume.py` | TaskCompleted / TaskFailed resume paths |
| `tests/test_human_gate.py` | HumanApproved / HumanRejected paths |
| `tests/test_boundary.py` | Boundary routing and expression resolution |
| `tests/test_state_store.py` | Snapshot serialisation, store implementations, WAITING→resume integration |
| `tests/test_trace.py` | TraceEvent, emitter, collector, ledger adapter, per-scenario emission |

---

## Project Structure

```
multi-agent-orchestrator-core/
├── dsl/
│   ├── compiler.py          # DSL dict -> FlowDefinition / NodeDefinition
│   ├── validator.py         # structural validation, DSLValidationError
│   └── parser.py            # raw input normalisation (pre-validation)
├── runtime/
│   ├── models.py            # ExecutionInstance, NodeState, Task, DecisionResult
│   ├── engine.py            # start(), resume(), start_from_decision()
│   ├── resume.py            # TaskCompletedEvent, HumanApprovedEvent, ...
│   └── decision_contract.py # expression evaluator (>, <, ==, !=)
├── nodes/
│   ├── decision/
│   │   ├── condition.py       # condition node runner
│   │   ├── decision.py        # runtime_decision_reference node runner
│   │   ├── boundary.py        # boundary node runner (routing only)
│   │   └── human_gate.py      # human_gate runner (no-op; engine owns state)
│   ├── action/
│   │   └── action.py          # action node runner -> Task
│   └── control/               # placeholder stubs — not yet implemented
├── execution/
│   ├── dispatcher.py        # DispatcherProtocol, InMemoryDispatcher
│   ├── worker_interface.py  # WorkerInterface ABC
│   └── event_bus.py         # EventBusProtocol, InMemoryEventBus
├── sdk/
│   ├── agent_contract.py    # AgentContract dataclass
│   └── agent_registry.py    # agent registration / lookup
├── state/
│   ├── snapshot.py          # ExecutionInstance <-> plain dict (to_dict / from_dict)
│   ├── store.py             # StateStoreProtocol, InMemoryStateStore, JsonFileStateStore
│   └── event_store.py       # InMemoryEventStore (resume event log)
├── trace/
│   ├── model.py             # TraceEvent dataclass
│   ├── emitter.py           # TraceEmitterProtocol, TraceEmitter
│   ├── collector.py         # InMemoryTraceCollector
│   └── ledger_adapter.py    # to_ledger_record()
├── docs/
├── examples/
│   ├── simple_sync/run.py
│   ├── async_action/run.py
│   ├── human_review/run.py
│   └── boundary_escalation/run.py
└── tests/
```

---

## Migration: v1 → v2

### What changed

| Dimension | v1 | v2 |
|---|---|---|
| System role | Workflow engine with embedded decision logic | Execution engine driven by runtime decisions |
| Decision authority | Distributed across node types and expressions | Exclusive to Decision Runtime Core |
| `decision` node | Produced and labelled decisions | Deprecated; replaced by `runtime_decision_reference` |
| `boundary` node | Evaluated compliance logic | Reflects runtime result at a policy boundary; no evaluation |
| `condition` node | General-purpose boolean routing | Restricted to lightweight execution branching only |
| Trace events | Emitted as workflow audit records | Emitted as execution records; not decision authority |

### Migration steps

1. Rename all `decision` nodes to `runtime_decision_reference` in DSL
   definitions.
2. Audit `boundary` node expressions. Any expression that encodes a business
   rule (not a runtime-sourced context value) must be moved to the Decision
   Runtime Core.
3. Audit `condition` node expressions for the same.
4. Replace any internal decision construction with calls to the Decision
   Runtime Core, receiving a `DecisionResult`.
5. Verify that trace consumers treat `TraceEvent` output as an audit log
   only — not as input to further decision logic.

### What does not change

- DSL structure and compilation
- Engine execution model (start / resume / WAITING)
- State persistence interfaces
- Trace event schema and Ledger adapter
- Worker dispatch protocol

---

## Not Yet Implemented

### Passes validation, fails at runtime

`parallel` passes `validate()` and `compile_dsl()` but raises
`UnsupportedNodeTypeError` when the engine reaches the node.

### Not in validator or engine

| Type | Planned execution behaviour |
|---|---|
| `parallel` (engine) | Fan-out execution across multiple branches |
| `timeout` | Halt after a wall-clock deadline |
| `retry` | Re-dispatch failed action nodes |
| `sequence` | Execute a fixed ordered list of child nodes |
| `selector` | Execute child nodes until one succeeds |
| `aggregate` | Collect results from parallel branches |
| `wait_event` | Suspend until a named event arrives |
