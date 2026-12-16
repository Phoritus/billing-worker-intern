# billing-worker

This worker charges customers via our payment provider, Kestrel. It's been
unreliable in production.

Jobs live in a SQLite-backed queue (`worker/queue.py`). The worker
(`worker/worker.py`) picks the oldest pending job, marks it `processing`, asks
the provider to charge the customer, and marks the job `done` (or `failed`).
For local development, `mock_provider/` runs a stand-in for the Kestrel API
that behaves roughly like the real thing, including its bad days. The
provider's API reference is in [`PROVIDER_API.md`](PROVIDER_API.md).

```mermaid
flowchart LR
    seed["billing seed"] -->|enqueue jobs| db[("SQLite job queue<br/>data/jobs.db")]
    db -->|claim next pending job| worker["Worker<br/>billing work / run"]
    worker -->|mark done / failed| db
    worker -->|"POST /v1/charges"| provider["Kestrel API<br/>(mock_provider, :8099)"]
    report["billing report"] -->|status counts| db
    report -->|"GET /v1/charges"| provider
```

A job's life:

```mermaid
stateDiagram-v2
    direction LR
    [*] --> pending: billing seed
    pending --> processing: worker claims job
    processing --> done: charge succeeded
    processing --> failed: provider returned an error
    failed --> pending: billing requeue
    done --> [*]
    failed --> [*]
```

```
worker/
  queue.py            job queue (pending -> processing -> done | failed)
  worker.py           main loop
  provider_client.py  HTTP client for Kestrel
  config.py           settings, read from env vars
  cli.py              the `billing` command
mock_provider/
  server.py           local Kestrel mock (FastAPI)
tests/
```

Everything runs through one command:

| Command | |
|---------|---|
| `billing provider` | Start the mock provider on :8099. API docs at http://127.0.0.1:8099/docs |
| `billing seed --reset` | Reset the queue and create 200 charge jobs |
| `billing work [--drain]` | Run one worker process |
| `billing run [--drain]` | Run the worker and restart it whenever the process dies, like prod |
| `billing requeue [--job-id N]` | Put failed jobs back on the queue, except declined cards and unknown failures |
| `billing report` | Job status counts, and customers the provider charged more than once |

## Setup

You can run everything locally with Python 3.10+ or with Docker. Pick one.

### Local

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

Then, in one terminal:

```bash
make provider        # billing provider
```

And in another:

```bash
make seed            # billing seed --reset
make worker          # CHAOS_KILL_RATE=0.04 billing run --drain
make report          # billing report
make test            # pytest -q
```

No `make`? Run the commands in the comments directly.

### Docker

```bash
make docker-provider   # docker compose up -d --wait provider
make docker-seed       # docker compose run --rm worker billing seed --reset
make docker-worker     # docker compose run --rm worker
make docker-report     # docker compose run --rm --no-deps worker billing report
make docker-test       # docker compose run --rm --no-deps worker pytest -q
make docker-down       # stop everything and delete the job database
```

The repo is mounted into the containers, so code changes apply without a
rebuild (run `make docker-build` if you change dependencies).

### What you'll see

On a fresh run, expect some jobs to end up `failed` and a few to stay in
`processing`. That's the current state of the system, not a broken setup.
`billing report` summarises where things ended up.

### Running the demo again

The mock provider keeps its ledger in memory and is seeded, so a run is
reproducible. Before re-running, reset it by restarting it (or
`curl -X POST localhost:8099/_mock/reset`), then `make seed` again.
`GET /_mock/stats` shows what the mock has done so far.

### Configuration

| Variable | Default | |
|----------|---------|---|
| `QUEUE_DB_PATH` | `data/jobs.db` | SQLite file for the job queue |
| `PROVIDER_URL` | `http://127.0.0.1:8099` | |
| `PROVIDER_API_KEY` | `sk_test_…` | Any `sk_test_` key works against the mock |
| `PROVIDER_TIMEOUT` | `2.0` | Seconds |
| `CHAOS_KILL_RATE` | `0` (`0.04` in `make worker`) | Probability the worker process is killed while handling a job, simulating OOM kills and deploys |
| `MOCK_SEED`, `MOCK_RATE_*`, `MOCK_HANG_SECONDS` | see `MockSettings` in `mock_provider/server.py` | Mock provider behaviour |

Worker settings are defined in `worker/config.py`; each field maps to the env
var of the same name in upper case.

## Your tasks

Two coding tasks and one written answer, all on this repo.

Suggested time: **about 2 hours**. If you run out of time, write down what
you would have done next.

### Where to look

| File | What's in it |
|------|--------------|
| `worker/worker.py` | `Worker.process()` sends one charge and marks the job `done` or `failed`. Most of task 1 happens here. |
| `worker/provider_client.py` | Calls the provider and turns HTTP errors into a `ProviderError`. |
| `worker/queue.py` | The job table and every status change. Task 2 adds to this. |
| `worker/cli.py` | The `billing` commands. Task 2 adds one here. |
| `PROVIDER_API.md` | The provider's API reference. |

## Part 1: billing worker

### 1. Retries (code + tests)

Right now any provider error fails the job straight away, even when the
provider is only having a bad moment. Change the worker so that:

- `5xx` responses and `429 Too Many Requests` are retried, waiting a bit
  longer before each try (for example 0.5s, then 1s, then 2s).
- For a `429`, wait the number of seconds in the `Retry-After` header
  instead. Hint: `ProviderError` doesn't keep the response headers yet.
- Other errors, like a `402` card decline, are **not** retried.
- After 5 tries, give up and mark the job `failed`.

Run `make seed`, `make worker` and `make report` before and after your change,
and write down the difference in `NOTES.md`.

Add tests for at least these cases: a job that fails once then succeeds ends up
`done`; a declined card is not retried; a job that keeps failing ends up
`failed` after the last try.

Hint: in a test you can replace `worker.client` with a small fake client that
raises the errors you choose, so your tests don't depend on the mock's random
failures. Keep tests fast: don't let them really sleep for seconds.

### 2. Requeue failed jobs (code + tests)

After a provider incident, support wants to put failed jobs back on the queue
so customers get charged. Add a `billing requeue` command:

- `billing requeue` requeues all failed jobs. `billing requeue --job-id 42`
  requeues just that one.
- Only jobs in `failed` change. Leave `pending`, `processing` and `done` jobs
  alone.
- Don't requeue card declines: charging the same card again won't work. Today
  a job only stores the error message, so decide how to tell a decline apart
  reliably.
- A requeued job goes back to `pending`, so the worker picks it up again.
- Print how many jobs were requeued, and a clear message if the `--job-id`
  doesn't exist or isn't a failed job.

Add tests for the rules above. In `NOTES.md`, explain how you spot a decline
and what you do with `attempts` and `last_error` when a job is requeued.

### 3. Stuck jobs (written only)

Some jobs stay in `processing` forever. Do **not** implement a fix. In
`NOTES.md`, explain why it happens and how you would fix it.

To get started: what happens to a job if the worker process dies right after
claiming it?

Keep the existing tests passing.

## What to submit

- Your code changes with tests, and a `NOTES.md` (see below).
- A git history of small commits as you go, not one big commit at the end.

## NOTES.md

Add a `NOTES.md` at the repo root with these sections:

- **Assumptions**: anything that was unclear, and the call you made
- **Retries: before and after**: what `billing report` showed each time
- **Requeue: how it decides**
- **Stuck jobs**
- **How I used AI tools**

If you run out of time, add a short **What I'd do next** section.

## Ground rules

- AI tools (Copilot, ChatGPT, Claude, etc.) are allowed. Tell us how you used
  them in `NOTES.md`; we're interested, not judging. Make sure you understand
  every change you send: we'll ask about it in the interview.
- About 2 hours in total. We'd rather see clear notes than polished code.
- Initialise a git repo before you start and **commit as you go**. We read the
  history:
  ```bash
  git init && git add -A && git commit -m "Initial import"
  ```
- When you're done, send us **one** of these, so we can see your commits:
  - **The whole repo as a zip, including the hidden `.git` folder.** Some zip
    tools skip hidden folders, so check that `.git` is in the zip before you
    send it.
  - **A patch file of your commits**, made from the repo root:
    ```bash
    git format-patch $(git rev-list --max-parents=0 HEAD)..HEAD --stdout > submission.patch
    ```
    This contains every commit after your "Initial import" commit. Make sure
    `NOTES.md` is committed before you create it.

We'll talk your work through with you in the interview.
