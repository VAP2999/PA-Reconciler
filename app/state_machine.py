"""Allowed PA status transitions.

Design note: this table is deliberately *transitively closed*. If A -> B and
B -> C are allowed, A -> C is allowed too. Events arrive out of order and
some intermediate events never arrive at all, so the reconciler often sees
only part of the true path. A closed table means a missing middle event can
never trigger a false alarm. Only genuine regressions are flagged, such as
approved -> pended or anything leaving cancelled.
"""
from app.models import PAStatus as S

ALLOWED: dict[S, frozenset[S]] = {
    S.SUBMITTED: frozenset({S.PENDED, S.APPROVED, S.DENIED, S.CANCELLED}),
    S.PENDED:    frozenset({S.SUBMITTED, S.APPROVED, S.DENIED, S.CANCELLED}),
    S.DENIED:    frozenset({S.SUBMITTED, S.PENDED, S.APPROVED, S.CANCELLED}),  # appeal / overturn
    S.APPROVED:  frozenset({S.CANCELLED}),
    S.CANCELLED: frozenset(),
}


def is_allowed(current: S, new: S) -> bool:
    return new in ALLOWED[current]


def is_transitively_closed() -> bool:
    for a, nexts in ALLOWED.items():
        for b in nexts:
            for c in ALLOWED[b]:
                if c != a and c not in nexts:
                    return False
    return True
