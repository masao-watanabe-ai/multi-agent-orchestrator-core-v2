"""
nodes/decision/boundary.py
---------------------------
Boundary node: routes execution based on a pre-computed result from the
Decision Runtime Core.

v2 behaviour (preferred)
------------------------
When the execution context contains ``"__runtime__"`` (injected by
:func:`~runtime.engine.start_from_decision`) and the node's id is present in
``boundary_results``, the runtime's pre-computed result is used directly.
No expression is evaluated here — the runtime has already decided.

v1 / legacy behaviour (fallback)
---------------------------------
When no runtime context is available, the node falls back to evaluating
``config["expression"]`` using
:func:`~runtime.decision_contract.evaluate`.  This path is legacy-only;
new flows should always supply boundary results through the Decision
Runtime Core.

A boundary marks a semantically significant branch point — a compliance
gate, a risk threshold, a policy checkpoint — where the branching outcome
must originate from the runtime, not from logic embedded here.

Config keys
-----------
expression : str  (legacy; required when runtime boundary result is absent)
    A binary comparison expression, e.g. ``"risk_score > 80"``.

Example DSL (v2 — runtime drives routing)::

    - id: risk_gate
      type: boundary
      true_next: escalate
      false_next: auto_approve
      # no expression needed: routing comes from DecisionResult.boundary_results

Example DSL (v1 legacy — expression-based routing)::

    - id: risk_gate
      type: boundary
      expression: "risk_score > 80"
      true_next: escalate
      false_next: auto_approve
"""
from __future__ import annotations

from typing import Any

from dsl.compiler import NodeDefinition
from runtime.decision_contract import evaluate


def run(node: NodeDefinition, context: dict[str, Any]) -> str | None:
    """Execute a boundary node.

    In v2 flows (started via ``start_from_decision``), reads the routing
    result from ``context["__runtime__"]["boundary_results"][node.id]``.

    In legacy flows (started via ``start``), evaluates ``config["expression"]``
    and routes accordingly.

    Parameters
    ----------
    node:
        The compiled boundary :class:`~dsl.compiler.NodeDefinition`.
    context:
        Current execution context.

    Returns
    -------
    str | None
        The id of the next node to execute, or ``None`` if the taken branch
        has no successor.

    Raises
    ------
    ValueError
        If no runtime boundary result is available and ``config`` does not
        contain an ``"expression"`` key.
    """
    # v2 path: runtime has already decided
    runtime = context.get("__runtime__")
    if runtime is not None:
        boundary_results: dict[str, bool] = runtime.get("boundary_results", {})
        if node.id in boundary_results:
            result = boundary_results[node.id]
            return node.true_next if result else node.false_next

    # v1 legacy path: expression-based evaluation
    expression = node.config.get("expression")
    if expression is None:
        raise ValueError(
            f"Boundary node {node.id!r} requires either a runtime boundary_result "
            "(via DecisionResult.boundary_results) or 'expression' in config "
            "(legacy mode)."
        )

    result = evaluate(expression, context)
    return node.true_next if result else node.false_next
