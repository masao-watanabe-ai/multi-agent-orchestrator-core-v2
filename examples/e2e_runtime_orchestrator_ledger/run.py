"""
examples/e2e_runtime_orchestrator_ledger/run.py
------------------------------------------------
End-to-end integration demo for Decision Runtime OS.

    Runtime decides. Orchestrator executes. Ledger records.

Proves that:

    1. Runtime produces a DecisionResult (the ONLY decision point)
    2. Orchestrator executes using ONLY that DecisionResult
    3. Execution produces trace events carrying runtime metadata
    4. Trace events are converted to append-only ledger records
    5. Ledger commits confirm the decision chain with hash integrity

Scenarios
---------
Standard path (default)  — risk_score=45 → boundary not triggered → auto_approve
Escalate path (--escalate) — risk_score=75 → boundary triggered → human_review → disburse

Run from the project root:
    python examples/e2e_runtime_orchestrator_ledger/run.py
    python examples/e2e_runtime_orchestrator_ledger/run.py --escalate

Optional env vars:
    DECISION_RUNTIME_CORE_PATH   — path to decision-runtime-core repo root
    DECISION_LEDGER_CORE_PATH    — path to decision-trace-ledger-core-k2 repo root
"""
from __future__ import annotations

import sys
import json
import argparse
from pathlib import Path

# ── Orchestrator path setup ───────────────────────────────────────────────────
_ORCH_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ORCH_ROOT))
# ─────────────────────────────────────────────────────────────────────────────

# runtime_eval adds RUNTIME_ROOT to sys.path internally
from examples.e2e_runtime_orchestrator_ledger.runtime_eval import (
    build_signal,
    evaluate_runtime,
    to_orchestrator_decision_result,
)
from examples.e2e_runtime_orchestrator_ledger.flow import LOAN_APPROVAL_DSL
from examples.e2e_runtime_orchestrator_ledger.ledger_bridge import (
    Ledger,
    build_decision_event,
    build_execution_event,
    commit_to_ledger,
)

# Orchestrator imports
from dsl.compiler import compile_dsl
from dsl.validator import validate
from execution.dispatcher import InMemoryDispatcher
from runtime.engine import FlowMismatchError, start_from_decision, resume
from runtime.models import NodeState
from runtime.resume import HumanApprovedEvent, TaskCompletedEvent
from runtime.decision_result import to_execution_result
from trace.collector import InMemoryTraceCollector
from trace.ledger_adapter import to_ledger_record

# Runtime-core adapter (path added by runtime_eval import above)
from backend.app.integrations.runtime_ledger_adapter import decision_result_to_ledger_event


# ═══════════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _hr(title: str) -> None:
    print()
    print(f"{'═' * 60}")
    print(f"  {title}")
    print(f"{'═' * 60}")


def _section(title: str) -> None:
    print()
    print(f"── {title}")
    print(f"{'─' * 50}")


def _json(obj: object) -> str:
    if hasattr(obj, "__dict__"):
        obj = obj.__dict__
    return json.dumps(obj, indent=2, default=str)


# ═══════════════════════════════════════════════════════════════════════════════
# Main demo
# ═══════════════════════════════════════════════════════════════════════════════

def run(escalate: bool = False) -> None:
    scenario = "ESCALATE (risk_score=75)" if escalate else "STANDARD (risk_score=45)"
    amount    = 85_000 if escalate else 15_000
    risk_score = 75    if escalate else 45

    _hr(f"Decision Runtime OS — E2E Demo  [{scenario}]")

    # ──────────────────────────────────────────────────────────────────────────
    # Step 1: Signal
    # ──────────────────────────────────────────────────────────────────────────
    _section("Step 1: Signal (AI produces signals, not decisions)")

    signal = build_signal(amount=amount, risk_score=risk_score)
    print(f"  type        : {signal.type}")
    print(f"  confidence  : {signal.confidence}")
    print(f"  applicant_id: {signal.payload['applicant_id']}")
    print(f"  amount      : {signal.payload['amount']:,}")
    print(f"  risk_score  : {signal.payload['risk_score']}")

    # ──────────────────────────────────────────────────────────────────────────
    # Step 2: Runtime evaluation — the ONLY place a decision is made
    # ──────────────────────────────────────────────────────────────────────────
    _section("Step 2: Runtime Evaluation (DecisionRuntimeEngine)")

    runtime_dr = evaluate_runtime(signal)

    print(f"  decision_id      : {runtime_dr.decision_id}")
    print(f"  trace_id         : {runtime_dr.trace_id}")
    print(f"  decision_type    : {runtime_dr.decision_type}")
    print(f"  selected_flow_id : {runtime_dr.selected_flow_id}")
    print(f"  outcome          : {runtime_dr.outcome.value}")
    print(f"  confidence       : {runtime_dr.confidence}")
    print(f"  status           : {runtime_dr.status.value}")
    print(f"  human_gate_req   : {runtime_dr.status.value == 'pending_human'}")
    print()

    for br in runtime_dr.boundary_results:
        arrow = "→ escalate" if br.triggered else "→ allow"
        print(f"  boundary [{br.boundary_id}]: triggered={br.triggered}  severity={br.severity}  {arrow}")

    # Convert to orchestrator's DecisionResult (type bridge, not logic)
    orchestrator_dr = to_orchestrator_decision_result(runtime_dr, signal)

    print()
    print("  [Bridge] Orchestrator DecisionResult:")
    print(f"    decision_id      : {orchestrator_dr.decision_id}")
    print(f"    selected_flow_id : {orchestrator_dr.selected_flow_id}")
    print(f"    boundary_results : {orchestrator_dr.boundary_results}")
    print(f"    human_gate_req   : {orchestrator_dr.human_gate_required}")

    # ──────────────────────────────────────────────────────────────────────────
    # Step 3: Orchestrator execution
    # Prove: the orchestrator CANNOT run without a DecisionResult.
    # Prove: flow selection comes from DecisionResult.selected_flow_id.
    # Prove: boundary routing comes from DecisionResult.boundary_results.
    # ──────────────────────────────────────────────────────────────────────────
    _section("Step 3: Orchestrator Execution")

    validate(LOAN_APPROVAL_DSL)
    flow = compile_dsl(LOAN_APPROVAL_DSL)
    collector = InMemoryTraceCollector()
    dispatcher = InMemoryDispatcher()

    # Demonstrate FlowMismatchError: orchestrator rejects mismatched flow_id
    try:
        from dsl.compiler import FlowDefinition
        wrong_flow_dsl = dict(LOAN_APPROVAL_DSL, flow_id="wrong_flow_id")
        validate(wrong_flow_dsl)
        wrong_flow = compile_dsl(wrong_flow_dsl)
        start_from_decision(wrong_flow, orchestrator_dr, context={}, dispatcher=dispatcher, emitter=collector)
        print("  [!] ERROR: expected FlowMismatchError was not raised")
    except FlowMismatchError as e:
        print(f"  [✓] FlowMismatchError raised: flow={e.flow_id!r} ≠ selected={e.selected_flow_id!r}")
        print(f"      Orchestrator enforces: only the runtime-selected flow may run.")

    # Real execution — authorized by the runtime's DecisionResult
    instance = start_from_decision(
        flow,
        orchestrator_dr,
        context={},
        dispatcher=dispatcher,
        emitter=collector,
    )

    print(f"\n  Instance: {instance.instance_id}")
    print(f"  Status after start: {instance.status.value}")
    print(f"  Context snapshot: applicant_id={instance.context.get('applicant_id')}  "
          f"amount={instance.context.get('amount')}  risk_score={instance.context.get('risk_score')}")

    # ── Resume path depends on scenario ────────────────────────────────────────
    if escalate:
        # Escalate path: human_gate is waiting for approval
        assert instance.status == NodeState.WAITING, f"Expected WAITING, got {instance.status}"
        print(f"\n  [✓] Human gate active — waiting for underwriter approval")

        approval = HumanApprovedEvent(
            instance_id=instance.instance_id,
            node_id="human_review",
            approver="senior_underwriter",
        )
        instance = resume(flow, instance, approval, dispatcher=dispatcher, emitter=collector)
        print(f"  [✓] Human approved — status: {instance.status.value}")

        # Complete disbursement task
        assert instance.status == NodeState.WAITING
        completion = TaskCompletedEvent(
            instance_id=instance.instance_id,
            node_id="disburse",
            payload={"result": {"txn_id": "TXN-7291", "status": "sent", "amount": amount}},
        )
        instance = resume(flow, instance, completion, dispatcher=dispatcher, emitter=collector)

    else:
        # Standard path: action node dispatched, complete the task
        assert instance.status == NodeState.WAITING, f"Expected WAITING, got {instance.status}"
        completion = TaskCompletedEvent(
            instance_id=instance.instance_id,
            node_id="auto_approve",
            payload={"result": {"approval_id": "AUTO-001", "status": "approved", "amount": amount}},
        )
        instance = resume(flow, instance, completion, dispatcher=dispatcher, emitter=collector)

    print(f"  Final status: {instance.status.value}")
    assert instance.status == NodeState.SUCCEEDED, f"Expected SUCCEEDED, got {instance.status}"

    # Build ExecutionResult for ledger ingestion
    execution_result = to_execution_result(instance, orchestrator_dr, collector.list_events())

    print(f"\n  ExecutionResult:")
    print(f"    execution_id : {execution_result.execution_id}")
    print(f"    decision_id  : {execution_result.decision_id}")
    print(f"    trace_id     : {execution_result.trace_id}")
    print(f"    status       : {execution_result.status}")
    print(f"    output keys  : {list(execution_result.output.keys())}")

    # ──────────────────────────────────────────────────────────────────────────
    # Step 4: Trace events
    # Prove: every trace event carries decision_id, trace_id, runtime_authorized
    # ──────────────────────────────────────────────────────────────────────────
    _section("Step 4: Execution Trace Events")

    all_events = collector.list_events()
    print(f"  Total trace events: {len(all_events)}")
    print()
    print(f"  {'Auth':<5} {'Event type':<30} {'Node':<18} {'decision_id[:8]'}")
    print(f"  {'─'*5} {'─'*30} {'─'*18} {'─'*16}")

    runtime_correlated = 0
    for ev in all_events:
        authorized = "✓" if ev.runtime_authorized else " "
        node_label = ev.node_id or "(flow)"
        did = ev.decision_id[:8] if ev.decision_id else "—"
        print(f"  [{authorized}]   {ev.event_type:<30} {node_label:<18} {did}")
        if ev.runtime_authorized:
            runtime_correlated += 1

    print()
    print(f"  Runtime-correlated events: {runtime_correlated}/{len(all_events)}")
    assert runtime_correlated == len(all_events), "All events must carry runtime metadata in v2"
    print(f"  [✓] All {len(all_events)} events carry decision_id + trace_id + runtime_authorized=True")

    # ──────────────────────────────────────────────────────────────────────────
    # Step 5: Ledger commit
    # Prove: the ledger is append-only; it records what was decided and done.
    # ──────────────────────────────────────────────────────────────────────────
    _section("Step 5: Ledger Commit (append-only)")

    ledger = Ledger()
    ledger_trace_id = orchestrator_dr.trace_id

    # Event 1: Runtime decision record (what was decided and why)
    decision_event_dict = decision_result_to_ledger_event(runtime_dr)
    decision_ledger_event = build_decision_event(decision_event_dict, trace_id=ledger_trace_id)

    # Event 2: Orchestrator execution record (what was done as a result)
    execution_ledger_event = build_execution_event(
        execution_result,
        trace_id=ledger_trace_id,
        decision_id=orchestrator_dr.decision_id,
    )

    commit_result = commit_to_ledger(ledger, decision_ledger_event, execution_ledger_event)

    dr = commit_result["decision_event"]
    er = commit_result["execution_event"]

    print(f"  Decision event:")
    print(f"    status     : {dr['status']}")
    print(f"    event_id   : {dr.get('event_id', '—')}")
    print(f"    seq        : {dr.get('sequence_no', '—')}")
    print(f"    hash       : {str(dr.get('event_hash', ''))[:24]}…")
    print()
    print(f"  Execution event:")
    print(f"    status     : {er['status']}")
    print(f"    event_id   : {er.get('event_id', '—')}")
    print(f"    seq        : {er.get('sequence_no', '—')}")
    print(f"    hash       : {str(er.get('event_hash', ''))[:24]}…")

    assert dr["status"] == "accepted", f"Decision event not accepted: {dr}"
    assert er["status"] == "accepted", f"Execution event not accepted: {er}"
    assert dr["sequence_no"] == 1
    assert er["sequence_no"] == 2

    print()
    print(f"  [✓] Both events accepted by ledger (seq 1 and seq 2)")

    # Verify full hash-chain integrity via the ledger's built-in verifier.
    # This checks: seq continuity, prev_hash linkage, and hash recomputation.
    verification = ledger.verify_trace(ledger_trace_id)
    assert verification["status"] == "ok", f"Chain integrity failed: {verification}"
    print(f"  [✓] Chain verification: status={verification['status']}  "
          f"events={verification['event_count']}  (seq=1 → seq=2 hash-linked)")

    # Idempotency check: re-appending the same decision event returns DUPLICATE
    duplicate_result = ledger.append(decision_ledger_event)
    assert duplicate_result["status"] == "duplicate"
    print(f"  [✓] Idempotency: re-append returns status=duplicate (ledger is immutable)")

    # ──────────────────────────────────────────────────────────────────────────
    # Final summary
    # ──────────────────────────────────────────────────────────────────────────
    _section("Summary: What this demo proves")

    print("""
  1. RUNTIME IS THE ONLY DECISION POINT
     └─ evaluate_runtime() is called exactly once.
        start_from_decision() RAISES FlowMismatchError if you pass it a
        flow the runtime didn't select — the orchestrator cannot self-route.

  2. ORCHESTRATOR IS EXECUTION-ONLY
     └─ The boundary node reads boundary_results["risk_gate"] from the
        DecisionResult — it evaluates NO expression.
        The runtime_decision_reference node refuses to run without __runtime__.
        No business logic lives in the flow DSL.

  3. LEDGER IS COMMIT-ONLY (APPEND-ONLY)
     └─ Both events are "accepted" on first write.
        Re-appending the same event returns "duplicate" — immutability enforced.
        The chain is verified: seq=1 → seq=2 with matching prev_hash → hash.
        Every event carries decision_id and trace_id back to the runtime origin.
""")

    _hr("Done")
    print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="E2E demo: Decision Runtime OS — Runtime → Orchestrator → Ledger"
    )
    parser.add_argument(
        "--escalate",
        action="store_true",
        help="Run escalation scenario (risk_score=75 → human_gate required)",
    )
    args = parser.parse_args()
    run(escalate=args.escalate)
