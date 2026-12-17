# PA Status Reconciler

![Demo: one PA, three channels, out-of-order updates](demo.gif)

A small service that keeps one correct status for each prior authorization (PA) when updates arrive from several channels at once: duplicated, late, out of order, or unreadable.

## Why this problem

From January 2027, CMS requires many payers to offer a FHIR-based Prior Authorization API. Drugs are excluded from that requirement. A pharmacy platform that handles both medical and pharmacy benefits will therefore receive PA updates through structured APIs *and* through fax, portals and manual entry, often about the same request. If each incoming message simply overwrites the status, a late fax can flip an approved PA back to "pended", and a pharmacist acts on the wrong information.

## What it does

Every update, from any channel, becomes a `StatusEvent` and goes through the same rules inside one database transaction:

| # | Rule | Result |
|---|------|--------|
| 1 | Same `(channel, source_event_id)` seen before | `duplicate`, no change |
| 2 | Extraction confidence below threshold | `needs_review`, held for a human |
| 3 | First event for this PA | `applied` |
| 4 | Older (payer clock) than current state | `stale`, recorded, not applied |
| 5 | Same instant: same status / different status | `corroborated` / `conflict` (held) |
| 6 | Newer, same status | `corroborated` |
| 7 | Transition not allowed (e.g. approved → pended) | `invalid_transition`, held |
| 8 | Otherwise | `applied`, version + 1 |

Every event is stored and every decision is written to an audit log, so "why is this PA approved?" always has an answer.

**Two design choices worth calling out**

- **Flag, don't guess.** An unreadable fax or a contradictory update never changes state. It goes to a review queue with the reason, and an unreadable status is shown as `null`, not as a guess.
- **The transition table is transitively closed.** Some intermediate events never arrive. If denied → submitted → approved is valid, denied → approved must be valid too, or every missing appeal event would raise a false alarm. Only real regressions get flagged. A test enforces this property.

## Results

`python -m scripts.load_test --pas 20000 --threads 8`

20,000 PAs, each following a random valid path, produce ~80,000 events: 20% re-delivered duplicates, 40% copied by fax, 5% low-confidence faxes. All events are **fully shuffled** (a deliberate worst case) and processed by 8 concurrent threads.

```
events: 80,169 (shuffled) | threads: 8
throughput: ~9,300 events/s (SQLite, single process, Apple Silicon MacBook Pro)
final-state accuracy vs ground truth: 100.00% (0 mismatches)
baseline (naive last-write-wins): 54.47% correct (9,105 PAs left in the wrong status)
```

### Latency under concurrency

`python -m scripts.load_test --threads 1` vs `--threads 8` (Apple Silicon MacBook Pro):

| Threads | Events/s | p50 | p95 | p99 | max |
|---|---|---|---|---|---|
| 1 | 7,121 | 0.06 ms | 0.15 ms | 0.95 ms | 133 ms |
| 8 | 9,323 | 0.06 ms | 0.51 ms | 4.53 ms | 1,793 ms |

Eight threads bought 31% more throughput, but p99 rose about 5x and the worst case reached 1.8 s, while the median didn't move. The likely cause: SQLite allows one writer at a time, so threads queue on the write lock and the cost lands in the tail. On Postgres, locking per PA row would let unrelated PAs proceed in parallel.

The baseline is what a plain `UPDATE status = ?` per message produces on the same stream.

## Run it

```bash
pip install -r requirements.txt
python -m pytest -q              # 17 tests
python -m scripts.demo           # one PA, three channels, out-of-order updates
python -m scripts.load_test      # correctness under load
uvicorn app.api:app --reload     # API at http://localhost:8000/docs
```

Endpoints: `POST /events/fhir`, `POST /events/fax`, `POST /events/manual`, `GET /pa/{id}`, `GET /pa/{id}/audit`, `GET /review-queue`.

## Layout

```
app/models.py           StatusEvent, statuses, outcomes
app/state_machine.py    allowed transitions (transitively closed)
app/reconciler.py       the rules above, one transaction per event
app/store.py            SQLite schema; WAL + BEGIN IMMEDIATE for concurrency
app/adapters/fhir.py    ClaimResponse -> StatusEvent (versioned idempotency key)
app/adapters/fax.py     OCR text -> StatusEvent via rules or Claude, Pydantic-validated
scripts/load_test.py    shuffled, concurrent, checked against ground truth
scripts/demo.py         narrated walkthrough
```

## Assumptions I made

These are guesses about a real system; I'd want to check each one.

1. **The payer's decision time is the ordering key.** That works when the timestamp is reliable. Faxes often carry only a date, so two same-day faxes can't be ordered by time alone.
2. **The FHIR input is simplified.** It is shaped like a Da Vinci PAS `ClaimResponse` but maps a single overall decision. Real responses can carry item-level decisions and the guide's own review-action codes.
3. **The fax is already OCR'd.** The rule extractor is deterministic for tests; the Claude extractor uses the same Pydantic contract and falls back to review when output doesn't validate.
4. **The status model is a simplification.** Real payer semantics (partial approvals, modified quantities, expirations, peer-to-peer reviews) need input from pharmacy operations.

## What it doesn't handle yet

- **Single-node SQLite.** On Postgres the same logic runs in a transaction with `SELECT ... FOR UPDATE` on the PA row. Partitioning work by `pa_id` (e.g. queue key) would keep per-PA ordering while scaling out.
- **No review workflow.** The queue is written but there's no endpoint to resolve items and re-apply them.
- **No auth, PHI handling or encryption at rest.** Required before anything real.
- **No retention policy** for the events table, which grows with every message.

## Questions I'd ask

- When a payer API and a fax disagree, which source does a pharmacist trust today?
- How often do payers revise a decision without a new version or identifier?
- Should a stale-but-important event (e.g. a late denial reason) notify someone even though it doesn't change status?
