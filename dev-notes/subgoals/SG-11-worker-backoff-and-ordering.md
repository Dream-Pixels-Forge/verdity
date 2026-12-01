# SG-11 — Worker backoff that doesn't burn retries, and real per-repo ordering

**Severity:** High · **Size:** M · **Depends on:** SG-01 · **Branch:** `fix/sg-11-worker-backoff-ordering`

## Goal
Make the worker do what its docstring says: exponential backoff per repo, and **one message at a time per repo**.

## Evidence (`src/verdity/worker.py`, `src/verdity/event_queue.py`)
1. **Backoff kills healthy messages.** When a repo is in backoff, `_drain_one` calls `queue.nack(msg_id, error_msg="backoff")`. `nack` always does `retry_count + 1` and moves the message to `dead` at 3. So a repo in backoff sends its *next, unrelated* messages to the dead-letter state after about 3 polls, and none of them ever ran.
2. **There's no per-repo ordering.** `consume()` takes the oldest pending message from *any* repo. With `max_concurrent=4`, two `pr.synchronize` events for the same PR can run at the same time and finish out of order, so a stale review can be posted last.
3. **The first backoff is off by one step.** On the first failure, `current = backoff_initial` and `new = current * factor`, so the first wait is 2s instead of 1s. The test name says initial = 1.0.
4. **Busy loop while in backoff.** Nack, then `sleep(min(remaining, 1))`, then consume again picks the *same* message (it's still the oldest pending one), with no progress on other repos.
5. `_backoffs` / `_backoff_expiry_times` are never pruned for repos that stop failing after they expire.

## Plan (TDD)
1. **Red**
   - A repo in backoff: its pending messages keep `retry_count == 0` and are never `dead`.
   - Two messages for the same repo with `max_concurrent=4` never overlap (track entry and exit with an `asyncio.Event`).
   - A message for repo B is processed while repo A is in backoff.
   - The first failure waits `backoff_initial`.
2. **Green**
   - Add `EventQueue.release(msg_id)`: set it back to `pending` **without** touching `retry_count` (the "defer" path). Reserve `nack` for real failures.
   - Add `consume(exclude_repos: set[str])` (SQL `repo_id NOT IN (...)`). The worker passes `in_flight_repos | repos_in_backoff`. That gives per-repo serialisation and lets other repos make progress.
   - Track `self._in_flight_repos: set[str]`, added before dispatch and removed in `finally`.
   - Backoff: `next = initial * factor ** (attempts - 1)`, capped. Clear it on success and prune expired entries.
3. Have the orchestrator, or SG-14's poster, check `head_sha` before posting so a superseded run can't overwrite a newer one. Add a note here and do the work in SG-14.

## What was done
- **Exclude instead of nack.** `EventQueue.consume(exclude_repos=...)` skips the given repos. Each cycle the worker excludes the repos it has in flight and the repos still backing off. One mechanism fixes points 1, 2 and 4: a repo in backoff never has its messages pulled and put back, so their retry budget is untouched; a repo runs one message at a time; other repos keep moving.
- **Real failures still count.** A failing message is nacked (`retry_count + 1`) and dead-letters at `max_retries`, tested with a message that always fails. The abandoned branch `fix/sg-11-worker-backoff` deferred real failures too, so such a message was retried forever (29 attempts in 3 s, never dead).
- **Backoff curve.** `_next_backoff()` waits `backoff_initial × factor^(n-1)`, capped, where n is the repo's consecutive failures. The first wait is `backoff_initial` (it used to be `initial × factor`). Success clears the repo's state, and expired entries are pruned each cycle.
- **Concurrency.** The worker waits for a free slot *before* consuming, so no message sits claimed while it waits.
- **Ordering.** `ORDER BY created_at, id`: messages published in the same second come back in publish order.
- A separate `release()` method turned out to be unnecessary: excluded repos are never consumed, so there is nothing to put back.

## Tests
`tests/test_worker_ordering.py` (10 tests, real `EventQueue`): retry budget untouched during backoff, no same-repo overlap with publish order kept, parallel processing across repos, progress on other repos, backoff curve, first wait, reset and prune, poison message dead-letters after 3 attempts, `exclude_repos`, same-second ordering. Of the old mock tests in `tests/test_worker.py`, 4 were adapted; 6 were replaced by 2 tests of what the worker asks the queue, because they asserted dicts they had filled themselves or the removed nack-during-backoff path.

## Definition of done
- [x] All four Red tests pass, and the existing worker tests still pass (adapted where they tested removed internals).
- [x] The `Worker` docstring matches the behaviour.

## Commit
`fix(worker): defer without burning retries; serialize per repo; correct backoff curve`
