import logging
import os
import random
import time
from typing import Callable, Optional

from .config import Settings
from .provider_client import ProviderClient, ProviderError
from .queue import Job, JobQueue

log = logging.getLogger("worker")

MAX_TRIES = 5
FIRST_RETRY_WAIT = 0.5  # seconds, doubled after each failed try


class Worker:
    def __init__(self, queue: JobQueue, client: ProviderClient, settings: Settings,
                 sleep: Callable[[float], None] = time.sleep):
        self.queue = queue
        self.client = client
        self.settings = settings
        self.sleep = sleep

    @classmethod
    def from_settings(cls, settings: Settings) -> "Worker":
        queue = JobQueue(settings.queue_db_path)
        client = ProviderClient(settings.provider_url, settings.provider_api_key,
                                timeout=settings.provider_timeout)
        return cls(queue, client, settings)

    def run(self, drain: bool = False, max_jobs: Optional[int] = None) -> int:
        """Process jobs until stopped. With drain=True, exit once there are no pending jobs."""
        processed = 0
        while max_jobs is None or processed < max_jobs:
            job = self.queue.claim_next()
            if job is None:
                if drain:
                    break
                time.sleep(self.settings.worker_poll_interval)
                continue
            self.process(job)
            processed += 1
        return processed

    def process(self, job: Job) -> None:
        log.info("job %s: charging %s %d %s", job.id, job.customer_id, job.amount, job.currency)
        self._chaos(job, "pre")
        try:
            charge = self._charge_with_retries(job)
        except ProviderError as e:
            log.warning("job %s: failed: %s (status=%s)", job.id, e, e.status_code)
            self.queue.mark_failed(job.id, str(e), declined=e.is_decline)
            return
        self._chaos(job, "post")
        self.queue.mark_done(job.id, charge["id"])
        log.info("job %s: done, charge %s", job.id, charge["id"])

    def _charge_with_retries(self, job: Job) -> dict:
        backoff = FIRST_RETRY_WAIT
        for try_number in range(1, MAX_TRIES + 1):
            try:
                return self.client.create_charge(
                    customer_id=job.customer_id,
                    amount=job.amount,
                    currency=job.currency,
                    description=job.description,
                    metadata={"job_id": str(job.id)},
                    # created_at keeps keys unique when a queue reset reuses job ids.
                    idempotency_key=f"job-{job.id}-{job.created_at}",
                )
            except ProviderError as e:
                if not e.is_temporary or try_number == MAX_TRIES:
                    raise
                wait = backoff
                if e.status_code == 429 and e.retry_after is not None:
                    wait = e.retry_after
                log.warning("job %s: try %d failed: %s (status=%s), retrying in %ss",
                            job.id, try_number, e, e.status_code, wait)
            self.sleep(wait)
            backoff *= 2

    def _chaos(self, job: Job, stage: str) -> None:
        rate = self.settings.chaos_kill_rate
        if rate <= 0:
            return
        roll = random.Random(f"{self.settings.chaos_seed}:{job.id}:{job.attempts}:{stage}").random()
        if roll < rate / 2:
            log.error("chaos: killing worker process (pid %s)", os.getpid())
            logging.shutdown()
            os._exit(137)
