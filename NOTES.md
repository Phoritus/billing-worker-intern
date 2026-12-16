# Notes

Work in progress: sections are filled in as each task is finished.

## Assumptions

- I ran everything through the Docker targets (`make docker-*`), because
  `make worker` sets an environment variable with Unix shell syntax and I am on
  Windows.

## Retries: before and after

Both runs use the default mock seed (42), 200 seeded jobs and
`CHAOS_KILL_RATE=0.04`.

| `billing report` | Before | After |
|------------------|-------:|------:|
| pending          | 0      | TODO  |
| processing       | 4      | TODO  |
| done             | 166    | TODO  |
| failed           | 30     | TODO  |
| Provider charges | 167    | TODO  |
| Customers charged more than once | 0 | TODO |

Why the 30 jobs failed before the change:

| Response | Jobs | Temporary? |
|----------|-----:|------------|
| 429 rate limited | 14 | yes |
| 500 / 502 / 503 | 12 | yes |
| 402 card declined | 4 | no |

So 26 of the 30 failures were temporary errors that a retry could have fixed.

## Requeue: how it decides

TODO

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
- drafted these notes
