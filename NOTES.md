# Notes

## Assumptions

- I ran everything through the Docker targets (`make docker-*`), because
  `make worker` sets an environment variable with Unix shell syntax and I am on
  Windows.
- "5 tries" means 5 requests in total: the first one and 4 retries.
- Timeouts and lost connections are not retried automatically, because the brief
  limits retries to 5xx and 429. The job is marked `failed`.
- If a 429 has no usable `Retry-After`, the worker uses the normal wait.
- A 200 response that is unreadable or has no charge in it marks the job
  `failed`. Before, it crashed the worker and left the job in `processing`.
- I added one thing the brief does not ask for: each job sends the same
  `Idempotency-Key` on every try. The provider's docs recommend it, and it stops
  a repeated request from charging the customer twice.

## Retries: before and after

Both runs use the default mock seed (42), 200 seeded jobs and
`CHAOS_KILL_RATE=0.04`.

| `billing report` | Before | After |
|------------------|-------:|------:|
| pending          | 0      | 0     |
| processing       | 4      | 4     |
| done             | 166    | 191   |
| failed           | 30     | 5     |
| Provider charges | 167    | 192   |
| Customers charged more than once | 0 | 0 |

Why the 30 jobs failed before the change:

| Response | Jobs | Temporary? |
|----------|-----:|------------|
| 429 rate limited | 14 | yes |
| 500 / 502 / 503 | 12 | yes |
| 402 card declined | 4 | no |

So 26 of the 30 failures were temporary. After the change, 25 of those jobs are
`done`. The last one, job 171, turned out to be a declined card: in the first run
a temporary error hid the decline. All 5 remaining failures are declines.

The run took about 45 seconds instead of 9, because the worker waits between
tries and handles one job at a time.

The 4 stuck jobs did not change. Retries do not help when the process dies (see
Stuck jobs).

## Requeue: how it decides

**Spotting a decline.** When a job fails, the worker saves `declined` on it: true
for an HTTP 402, false for any other error. The provider's docs say a declined
charge returns 402. I did not match the error message, because the wording can
change.

**Unknown reasons are skipped.** Jobs that failed before this column existed have
an empty `declined`. They might be declines, so `billing requeue` leaves them
alone and reports how many it skipped. `--job-id` refuses them too. The cost is
that after a manual check, someone must set `declined = 0` in the database before
such a job can be requeued.

**Upgrading.** Stop old workers before starting the new version. The new version
adds the column, and the old code cannot read a job that has it.

**`attempts` and `last_error`.** Requeuing keeps both, so support can still see
the history. `attempts` counts how many times a worker picked up the job, not how
many requests it sent. A requeued job gets up to 5 new tries. `last_error` is cleared
when the job is done.

**A failed job may already have been charged.** This can happen after a timeout, a
lost connection, or a 200 response without a readable charge. Requeuing sends the
same idempotency key, so it is safe while Kestrel keeps the key, which is at
least 24 hours. After that, first check `GET /v1/charges?customer=<id>` for a
charge whose `metadata.job_id` matches the job. The command does not do this
check itself.

**Other 4xx errors.** These can be requeued, because only declines are excluded.
Kestrel stores 4xx results, so the same key may return the same error for at
least 24 hours, even after the cause is fixed.

**Checked by hand.** With 45 jobs, I made the provider fail for the first 6, then
brought it back. `billing requeue` requeued those 6 and skipped 1 declined card.
After the next worker run, 44 jobs were done, the declined one was still `failed`,
and no customer was charged twice.

## Stuck jobs

I did not implement a fix, as the brief asks.

### Why it happens

`claim_next()` saves the job as `processing` before the worker calls the provider.
If the process dies after that, nothing changes the status again. The restarted
worker only looks for `pending` jobs, so it never sees this one.

In the demo the worker was killed 4 times and left 4 jobs stuck. They show two
different cases:

| Jobs | When the worker died | Was the customer charged? |
|------|----------------------|---------------------------|
| 15, 18, 86 | before the request | no |
| 6 | after the charge, before saving `done` | yes |

The database looks the same in both cases. Moving every stuck job back to
`pending` without protection could charge customer 6 twice.

### How I would fix it

1. **Give each claim a time limit (a lease).** `claim_next()` would also save a
   `lease_expires_at` time. The worker would extend it before each try and each
   wait, so a job that is slow because of retries does not look dead.
2. **Pick up expired jobs.** `claim_next()` would also take `processing` jobs whose
   lease has expired.
3. **Send the same idempotency key.** The worker already does this. For job 6, the
   provider would return the first charge and not create a new one. The worker
   would then save its ID and mark the job `done`.
4. **Check old jobs first.** Kestrel keeps keys for at least 24 hours. For a job
   older than that, look for a charge with the same `metadata.job_id` before
   charging.
5. **Limit the number of claims.** `attempts` already counts them. A job that kills
   the worker every time should end as `failed`, not loop forever.

A worker that was only slow could wake up after its lease expired. Its update
should only apply if it still holds the lease, so it cannot overwrite the result
of the new worker.

I would not simply reset every `processing` job when a worker starts. With more
than one worker, that would take jobs that another worker is still handling.

## How I used AI tools

I used Claude Code for most of the work. I set the rules, reviewed the plan and
changed it before any code was written.

- **Claude did:** read the brief and code, ran the demos, wrote the code, tests and
  pull requests, and drafted these notes.
- **I changed the plan:** skip old failed jobs when we cannot tell if they were
  declines, check that timeouts cannot crash the worker, handle a 429 without
  `Retry-After`, and warn that an unreadable 200 may already be a charge.
- **Review:** separate Claude agents reviewed each code change against the brief.
  They found two more responses that could crash the worker, and two tests that
  still passed when the behaviour was broken. All were fixed.

## What I'd do next

- Implement the stuck jobs fix above.
- Make `billing requeue` check Kestrel for an existing charge when a job is older
  than 24 hours.
- Stop retries from blocking the queue. The worker sleeps while it waits, so one
  rate-limited customer delays everyone. I would save a `next_try_at` time and let
  the worker continue with other jobs.
- Set a maximum for `Retry-After`, because a very long value would stop the worker
  for that long.
- Add a small random amount to each wait, as Kestrel recommends, once there is more
  than one worker.
