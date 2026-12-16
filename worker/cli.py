"""`billing` command line: run the worker, seed jobs, and report on results."""
import logging
import os
import random
import subprocess
import sys
import time
from collections import defaultdict
from typing import Optional

import typer

from .config import Settings
from .provider_client import ProviderClient
from .queue import FAILED, JobQueue
from .worker import Worker

app = typer.Typer(help=__doc__, no_args_is_help=True, add_completion=False)

PLANS = [
    ("Starter plan - monthly", 900),
    ("Team plan - monthly", 2900),
    ("Business plan - monthly", 9900),
    ("Team plan - monthly (5 seats)", 14500),
]
MAX_RESTARTS = 100


def _setup_logging() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)-7s %(name)s %(message)s",
    )


@app.command()
def work(
    drain: bool = typer.Option(False, help="Exit when there are no pending jobs."),
    max_jobs: Optional[int] = typer.Option(None, help="Stop after this many jobs."),
) -> None:
    """Run a single worker process."""
    _setup_logging()
    worker = Worker.from_settings(Settings())
    n = worker.run(drain=drain, max_jobs=max_jobs)
    logging.getLogger("worker").info("processed %d jobs", n)


@app.command()
def run(drain: bool = typer.Option(False, help="Exit when there are no pending jobs.")) -> None:
    """Run the worker the way production does: restart it whenever the process dies.

    Mirrors `restartPolicy: Always` in the k8s deployment.
    """
    cmd = [sys.executable, "-m", "worker", "work"] + (["--drain"] if drain else [])
    restarts = 0
    while True:
        code = subprocess.call(cmd)
        if code == 0:
            return
        restarts += 1
        if restarts > MAX_RESTARTS:
            typer.echo(f"[run] giving up after {MAX_RESTARTS} restarts", err=True)
            raise typer.Exit(code)
        typer.echo(f"[run] worker exited with code {code}, restarting ({restarts})", err=True)
        time.sleep(0.5)


@app.command()
def seed(
    count: int = typer.Option(200, help="Number of jobs to create."),
    reset: bool = typer.Option(False, help="Delete all existing jobs first."),
    rng_seed: int = typer.Option(7, "--seed", help="Seed for plan selection."),
) -> None:
    """Create a batch of charge jobs (monthly subscription renewals)."""
    settings = Settings()
    queue = JobQueue(settings.queue_db_path)
    if reset:
        queue.clear()
    rng = random.Random(rng_seed)
    for i in range(1, count + 1):
        description, amount = rng.choice(PLANS)
        queue.enqueue(customer_id=f"cus_{i:05d}", amount=amount, currency="usd", description=description)
    typer.echo(f"seeded {count} jobs into {settings.queue_db_path}")
    typer.echo(queue.count_by_status())


@app.command()
def requeue(
    job_id: Optional[int] = typer.Option(None, help="Requeue only this job."),
) -> None:
    """Put failed jobs back on the queue, except declined cards and unknown failures."""
    queue = JobQueue(Settings().queue_db_path)
    requeued = queue.requeue_failed(job_id)

    if job_id is not None and requeued == 0:
        job = queue.get(job_id)
        if job is None:
            reason = "does not exist"
        elif job.status != FAILED:
            reason = f"is {job.status}, not failed"
        elif job.declined:
            reason = "was not requeued: the card was declined"
        else:
            reason = "was not requeued: the failure reason is unknown, so it may be a decline"
        typer.echo(f"job {job_id} {reason}", err=True)
        raise typer.Exit(1)

    typer.echo(f"requeued {requeued} job(s)")
    if job_id is None:
        declined, unknown = queue.count_skipped()
        typer.echo(f"skipped {declined} declined, {unknown} unknown reason")


@app.command()
def report() -> None:
    """Print job status counts and any customers the provider charged more than once."""
    settings = Settings()
    queue = JobQueue(settings.queue_db_path)
    client = ProviderClient(settings.provider_url, settings.provider_api_key, timeout=10)

    counts = queue.count_by_status()
    typer.echo("Jobs")
    for status, n in counts.items():
        typer.echo(f"  {status:<11} {n:>5}")
    typer.echo(f"  {'total':<11} {sum(counts.values()):>5}")

    charges, cursor = [], None
    while True:
        page = client.list_charges(limit=100, starting_after=cursor)
        charges.extend(page["data"])
        if not page["has_more"]:
            break
        cursor = page["data"][-1]["id"]

    by_customer = defaultdict(list)
    for c in charges:
        by_customer[c["customer"]].append(c)

    typer.echo(f"\nProvider: {len(charges)} charges for {len(by_customer)} customers")
    dupes = {cus: cs for cus, cs in by_customer.items() if len(cs) > 1}
    if not dupes:
        typer.echo("No customers charged more than once.")
        return
    typer.echo(f"Customers charged more than once: {len(dupes)}")
    for cus in sorted(dupes):
        cs = sorted(dupes[cus], key=lambda c: c["created"])
        total = sum(c["amount"] for c in cs) / 100
        ids = ", ".join(c["id"] for c in cs)
        typer.echo(f"  {cus}: {len(cs)} charges, {total:.2f} {cs[0]['currency']} ({ids})")


@app.command()
def provider(
    host: str = typer.Option("127.0.0.1", envvar="MOCK_HOST"),
    port: int = typer.Option(8099, envvar="MOCK_PORT"),
    reliable: bool = typer.Option(False, help="Disable all fault injection."),
) -> None:
    """Run the local Kestrel mock provider."""
    from mock_provider.server import serve

    serve(host=host, port=port, reliable=reliable)


if __name__ == "__main__":
    app()
