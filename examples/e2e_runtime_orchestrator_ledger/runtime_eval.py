"""
examples/e2e_runtime_orchestrator_ledger/runtime_eval.py
----------------------------------------------------------
Step 1 of the E2E demo: Runtime evaluation.

Responsibilities
----------------
- Build a Signal from raw application data
- Build a minimal DecisionFlow for the runtime engine
- Call DecisionRuntimeEngine.evaluate() — the ONLY place a decision is made
- Convert the runtime's Pydantic DecisionResult to the orchestrator's
  dataclass DecisionResult (field-for-field; no logic added)

Architecture proof
------------------
- This module is the ONLY decision point in the entire E2E chain.
- The bridge function converts types, not semantics.
- The orchestrator's DecisionResult carries exactly what the runtime produced.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

# ── Path setup ────────────────────────────────────────────────────────────────
# Orchestrator root (2 levels up from examples/e2e_runtime_orchestrator_ledger/)
_ORCH_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ORCH_ROOT))

# Runtime-core root — override via DECISION_RUNTIME_CORE_PATH env var
import os as _os
_DEFAULT_RUNTIME = _ORCH_ROOT.parent.parent / "Decision Runtime Core" / "decision-runtime-core"
_RUNTIME_ROOT = Path(_os.environ.get("DECISION_RUNTIME_CORE_PATH", str(_DEFAULT_RUNTIME)))
sys.path.insert(0, str(_RUNTIME_ROOT))
# ─────────────────────────────────────────────────────────────────────────────

from backend.app.models.flow import DecisionFlow, DecisionNode, NodeType
from backend.app.models.signal import Signal, SignalValueType
from backend.app.runtime.engine import DecisionRuntimeEngine
from backend.app.models.decision import DecisionResult as RuntimeDecisionResult

# Orchestrator's DecisionResult dataclass (import after path is set)
from runtime.decision_result import DecisionResult as OrchestratorDecisionResult


# ── Signal factory ────────────────────────────────────────────────────────────

def build_signal(amount: int, risk_score: int) -> Signal:
    """Create a loan application signal with the given parameters."""
    return Signal(
        name="loan_application",
        value_type=SignalValueType.JSON,
        type="loan_application",
        confidence=0.92,
        payload={
            "applicant_id": "APP-001",
            "amount": amount,
            "risk_score": risk_score,
        },
        source="loan_origination_system",
    )


# ── Runtime flow (for DecisionRuntimeEngine) ──────────────────────────────────
#
# This is the runtime's internal evaluation graph — NOT the orchestrator flow.
# It decides which node to select and whether any boundary fires.
#
# Nodes:
#   loan_decision  — DECISION node: matches when confidence > 0.8
#                    action includes selected_flow_id for the orchestrator
#   risk_gate      — BOUNDARY node: fires when risk_score > 60 → escalate
#   fallback       — FALLBACK: used when no DECISION node matches

def _build_runtime_flow() -> DecisionFlow:
    return DecisionFlow(
        flow_id="loan_risk_evaluation",
        name="Loan Risk Evaluation",
        version="1.0.0",
        entry_node_id="loan_decision",
        nodes=[
            DecisionNode(
                id="loan_decision",
                name="Loan Decision",
                node_type=NodeType.DECISION,
                condition="confidence > 0.8",
                priority=5,
                action={
                    # The runtime explicitly declares which orchestrator flow to trigger.
                    # The bridge reads this — it does not choose the flow itself.
                    "selected_flow_id": "loan_approval_flow",
                    "approval_type": "auto",
                },
                config={"contract_type": "loan_approval", "contract_version": "1.0.0"},
            ),
            DecisionNode(
                id="risk_gate",
                name="Risk Gate",
                node_type=NodeType.BOUNDARY,
                condition="payload.risk_score > 60",
                effect="escalate",
                severity="high",
                config={"contract_type": "risk_boundary", "contract_version": "1.0.0"},
            ),
            DecisionNode(
                id="fallback",
                name="Fallback",
                node_type=NodeType.FALLBACK,
                config={"contract_type": "fallback", "contract_version": "1.0.0"},
            ),
        ],
        edges=[],
        metadata={"resolution_policy": {"strategy": "priority"}},
    )


# ── Runtime evaluation ────────────────────────────────────────────────────────

def evaluate_runtime(signal: Signal) -> RuntimeDecisionResult:
    """Evaluate the signal through the Decision Runtime Engine.

    This is the ONLY function that produces a decision.
    The engine evaluates all DECISION nodes, selects the best match,
    then applies all BOUNDARY nodes.

    Returns the canonical RuntimeDecisionResult with:
    - decision_id, trace_id, decision_type (canonical string fields)
    - selected_flow_id (extracted from the selected node's action payload)
    - outcome, confidence, reason
    - boundary_results (one per BOUNDARY node)
    - human_gate_required (True when escalate boundary fired)
    """
    flow = _build_runtime_flow()
    result: RuntimeDecisionResult = DecisionRuntimeEngine().evaluate(signal, flow)

    # Extract the orchestrator's target flow from the selected node's action.
    # The runtime embedded this in the decision node's action — the bridge reads it.
    selected_flow_id = (result.action or {}).get("selected_flow_id", "loan_approval_flow")
    result = result.model_copy(update={"selected_flow_id": selected_flow_id})

    return result


# ── Conversion bridge ────────────────────────────────────────────────────────
#
# Converts the runtime-core's Pydantic DecisionResult to the orchestrator's
# dataclass DecisionResult.  This bridge transfers types, NOT logic.
# Every field value originates from the runtime — nothing is invented here.

def to_orchestrator_decision_result(
    runtime_dr: RuntimeDecisionResult,
    signal: Signal,
) -> OrchestratorDecisionResult:
    """Convert a runtime-core DecisionResult to the orchestrator contract.

    Field mapping:
        decision_id        ← runtime_dr.decision_id   (canonical str, from id UUID)
        trace_id           ← str(runtime_dr.trace_id) (UUID → str)
        decision_type      ← runtime_dr.decision_type  (canonical str, from status)
        selected_flow_id   ← runtime_dr.selected_flow_id (from decision node action)
        outcome            ← runtime_dr.outcome.value  (enum → str)
        confidence         ← runtime_dr.confidence
        reason             ← runtime_dr.reason
        boundary_results   ← {br.boundary_id: br.triggered for br in runtime_dr.boundary_results}
        human_gate_required← status == pending_human
        payload            ← signal.payload (applicant data for execution context)
    """
    # boundary_results: dict[str, bool] as required by the orchestrator's boundary node.
    # triggered=True means the boundary condition fired → routes to true_next.
    boundary_map: dict[str, bool] = {
        br.boundary_id: br.triggered
        for br in runtime_dr.boundary_results
    }

    return OrchestratorDecisionResult(
        decision_id=runtime_dr.decision_id,
        trace_id=str(runtime_dr.trace_id),
        decision_type=runtime_dr.decision_type,
        selected_flow_id=runtime_dr.selected_flow_id,
        outcome=runtime_dr.outcome.value,
        confidence=runtime_dr.confidence,
        reason=runtime_dr.reason,
        boundary_results=boundary_map,
        # human_gate_required is True when the escalate boundary fired → status=pending_human
        human_gate_required=(runtime_dr.status.value == "pending_human"),
        # Signal payload flows into the orchestrator's execution context via
        # runtime_decision_reference.  The runtime doesn't change this data —
        # it passes through as-is.
        payload=dict(signal.payload),
    )
