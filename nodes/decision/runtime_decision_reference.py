"""
nodes/decision/runtime_decision_reference.py
---------------------------------------------
Runtime decision reference node (v2 replacement for the deprecated
``decision`` node).

Copies values from the Decision Runtime Core's payload — already injected
into ``context["__runtime__"]["payload"]`` by ``start_from_decision()`` —
into the execution context.

This node does NOT:
- evaluate expressions
- produce decision outcomes
- encode business rules

It is a read-only projection of what the runtime has already decided.

Config keys
-----------
keys : list[str]  (optional)
    When present, only the listed keys are copied from the runtime payload.
    When absent, the entire payload is merged into context.

Example DSL::

    - id: project_runtime_data
      type: runtime_decision_reference
      keys:
        - approved
        - risk_tier
      next: route_by_tier
"""
from __future__ import annotations

from typing import Any

from dsl.compiler import NodeDefinition


def run(node: NodeDefinition, context: dict[str, Any]) -> str | None:
    """Copy values from the runtime decision payload into execution context.

    Parameters
    ----------
    node:
        The compiled runtime_decision_reference
        :class:`~dsl.compiler.NodeDefinition`.
    context:
        Current execution context.  Must contain ``"__runtime__"`` (injected
        by :func:`~runtime.engine.start_from_decision`).

    Returns
    -------
    str | None
        ``node.next``, the id of the successor node.

    Raises
    ------
    ValueError
        If ``context["__runtime__"]`` is absent — this node type requires
        the v2 entrypoint :func:`~runtime.engine.start_from_decision`.
    """
    runtime = context.get("__runtime__")
    if runtime is None:
        raise ValueError(
            f"runtime_decision_reference node {node.id!r} requires runtime context. "
            "Use start_from_decision() — this node type is not compatible with "
            "the legacy start() entrypoint."
        )

    payload: dict[str, Any] = runtime.get("payload", {})
    keys: list[str] | None = node.config.get("keys")

    if keys is not None:
        for k in keys:
            if k in payload:
                context[k] = payload[k]
    else:
        # Merge all runtime payload keys into context
        context.update(payload)

    return node.next
