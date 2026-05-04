"""
examples/e2e_runtime_orchestrator_ledger/flow.py
-------------------------------------------------
Orchestrator flow definition for the E2E demo.

This flow is EXECUTED by the orchestrator — it contains no decision logic.
All routing decisions come from the DecisionResult received from the runtime.

Node roles
----------
project_decision    — runtime_decision_reference
                      Copies applicant_id, amount, risk_score from the
                      runtime's payload into the execution context.
                      Cannot run without __runtime__ context (enforced).

risk_gate           — boundary
                      Routes using DecisionResult.boundary_results["risk_gate"].
                      True  → human_review  (escalate path)
                      False → auto_approve  (standard path)
                      No expression evaluated here — the runtime decided this.

human_review        — human_gate
                      Suspends execution awaiting a human decision.
                      Used only in the escalate scenario (risk_score > 60).

auto_approve        — action
                      Dispatches to auto_approval_worker.
                      Terminal node in the standard path.

disburse            — action
                      Dispatches to disbursement_worker.
                      Terminal node in the escalate path (after human approval).

Architecture proof
------------------
This DSL contains ZERO business logic.
- No conditions that evaluate risk
- No thresholds, no confidence checks
- No policy rules
All routing is driven by the pre-computed DecisionResult.
"""

LOAN_APPROVAL_DSL = {
    "flow_id": "loan_approval_flow",
    "start_node": "project_decision",
    "nodes": [
        {
            # Step 1: Project runtime payload into execution context.
            # Keys must be present in DecisionResult.payload (from signal.payload).
            "id":   "project_decision",
            "type": "runtime_decision_reference",
            "keys": ["applicant_id", "amount", "risk_score"],
            "next": "risk_gate",
        },
        {
            # Step 2: Route based on the runtime's pre-computed boundary result.
            # risk_gate → True  = boundary triggered → escalate to human review
            # risk_gate → False = boundary not triggered → auto-approve
            "id":        "risk_gate",
            "type":      "boundary",
            "true_next": "human_review",
            "false_next": "auto_approve",
        },
        {
            # Escalate path: suspend for human decision.
            # Resumed via HumanApprovedEvent.
            "id":   "human_review",
            "type": "human_gate",
            "next": "disburse",
        },
        {
            # Standard path: dispatch to auto-approval worker.
            "id":     "auto_approve",
            "type":   "action",
            "worker": "auto_approval_worker",
        },
        {
            # Escalate path terminal: dispatch disbursement after human approval.
            "id":     "disburse",
            "type":   "action",
            "worker": "disbursement_worker",
        },
    ],
}
