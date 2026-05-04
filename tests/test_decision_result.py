"""
tests/test_decision_result.py
------------------------------
Tests for v2 architectural enforcement.

Covers:
  - runtime/decision_result.py         (DecisionResult, ExecutionResult, to_execution_result)
  - runtime/engine.py                  (start_from_decision, FlowMismatchError)
  - nodes/decision/boundary.py         (runtime-based routing)
  - nodes/decision/runtime_decision_reference.py
  - trace/model.py                     (runtime fields on TraceEvent)
  - trace/ledger_adapter.py            (runtime fields in ledger records)
"""
from __future__ import annotations

import inspect

import pytest

from dsl.compiler import FlowDefinition, NodeDefinition
from runtime.decision_result import (
    DecisionResult,
    ExecutionRequest,
    ExecutionResult,
    RuntimeBoundaryResult,
    RuntimeDecisionRef,
    to_execution_result,
)
from runtime.engine import FlowMismatchError, start_from_decision
from runtime.models import NodeState
from trace.collector import InMemoryTraceCollector


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _flow(flow_id: str, start_node: str, nodes: list[NodeDefinition]) -> FlowDefinition:
    return FlowDefinition(
        flow_id=flow_id,
        start_node=start_node,
        nodes_by_id={n.id: n for n in nodes},
    )


def _dr(
    flow_id: str = "test_flow",
    *,
    decision_id: str = "dr_001",
    trace_id: str = "tr_001",
    outcome: str = "approved",
    boundary_results: dict | None = None,
    payload: dict | None = None,
) -> DecisionResult:
    return DecisionResult(
        decision_id=decision_id,
        trace_id=trace_id,
        decision_type="approval",
        selected_flow_id=flow_id,
        outcome=outcome,
        boundary_results=boundary_results or {},
        payload=payload or {},
    )


# ---------------------------------------------------------------------------
# DecisionResult model
# ---------------------------------------------------------------------------

class TestDecisionResult:
    def test_required_fields(self):
        dr = _dr()
        assert dr.decision_id == "dr_001"
        assert dr.trace_id == "tr_001"
        assert dr.decision_type == "approval"
        assert dr.selected_flow_id == "test_flow"
        assert dr.outcome == "approved"

    def test_optional_defaults(self):
        dr = _dr()
        assert dr.confidence is None
        assert dr.reason is None
        assert dr.boundary_results == {}
        assert dr.human_gate_required is False
        assert dr.payload == {}

    def test_boundary_results_stored(self):
        dr = _dr(boundary_results={"gate": True})
        assert dr.boundary_results["gate"] is True

    def test_payload_stored(self):
        dr = _dr(payload={"score": 99})
        assert dr.payload["score"] == 99


class TestRuntimeDecisionRef:
    def test_fields(self):
        ref = RuntimeDecisionRef(decision_id="dr_1", payload_keys=["score"])
        assert ref.decision_id == "dr_1"
        assert ref.payload_keys == ["score"]


class TestRuntimeBoundaryResult:
    def test_fields(self):
        br = RuntimeBoundaryResult(node_id="gate", result=True, reason="above threshold")
        assert br.node_id == "gate"
        assert br.result is True
        assert br.reason == "above threshold"


class TestExecutionRequest:
    def test_wraps_decision_result(self):
        dr = _dr()
        req = ExecutionRequest(decision_result=dr, context={"user": "alice"})
        assert req.decision_result is dr
        assert req.context["user"] == "alice"


# ---------------------------------------------------------------------------
# start_from_decision — authorization
# ---------------------------------------------------------------------------

class TestStartFromDecisionAuth:
    def test_succeeds_when_flow_id_matches(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {"x": 1}}),
        ])
        instance = start_from_decision(flow, _dr("test_flow"))
        assert instance.status == NodeState.SUCCEEDED

    def test_raises_flow_mismatch_when_ids_differ(self):
        flow = _flow("flow_a", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        with pytest.raises(FlowMismatchError) as exc_info:
            start_from_decision(flow, _dr("flow_b"))
        assert exc_info.value.flow_id == "flow_a"
        assert exc_info.value.selected_flow_id == "flow_b"

    def test_flow_mismatch_error_message_is_clear(self):
        flow = _flow("flow_a", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        with pytest.raises(FlowMismatchError, match="flow_a"):
            start_from_decision(flow, _dr("flow_b"))

    def test_requires_decision_result_in_signature(self):
        """start_from_decision signature enforces DecisionResult — no bypass."""
        sig = inspect.signature(start_from_decision)
        params = list(sig.parameters)
        assert "decision_result" in params
        # decision_result is the second positional param — no default
        assert sig.parameters["decision_result"].default is inspect.Parameter.empty

    def test_cannot_execute_without_decision_result(self):
        """Calling start_from_decision without decision_result raises TypeError."""
        flow = _flow("f", "d1", [NodeDefinition(id="d1", type="decision", config={"set": {}})])
        with pytest.raises(TypeError):
            start_from_decision(flow)  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# start_from_decision — context injection
# ---------------------------------------------------------------------------

class TestStartFromDecisionContext:
    def test_injects_runtime_key(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        instance = start_from_decision(flow, _dr("test_flow"))
        assert "__runtime__" in instance.context

    def test_runtime_key_carries_decision_id(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        instance = start_from_decision(flow, _dr("test_flow", decision_id="dr_xyz"))
        assert instance.context["__runtime__"]["decision_id"] == "dr_xyz"

    def test_runtime_key_carries_trace_id(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        instance = start_from_decision(flow, _dr("test_flow", trace_id="tr_abc"))
        assert instance.context["__runtime__"]["trace_id"] == "tr_abc"

    def test_runtime_key_carries_boundary_results(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        dr = _dr("test_flow", boundary_results={"gate": True})
        instance = start_from_decision(flow, dr)
        assert instance.context["__runtime__"]["boundary_results"]["gate"] is True

    def test_provided_context_is_preserved(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        instance = start_from_decision(flow, _dr("test_flow"), context={"user": "alice"})
        assert instance.context["user"] == "alice"

    def test_caller_context_not_mutated(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        original = {"x": 1}
        start_from_decision(flow, _dr("test_flow"), context=original)
        assert "__runtime__" not in original


# ---------------------------------------------------------------------------
# start_from_decision — trace events
# ---------------------------------------------------------------------------

class TestStartFromDecisionTrace:
    def test_emits_flow_started(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        c = InMemoryTraceCollector()
        start_from_decision(flow, _dr("test_flow"), emitter=c)
        assert "flow.started" in c.event_types()

    def test_emits_execution_authorized(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        c = InMemoryTraceCollector()
        start_from_decision(flow, _dr("test_flow"), emitter=c)
        assert "execution.authorized" in c.event_types()

    def test_execution_authorized_carries_decision_id(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        c = InMemoryTraceCollector()
        start_from_decision(flow, _dr("test_flow", decision_id="dr_xyz"), emitter=c)
        ev = c.by_type("execution.authorized")[0]
        assert ev.payload["decision_id"] == "dr_xyz"

    def test_all_trace_events_have_decision_id(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        c = InMemoryTraceCollector()
        start_from_decision(flow, _dr("test_flow", decision_id="dr_001"), emitter=c)
        for ev in c.list_events():
            assert ev.decision_id == "dr_001"

    def test_all_trace_events_have_trace_id(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        c = InMemoryTraceCollector()
        start_from_decision(flow, _dr("test_flow", trace_id="tr_001"), emitter=c)
        for ev in c.list_events():
            assert ev.trace_id == "tr_001"

    def test_all_trace_events_are_runtime_authorized(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        c = InMemoryTraceCollector()
        start_from_decision(flow, _dr("test_flow"), emitter=c)
        for ev in c.list_events():
            assert ev.runtime_authorized is True

    def test_all_trace_events_have_selected_flow_id(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        c = InMemoryTraceCollector()
        start_from_decision(flow, _dr("test_flow"), emitter=c)
        for ev in c.list_events():
            assert ev.selected_flow_id == "test_flow"

    def test_legacy_start_events_are_not_runtime_authorized(self):
        from runtime.engine import start
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        c = InMemoryTraceCollector()
        start(flow, {}, emitter=c)
        for ev in c.list_events():
            assert ev.runtime_authorized is False
            assert ev.decision_id is None


# ---------------------------------------------------------------------------
# Boundary node — runtime-based routing
# ---------------------------------------------------------------------------

class TestBoundaryRuntimeRouting:
    def test_routes_true_from_runtime(self):
        flow = _flow("test_flow", "gate", [
            NodeDefinition(
                id="gate", type="boundary",
                true_next="high", false_next="low",
                config={},
            ),
            NodeDefinition(id="high", type="decision", config={"set": {"band": "high"}}),
            NodeDefinition(id="low",  type="decision", config={"set": {"band": "low"}}),
        ])
        dr = _dr("test_flow", boundary_results={"gate": True})
        instance = start_from_decision(flow, dr)
        assert instance.status == NodeState.SUCCEEDED
        assert instance.context["band"] == "high"

    def test_routes_false_from_runtime(self):
        flow = _flow("test_flow", "gate", [
            NodeDefinition(
                id="gate", type="boundary",
                true_next="high", false_next="low",
                config={},
            ),
            NodeDefinition(id="high", type="decision", config={"set": {"band": "high"}}),
            NodeDefinition(id="low",  type="decision", config={"set": {"band": "low"}}),
        ])
        dr = _dr("test_flow", boundary_results={"gate": False})
        instance = start_from_decision(flow, dr)
        assert instance.context["band"] == "low"

    def test_boundary_does_not_evaluate_expressions_in_v2(self):
        """In v2 the boundary routes from runtime result, ignoring any expression."""
        flow = _flow("test_flow", "gate", [
            NodeDefinition(
                id="gate", type="boundary",
                true_next="high", false_next="low",
                # expression says one thing; runtime says another
                config={"expression": "score > 50"},
            ),
            NodeDefinition(id="high", type="decision", config={"set": {"band": "high"}}),
            NodeDefinition(id="low",  type="decision", config={"set": {"band": "low"}}),
        ])
        # runtime says False — score > 50 would be True if evaluated, but runtime wins
        dr = _dr("test_flow", boundary_results={"gate": False}, payload={"score": 80})
        instance = start_from_decision(flow, dr, context={"score": 80})
        assert instance.context["band"] == "low"

    def test_boundary_falls_back_to_expression_without_runtime_result(self):
        """Boundary node without runtime result uses expression (legacy path)."""
        flow = _flow("test_flow", "gate", [
            NodeDefinition(
                id="gate", type="boundary",
                true_next="high", false_next="low",
                config={"expression": "score > 50"},
            ),
            NodeDefinition(id="high", type="decision", config={"set": {"band": "high"}}),
            NodeDefinition(id="low",  type="decision", config={"set": {"band": "low"}}),
        ])
        # boundary_results does not include "gate" → falls back to expression
        dr = _dr("test_flow", boundary_results={})
        instance = start_from_decision(flow, dr, context={"score": 80})
        assert instance.context["band"] == "high"

    def test_boundary_no_expression_no_runtime_raises(self):
        """Boundary with no runtime result and no expression must raise."""
        flow = _flow("test_flow", "gate", [
            NodeDefinition(id="gate", type="boundary", true_next="ok", false_next="ok", config={}),
            NodeDefinition(id="ok", type="decision", config={"set": {}}),
        ])
        dr = _dr("test_flow", boundary_results={})
        with pytest.raises(ValueError, match="expression"):
            start_from_decision(flow, dr)


# ---------------------------------------------------------------------------
# runtime_decision_reference node
# ---------------------------------------------------------------------------

class TestRuntimeDecisionReference:
    def test_copies_full_payload_into_context(self):
        flow = _flow("test_flow", "ref", [
            NodeDefinition(id="ref", type="runtime_decision_reference", config={}),
        ])
        dr = _dr("test_flow", payload={"score": 99, "approved": True})
        instance = start_from_decision(flow, dr)
        assert instance.context["score"] == 99
        assert instance.context["approved"] is True

    def test_copies_only_selected_keys(self):
        flow = _flow("test_flow", "ref", [
            NodeDefinition(
                id="ref", type="runtime_decision_reference",
                config={"keys": ["score"]},
            ),
        ])
        dr = _dr("test_flow", payload={"score": 99, "internal": "hidden"})
        instance = start_from_decision(flow, dr)
        assert instance.context["score"] == 99
        assert "internal" not in instance.context

    def test_advances_to_next_node(self):
        flow = _flow("test_flow", "ref", [
            NodeDefinition(
                id="ref", type="runtime_decision_reference",
                next="done",
                config={},
            ),
            NodeDefinition(id="done", type="decision", config={"set": {"finished": True}}),
        ])
        dr = _dr("test_flow")
        instance = start_from_decision(flow, dr)
        assert instance.status == NodeState.SUCCEEDED
        assert instance.context["finished"] is True

    def test_fails_without_runtime_context(self):
        """runtime_decision_reference must not work with legacy start()."""
        from nodes.decision.runtime_decision_reference import run
        from dsl.compiler import NodeDefinition as ND
        node = ND(id="ref", type="runtime_decision_reference", config={})
        with pytest.raises(ValueError, match="runtime context"):
            run(node, {})

    def test_decision_node_does_not_produce_logic(self):
        """Deprecated decision node copies static values — no evaluation."""
        from nodes.decision.decision import run
        node = NodeDefinition(
            id="d", type="decision",
            config={"set": {"status": "pending"}},
        )
        ctx: dict = {}
        run(node, ctx)
        assert ctx["status"] == "pending"


# ---------------------------------------------------------------------------
# Ledger records — runtime fields
# ---------------------------------------------------------------------------

class TestLedgerRuntimeFields:
    def test_v2_ledger_record_includes_runtime_fields(self):
        from trace.ledger_adapter import to_ledger_record
        from trace.model import TraceEvent
        from datetime import datetime, timezone

        ev = TraceEvent(
            instance_id="i1", node_id=None,
            event_type="flow.started",
            timestamp=datetime.now(tz=timezone.utc),
            decision_id="dr_1",
            trace_id="tr_1",
            runtime_authorized=True,
            selected_flow_id="my_flow",
        )
        record = to_ledger_record(ev)
        assert record["decision_id"] == "dr_1"
        assert record["trace_id"] == "tr_1"
        assert record["runtime_authorized"] is True
        assert record["selected_flow_id"] == "my_flow"

    def test_legacy_ledger_record_has_no_runtime_fields(self):
        from trace.ledger_adapter import to_ledger_record
        from trace.model import TraceEvent
        from datetime import datetime, timezone

        ev = TraceEvent(
            instance_id="i1", node_id=None,
            event_type="flow.started",
            timestamp=datetime.now(tz=timezone.utc),
        )
        record = to_ledger_record(ev)
        assert set(record.keys()) == {"instance_id", "node_id", "event_type", "timestamp", "payload"}

    def test_v2_execution_produces_ledger_records_with_decision_id(self):
        from trace.ledger_adapter import to_ledger_record

        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        c = InMemoryTraceCollector()
        dr = _dr("test_flow", decision_id="dr_ledger")
        instance = start_from_decision(flow, dr, emitter=c)
        records = [to_ledger_record(ev) for ev in c.list_events()]
        for record in records:
            assert record.get("decision_id") == "dr_ledger"


# ---------------------------------------------------------------------------
# ExecutionResult
# ---------------------------------------------------------------------------

class TestExecutionResult:
    def test_to_execution_result(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {"result": "ok"}}),
        ])
        c = InMemoryTraceCollector()
        dr = _dr("test_flow")
        instance = start_from_decision(flow, dr, emitter=c)
        er = to_execution_result(instance, dr, c.list_events())
        assert er.execution_id == instance.instance_id
        assert er.decision_id == "dr_001"
        assert er.trace_id == "tr_001"
        assert er.status == "succeeded"
        assert er.output["result"] == "ok"
        assert len(er.trace_events) > 0

    def test_execution_result_strips_runtime_key_from_output(self):
        flow = _flow("test_flow", "d1", [
            NodeDefinition(id="d1", type="decision", config={"set": {}}),
        ])
        dr = _dr("test_flow")
        instance = start_from_decision(flow, dr)
        er = to_execution_result(instance, dr)
        assert "__runtime__" not in er.output
