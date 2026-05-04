"""
trace/model.py
--------------
Minimal TraceEvent dataclass for recording engine execution events.

Each event captures the instance it belongs to, the node that triggered it
(or ``None`` for flow-level events), a string ``event_type``, a UTC timestamp,
and an open ``payload`` dict for type-specific metadata.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class TraceEvent:
    """A single structured event emitted during workflow execution.

    Attributes
    ----------
    instance_id:
        The :class:`~runtime.models.ExecutionInstance` this event belongs to.
    node_id:
        The node that triggered this event, or ``None`` for flow-level events
        (e.g. ``"flow.started"``, ``"flow.succeeded"``).
    event_type:
        Dot-namespaced event name, e.g. ``"node.started"``,
        ``"action.dispatched"``, ``"boundary.triggered"``.
    timestamp:
        UTC datetime when the event was created.
    payload:
        Arbitrary metadata specific to the event type.
    decision_id:
        Set when the event originates from a v2 execution authorized by the
        Decision Runtime Core.  ``None`` for legacy (v1) flows.
    trace_id:
        Correlation id from the originating ``DecisionResult``.  ``None`` for
        legacy flows.
    runtime_authorized:
        ``True`` when this event was emitted inside a ``start_from_decision()``
        execution.  Trace consumers must not treat this as decision authority.
    selected_flow_id:
        The ``flow_id`` authorized by the runtime.  ``None`` for legacy flows.
    """

    instance_id:        str
    node_id:            str | None
    event_type:         str
    timestamp:          datetime
    payload:            dict[str, Any] = field(default_factory=dict)
    decision_id:        str | None     = None
    trace_id:           str | None     = None
    runtime_authorized: bool           = False
    selected_flow_id:   str | None     = None
