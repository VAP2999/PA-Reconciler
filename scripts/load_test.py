"""Correctness-under-load test.

Generates N prior authorizations, each following a random valid status path.
Every status change is emitted via FHIR, often copied via fax, sometimes
re-delivered (duplicates), and sometimes accompanied by a low-confidence fax.
ALL events are then shuffled and fed through the reconciler from many
threads at once. Because the true final status of every PA is known, we can
check the reconciler against ground truth, not just measure speed.

Usage: python -m scripts.load_test --pas 20000 --threads 8
"""
from __future__ import annotations

import argparse
import os
import random
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from app.models import Channel, PAStatus, StatusEvent
from app.reconciler import Reconciler
from app.state_machine import ALLOWED
from app.store import Store

T0 = datetime(2027, 1, 4, tzinfo=timezone.utc)


def generate(n_pas: int, seed: int):
    rng = random.Random(seed)
    events, truth = [], {}
    for i in range(n_pas):
        pa = f"PA-{i:06d}"
        path = [PAStatus.SUBMITTED]
        while len(path) < 6 and ALLOWED[path[-1]] and rng.random() < 0.75:
            path.append(rng.choice(sorted(ALLOWED[path[-1]], key=lambda s: s.value)))
        truth[pa] = path[-1]
        t = T0 + timedelta(minutes=rng.randint(0, 60 * 24 * 30))
        for step, status in enumerate(path):
            t += timedelta(minutes=rng.randint(1, 600))
            base = dict(pa_id=pa, status=status, occurred_at=t)
            fhir = StatusEvent(channel=Channel.FHIR, source_event_id=f"{pa}-cr-{step}", **base)
            events.append(fhir)
            if rng.random() < 0.20:
                events.append(fhir.model_copy())                       # re-delivered duplicate
            if rng.random() < 0.40:
                events.append(StatusEvent(channel=Channel.FAX, source_event_id=f"{pa}-fax-{step}", **base))
            if rng.random() < 0.05:
                events.append(StatusEvent(channel=Channel.FAX, source_event_id=f"{pa}-blurry-{step}",
                                          confidence=0.5, ambiguous_fields=["status"], **base))
    rng.shuffle(events)
    return events, truth


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pas", type=int, default=20000)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    events, truth = generate(args.pas, args.seed)
    db = os.path.join(tempfile.mkdtemp(), "load.db")
    store = Store(db)
    rec = Reconciler(store)

    start = time.perf_counter()
    with ThreadPoolExecutor(args.threads) as pool:
        outcomes = Counter(r.outcome.value for r in pool.map(rec.apply, events, chunksize=256))
    elapsed = time.perf_counter() - start

    conn = store.conn()
    final = {r["pa_id"]: r["status"] for r in conn.execute("SELECT pa_id, status FROM pa_state")}
    mismatches = sum(1 for pa, s in truth.items() if final.get(pa) != s.value)
    review = Counter(r["outcome"] for r in conn.execute("SELECT outcome FROM review_queue"))

    print(f"PAs: {args.pas:,} | events: {len(events):,} (shuffled) | threads: {args.threads}")
    print(f"elapsed: {elapsed:.1f}s | throughput: {len(events) / elapsed:,.0f} events/s")
    print("outcomes:", dict(sorted(outcomes.items())))
    print("review queue:", dict(review))
    print(f"final-state accuracy vs ground truth: {(args.pas - mismatches) / args.pas:.2%} "
          f"({mismatches} mismatches)")

    # Baseline: naive last-write-wins in arrival order, the behaviour you get
    # from a plain "UPDATE status = ?" on every incoming message.
    naive = {}
    for e in events:
        naive[e.pa_id] = e.status
    naive_wrong = sum(1 for pa, s in truth.items() if naive[pa] != s)
    print(f"baseline (naive last-write-wins): {(args.pas - naive_wrong) / args.pas:.2%} correct "
          f"({naive_wrong:,} PAs left in the wrong status)")
    store.close()


if __name__ == "__main__":
    main()
