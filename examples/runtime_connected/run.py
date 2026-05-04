"""
examples/runtime_connected/run.py
-----------------------------------
Demonstrates the v2 architecture end-to-end:

    Runtime decides. Orchestrator executes. Ledger records.

Execution chain
---------------
    (1) Decision Runtime Core produces a DecisionResult
            ↓
    (2) start_from_decision() validates flow authorization and injects
        runtime metadata into execution context
            ↓
    (3) runtime_decision_reference node copies payload into context
            ↓
    (4) boundary node routes using the runtime's pre-computed result
        (no expression evaluated here — the runtime decided)
            ↓
    (5) action node dispatches to worker → instance WAITING
            ↓
    (6) TaskCompletedEvent resumes execution
            ↓
    (7) ExecutionResult assembled — ready for Ledger ingestion

Key principles shown
--------------------
  • The orchestrator NEVER constructs a DecisionResult
  • The boundary node reads from DecisionResult.boundary_results, not expressions
  • Every trace event carries decision_id + trace_id from the runtime
  • Ledger records are append-only evidence of execution

Run from the project root:
    python examples/runtime_connected/run.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dsl.compiler import compile_dsl
from dsl.validator import validate
from execution.dispatcher import InMemoryDispatcher
from runtime.decision_result import DecisionResult, to_execution_result
from runtime.engine import start_from_decision, resume
from runtime.models import NodeState
from runtime.resume import TaskCompletedEvent
from trace.collector import InMemoryTraceCollector
from trace.ledger_adapter import to_ledger_record

# ---------------------------------------------------------------------------
# Step 1: Decision Runtime Core produces a DecisionResult.
#
# In production this object arrives from an external runtime service.
# Here we construct it locally to illustrate the contract — this is the
# ONLY place a DecisionResult is created.  The orchestrator never does this.
# ---------------------------------------------------------------------------

decision_result = DecisionResult(
    decision_id="dr_20260504_001",
    trace_id="tr_interaction_42",
    decision_type="loan_approval",
    selected_flow_id="loan_approval_flow",
    outcome="approved",
    confidence=0.94,
    reason="All risk criteria met; amount within auto-approval threshold.",
    # The runtime has already decided how the boundary should route.
    # The orchestrator reads this — it does not re-evaluate it.
    boundary_results={
        "risk_gate": True,   # → escalate to human review
    },
    human_gate_required=True,
    payload={
        "applicant_id": "app_789",
        "approved_amount": 25000,
        "risk_tier": "medium",
    },
)

print("=" * 60)
print("Runtime decides.")
print(f"  decision_id : {decision_result.decision_id}")
print(f"  trace_id    : {decision_result.trace_id}")
print(f"  outcome     : {decision_result.outcome}")
print(f"  flow        : {decision_result.selected_flow_id}")
print(f"  boundary    : risk_gate → {decision_result.boundary_results['risk_gate']}")
print()

# ---------------------------------------------------------------------------
# Step 2: Define the flow the runtime selected.
#
# Node types used:
#   runtime_decision_reference — copy runtime payload into context
#   boundary                   — route using runtime's boundary result
#   human_gate                 — suspend for human input
#   action                     — dispatch to external worker
# ---------------------------------------------------------------------------

DSL = {
    "flow_id": "loan_approval_flow",
    "start_node": "project_decision",
    "nodes": [
        {
            # Copies approved_amount, applicant_id, risk_tier from runtime payload
            "id":   "project_decision",
            "type": "runtime_decision_reference",
            "keys": ["approved_amount", "applicant_id", "risk_tier"],
            "next": "risk_gate",
        },
        {
            # Routes using DecisionResult.boundary_results["risk_gate"]
            # NOT by evaluating an expression — the runtime decided this.
            "id":        "risk_gate",
            "type":      "boundary",
            "true_next": "human_review",
            "false_next": "auto_disburse",
        },
        {
            # Execution suspension — awaiting human input
            "id":   "human_review",
            "type": "human_gate",
            "next": "disburse",
        },
        {
            # Dispatches disbursement task to worker
            "id":     "disburse",
            "type":   "action",
            "worker": "disbursement_worker",
        },
        {
            # Unreachable in this run (risk_gate routes to human_review)
            "id":   "auto_disburse",
            "type": "action",
            "worker": "auto_disbursement_worker",
        },
    ],
}

validate(DSL)
flow = compile_dsl(DSL)

# ---------------------------------------------------------------------------
# Step 3: Execute via start_from_decision.
#
# The orchestrator validates that the flow matches the runtime's selection,
# injects runtime metadata, and begins execution.
# ---------------------------------------------------------------------------

collector = InMemoryTraceCollector()
dispatcher = InMemoryDispatcher()

instance = start_from_decision(
    flow,
    decision_result,
    context={},
    dispatcher=dispatcher,
    emitter=collector,
)

print("Orchestrator executes.")
print(f"  instance_id       : {instance.instance_id}")
print(f"  status after start: {instance.status.value}")
print(f"  applicant_id      : {instance.context.get('applicant_id')}")
print(f"  approved_amount   : {instance.context.get('approved_amount')}")
print(f"  risk_tier         : {instance.context.get('risk_tier')}")
print()

# Instance is WAITING at human_review gate.
assert instance.status == NodeState.WAITING

# ---------------------------------------------------------------------------
# Step 4: Human approves the gate.
# ---------------------------------------------------------------------------

from runtime.resume import HumanApprovedEvent

approval = HumanApprovedEvent(
    instance_id=instance.instance_id,
    node_id="human_review",
    approver="underwriter_team",
)
instance = resume(flow, instance, approval, dispatcher=dispatcher, emitter=collector)

print(f"  status after approval: {instance.status.value}  (now waiting for disbursement worker)")
assert instance.status == NodeState.WAITING  # action node dispatched

# ---------------------------------------------------------------------------
# Step 5: Disbursement worker completes the task.
# ---------------------------------------------------------------------------

task = dispatcher.tasks[-1]
completion = TaskCompletedEvent(
    instance_id=instance.instance_id,
    node_id="disburse",
    payload={"result": {"transaction_id": "txn_99201", "status": "sent"}},
)
instance = resume(flow, instance, completion, dispatcher=dispatcher, emitter=collector)

print(f"  status after disbursement: {instance.status.value}")
print(f"  transaction: {instance.context.get('disburse')}")
print()

assert instance.status == NodeState.SUCCEEDED

# ---------------------------------------------------------------------------
# Step 6: Build ExecutionResult for Ledger ingestion.
# ---------------------------------------------------------------------------

execution_result = to_execution_result(instance, decision_result, collector.list_events())

print("Ledger records.")
print(f"  execution_id : {execution_result.execution_id}")
print(f"  decision_id  : {execution_result.decision_id}")
print(f"  trace_id     : {execution_result.trace_id}")
print(f"  status       : {execution_result.status}")
print(f"  trace events : {len(execution_result.trace_events)}")
print()

# ---------------------------------------------------------------------------
# Step 7: Trace — every event carries runtime correlation ids.
# ---------------------------------------------------------------------------

print(f"Trace ({len(collector)} events):")
for ev in collector.list_events():
    node_label = ev.node_id or "(flow)"
    authorized = "✓" if ev.runtime_authorized else " "
    print(f"  [{authorized}] {ev.event_type:<28}  node={node_label:<16}  "
          f"decision={ev.decision_id}  trace={ev.trace_id}")

print()

# ---------------------------------------------------------------------------
# Step 8: Ledger records (append-only).
# ---------------------------------------------------------------------------

print("Ledger records (first 3 — all have decision_id and trace_id):")
for ev in collector.list_events()[:3]:
    record = to_ledger_record(ev)
    runtime_fields = {k: record[k] for k in ("decision_id", "trace_id", "runtime_authorized")
                      if k in record}
    print(f"  {record['event_type']:<28}  {runtime_fields}")

# Verify no ledger record is missing runtime correlation
for ev in collector.list_events():
    record = to_ledger_record(ev)
    assert record.get("decision_id") == decision_result.decision_id
    assert record.get("trace_id") == decision_result.trace_id

print()
print("All trace events correlated to runtime. Execution complete.")
