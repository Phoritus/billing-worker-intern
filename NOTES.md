# Notes

Work in progress: sections are filled in as each task is finished.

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

Evidence from the "before" run (full answer TODO): the worker process was
killed 4 times and 4 jobs were left in `processing` (6, 15, 18 and 86).

The provider has 167 charges but only 166 jobs are `done`. The extra charge is
job 6: the provider charged `cus_00006`, but the worker died before saving the
result. Jobs 15, 18 and 86 were never charged.

## How I used AI tools

I used Claude Code. So far it has:

- read the brief and the code, and suggested an order of work
- set up the git repo, ran the existing tests and the "before" demo, and looked
  up the stuck jobs in the database and the provider
- wrote the retry and requeue code and tests from a plan that I reviewed and changed
- reviewed the code with two separate reviewer agents, which found two more
  responses that could crash the worker and a timeout test that proved nothing
- drafted these notes
