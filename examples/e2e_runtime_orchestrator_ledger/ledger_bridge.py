"""
examples/e2e_runtime_orchestrator_ledger/ledger_bridge.py
-----------------------------------------------------------
Step 4 of the E2E demo: Ledger commit.

Responsibilities
----------------
- Accept a runtime DecisionResult (Pydantic) and a list of orchestrator
  trace records (plain dicts from to_ledger_record())
- Build ledger Event objects conforming to the k2 ledger schema
- Append events to the Ledger and return the results

Architecture proof
------------------
- The ledger ONLY records — it does not evaluate, decide, or route.
- Events carry decision_id and trace_id proving provenance from the runtime.
- Two event types are committed:
    StepType.decision  — the runtime's DecisionResult (what was decided)
    StepType.outcome   — the orchestrator's ExecutionResult (what was done)

Event schema (k2 ledger)
------------------------
Required fields:
    event_id       str   — unique per-event UUID
    trace_id       str   — groups events from one decision-execution cycle
    step_type      StepType enum
    event_type     str
    actor_type     str
    actor_id       str
    timestamp      str   — MUST be "YYYY-MM-DDTHH:MM:SSZ" (UTC, no fractional seconds)
    payload        dict
    schema_version str   — must be "1.0" (supported by InMemoryEventStore default)
"""
from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ── Path setup ────────────────────────────────────────────────────────────────
_ORCH_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_LEDGER = _ORCH_ROOT.parent.parent / "ledger" / "decision-trace-ledger-core-k2"
_LEDGER_ROOT = Path(os.environ.get("DECISION_LEDGER_CORE_PATH", str(_DEFAULT_LEDGER)))
sys.path.insert(0, str(_LEDGER_ROOT))
# ─────────────────────────────────────────────────────────────────────────────

from core.event import Event
from core.enums import StepType
from core.ledger import Ledger


def _utc_now() -> str:
    """Return current UTC time in the format the k2 ledger requires."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_decision_event(
    decision_event_dict: dict[str, Any],
    trace_id: str,
) -> Event:
    """Build a ledger Event from the output of decision_result_to_ledger_event().

    The payload carries all canonical runtime fields (decision_id, outcome,
    boundary_results, etc.) proving this event originated from the runtime.
    """
    return Event(
        event_id=str(uuid.uuid4()),
        trace_id=trace_id,
        step_type=StepType.decision,
        event_type=decision_event_dict["event_type"],    # "runtime.decision.produced"
        actor_type="runtime",
        actor_id="decision-runtime-core",
        timestamp=_utc_now(),
        payload=decision_event_dict,
        schema_version="1.0",
        aggregate_id=decision_event_dict.get("decision_id"),
        correlation_id=trace_id,
        metadata={
            "schema_version": decision_event_dict.get("schema_version", "decision-result/v1"),
            "decision_type": decision_event_dict.get("decision_type"),
        },
    )


def build_execution_event(
    execution_result: Any,          # orchestrator ExecutionResult dataclass
    trace_id: str,
    decision_id: str,
) -> Event:
    """Build a ledger Event from the orchestrator's ExecutionResult.

    The payload carries execution status, output, and trace correlation ids.
    The actor_id is 'orchestrator' — it executed, it did not decide.
    """
    return Event(
        event_id=str(uuid.uuid4()),
        trace_id=trace_id,
        step_type=StepType.outcome,
        event_type="orchestrator.execution.completed",
        actor_type="orchestrator",
        actor_id="multi-agent-orchestrator-core-v2",
        timestamp=_utc_now(),
        payload={
            "execution_id": execution_result.execution_id,
            "decision_id": decision_id,
            "trace_id": trace_id,
            "status": execution_result.status,
            "output": execution_result.output,
            "trace_event_count": len(execution_result.trace_events),
        },
        schema_version="1.0",
        aggregate_id=decision_id,
        causation_id=decision_id,
        correlation_id=trace_id,
        metadata={"execution_id": execution_result.execution_id},
    )


def commit_to_ledger(
    ledger: Ledger,
    decision_event: Event,
    execution_event: Event,
) -> dict[str, Any]:
    """Append the decision and execution events to the ledger.

    Returns a summary dict with both append results.
    The chain is: decision (seq=1) → execution (seq=2) within the same trace.
    """
    result_decision = ledger.append(decision_event)
    result_execution = ledger.append(execution_event)

    return {
        "decision_event": result_decision,
        "execution_event": result_execution,
    }
