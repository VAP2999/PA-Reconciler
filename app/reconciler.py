"""Reconciles PA status events from many channels into one trustworthy state.

Rules, applied in order inside one transaction per event:
1. Idempotency   same (channel, source_event_id) seen before -> DUPLICATE, no-op
2. Confidence    extraction below threshold -> NEEDS_REVIEW, held for a human
3. First sight   no state yet -> APPLIED
4. Ordering      older than current state (payer clock) -> STALE, recorded only
5. Same instant  same time, same status -> CORROBORATED; different status -> CONFLICT
6. Same status   newer but unchanged -> CORROBORATED
7. Transitions   regression not allowed by the state machine -> INVALID_TRANSITION
8. Otherwise     APPLIED, version + 1

Every event is stored, and every outcome except DUPLICATE writes an audit row,
so you can always answer "why is this PA in this status?"
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from app.models import ApplyResult, Outcome, PAStatus, StatusEvent
from app.state_machine import is_allowed
from app.store import Store

REVIEW_OUTCOMES = {Outcome.NEEDS_REVIEW, Outcome.INVALID_TRANSITION, Outcome.CONFLICT}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _now() -> str:
    return _iso(datetime.now(timezone.utc))


class Reconciler:
    def __init__(self, store: Store, confidence_threshold: float = 0.85) -> None:
        self.store = store
        self.confidence_threshold = confidence_threshold

    def apply(self, event: StatusEvent) -> ApplyResult:
        conn = self.store.conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            result = self._apply_in_tx(conn, event)
            conn.execute("COMMIT")
            return result
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def _apply_in_tx(self, conn: sqlite3.Connection, ev: StatusEvent) -> ApplyResult:
        state = conn.execute(
            "SELECT status, status_occurred_at, version FROM pa_state WHERE pa_id = ?", (ev.pa_id,)
        ).fetchone()
        cur_status = PAStatus(state["status"]) if state else None
        cur_at = datetime.fromisoformat(state["status_occurred_at"]) if state else None
        version = state["version"] if state else 0

        # 1. Idempotency: the unique constraint is the source of truth.
        try:
            event_id = conn.execute(
                "INSERT INTO events (pa_id, channel, source_event_id, status, occurred_at,"
                " received_at, confidence, ambiguous_fields, outcome) VALUES (?,?,?,?,?,?,?,?,?)",
                (ev.pa_id, ev.channel.value, ev.source_event_id, ev.status.value,
                 _iso(ev.occurred_at), _now(), ev.confidence, ",".join(ev.ambiguous_fields), "pending"),
            ).lastrowid
        except sqlite3.IntegrityError:
            return ApplyResult(outcome=Outcome.DUPLICATE, pa_id=ev.pa_id, current_status=cur_status,
                               version=version, reason="event already processed")

        outcome, reason = self._decide(ev, cur_status, cur_at)

        if outcome == Outcome.APPLIED:
            version += 1
            conn.execute(
                "INSERT INTO pa_state (pa_id, status, status_occurred_at, version, updated_at)"
                " VALUES (?,?,?,?,?) ON CONFLICT(pa_id) DO UPDATE SET status=excluded.status,"
                " status_occurred_at=excluded.status_occurred_at, version=excluded.version,"
                " updated_at=excluded.updated_at",
                (ev.pa_id, ev.status.value, _iso(ev.occurred_at), version, _now()),
            )
        elif outcome == Outcome.CORROBORATED and cur_at is not None and ev.occurred_at > cur_at:
            conn.execute("UPDATE pa_state SET status_occurred_at = ?, updated_at = ? WHERE pa_id = ?",
                         (_iso(ev.occurred_at), _now(), ev.pa_id))

        conn.execute("UPDATE events SET outcome = ? WHERE id = ?", (outcome.value, event_id))
        conn.execute(
            "INSERT INTO audit_log (pa_id, event_id, outcome, from_status, to_status, reason, logged_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (ev.pa_id, event_id, outcome.value, cur_status.value if cur_status else None,
             ev.status.value, reason, _now()),
        )
        if outcome in REVIEW_OUTCOMES:
            conn.execute(
                "INSERT INTO review_queue (pa_id, event_id, outcome, reason, created_at) VALUES (?,?,?,?,?)",
                (ev.pa_id, event_id, outcome.value, reason, _now()),
            )

        new_status = ev.status if outcome == Outcome.APPLIED else cur_status
        return ApplyResult(outcome=outcome, pa_id=ev.pa_id, current_status=new_status,
                           version=version, reason=reason)

    def _decide(self, ev: StatusEvent, cur: PAStatus | None, cur_at: datetime | None) -> tuple[Outcome, str]:
        if ev.confidence < self.confidence_threshold:
            detail = f"; ambiguous: {', '.join(ev.ambiguous_fields)}" if ev.ambiguous_fields else ""
            return Outcome.NEEDS_REVIEW, f"confidence {ev.confidence:.2f} below {self.confidence_threshold}{detail}"
        if cur is None:
            return Outcome.APPLIED, f"first status seen via {ev.channel.value}"
        if ev.occurred_at < cur_at:
            return Outcome.STALE, f"event from {_iso(ev.occurred_at)} is older than current state ({_iso(cur_at)})"
        if ev.occurred_at == cur_at:
            if ev.status == cur:
                return Outcome.CORROBORATED, f"{ev.channel.value} confirms {cur.value}"
            return Outcome.CONFLICT, f"{ev.channel.value} says {ev.status.value} at the same instant current state says {cur.value}"
        if ev.status == cur:
            return Outcome.CORROBORATED, f"{ev.channel.value} reconfirms {cur.value}"
        if not is_allowed(cur, ev.status):
            return Outcome.INVALID_TRANSITION, f"{cur.value} -> {ev.status.value} is a regression; held for review"
        return Outcome.APPLIED, f"{cur.value} -> {ev.status.value} via {ev.channel.value}"

    # --- read side -------------------------------------------------------
    def get_state(self, pa_id: str) -> dict | None:
        row = self.store.conn().execute("SELECT * FROM pa_state WHERE pa_id = ?", (pa_id,)).fetchone()
        return dict(row) if row else None

    def get_audit(self, pa_id: str) -> list[dict]:
        rows = self.store.conn().execute(
            "SELECT a.outcome, a.from_status, a.to_status, a.reason, a.logged_at, e.channel,"
            " e.source_event_id, e.occurred_at FROM audit_log a JOIN events e ON e.id = a.event_id"
            " WHERE a.pa_id = ? ORDER BY a.id", (pa_id,)).fetchall()
        return [dict(r) for r in rows]

    def review_queue(self) -> list[dict]:
        rows = self.store.conn().execute(
            "SELECT r.id, r.pa_id, r.outcome, r.reason, r.created_at, e.channel,"
            " e.status AS reported_status, e.ambiguous_fields"
            " FROM review_queue r JOIN events e ON e.id = r.event_id WHERE r.resolved = 0 ORDER BY r.id"
        ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["ambiguous_fields"] = [f for f in item["ambiguous_fields"].split(",") if f]
            if "status" in item["ambiguous_fields"]:
                item["reported_status"] = None  # unreadable: never show a guessed value
            out.append(item)
        return out
