"""
nodes/decision/decision.py
---------------------------
[DEPRECATED — v1 only]

Use ``runtime_decision_reference`` in v2 flows.

The ``decision`` node type implied the orchestrator was producing a decision.
It was not — it was recording static values.  In v2 the orchestrator must
not encode decisions of any kind.  Use ``runtime_decision_reference`` to
copy values from the Decision Runtime Core's payload into context instead.

This module is retained for backward compatibility.  New flows must not use
the ``decision`` node type.

Config keys
-----------
set : dict[str, Any]
    Mapping of context keys to their new static values.  All entries are
    merged into the execution context before the node is considered complete.
    Must not encode business logic or decision criteria.

Example DSL (legacy)::

    - id: record_status
      type: decision
      set:
        status: "pending"
      next: next_node
"""
from __future__ import annotations

from typing import Any

from dsl.compiler import NodeDefinition


def run(node: NodeDefinition, context: dict[str, Any]) -> str | None:
    """Execute a decision node.

    Merges ``node.config["set"]`` into *context* (in-place) and returns
    ``node.next``.

    Parameters
    ----------
    node:
        The compiled decision :class:`~dsl.compiler.NodeDefinition`.
    context:
        Current execution context; mutated in-place with the values from
        ``node.config["set"]``.

    Returns
    -------
    str | None
        ``node.next``, the id of the successor node (``None`` when the
        flow ends here).

    Raises
    ------
    ValueError
        If ``node.config`` does not contain a ``"set"`` key, or its value
        is not a mapping.
    """
    assignments = node.config.get("set")
    if assignments is None:
        raise ValueError(
            f"Decision node {node.id!r} requires 'set' in config"
        )
    if not isinstance(assignments, dict):
        raise ValueError(
            f"Decision node {node.id!r}: 'set' must be a mapping, "
            f"got {type(assignments).__name__}"
        )

    context.update(assignments)
    return node.next
