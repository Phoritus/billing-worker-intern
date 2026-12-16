import io

import pytest
import requests

from worker.config import Settings
from worker.provider_client import ProviderClient, ProviderError
from worker.queue import DONE, FAILED
from worker.worker import Worker


class FakeClient:
    """Raises the given errors in order, then succeeds."""

    def __init__(self, *errors):
        self.errors = list(errors)
        self.calls = []

    def create_charge(self, **kwargs):
        self.calls.append(kwargs)
        if self.errors:
            raise self.errors.pop(0)
        return {"id": "ch_fake"}


def http_response(status, body=b"", headers=None):
    response = requests.Response()
    response.status_code = status
    response.raw = io.BytesIO(body)
    response.headers.update(headers or {})
    return response


def real_client(monkeypatch, *replies):
    """A real ProviderClient whose HTTP calls return (or raise) the given replies."""
    client = ProviderClient("http://kestrel.test", "sk_test_unit")
    replies = list(replies)

    def fake_request(*args, **kwargs):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(client.session, "request", fake_request)
    return client


CHARGED = b'{"id": "ch_1"}'


def run_one_job(queue, client):
    """Process one job without really sleeping. Returns the job and the waits."""
    waits = []
    worker = Worker(queue, client, Settings(chaos_kill_rate=0), sleep=waits.append)
    job_id = queue.enqueue("cus_1", 900)
    worker.run(drain=True)
    return queue.get(job_id), waits



def test_happy_path_charges_every_job_once(settings, provider):
    _, state = provider
    worker = Worker.from_settings(settings)
    for i in range(10):
        worker.queue.enqueue(f"cus_{i:05d}", 2900, "usd", "Team plan - monthly")

    processed = worker.run(drain=True)

    assert processed == 10
    assert worker.queue.count_by_status()[DONE] == 10
    assert len(state.charges) == 10
    assert len({c.customer for c in state.charges}) == 10


def test_done_job_records_charge_id(settings, provider):
    _, state = provider
    worker = Worker.from_settings(settings)
    job_id = worker.queue.enqueue("cus_00001", 900, "usd")

    worker.run(drain=True)

    job = worker.queue.get(job_id)
    assert job.status == DONE
    assert job.charge_id == state.charges[0].id
    assert state.charges[0].amount == 900
    assert state.charges[0].metadata == {"job_id": str(job_id)}


def test_client_lists_charges(settings, provider):
    worker = Worker.from_settings(settings)
    for i in range(3):
        worker.queue.enqueue(f"cus_{i:05d}", 900, "usd")
    worker.run(drain=True)

    page = worker.client.list_charges(limit=2)
    assert len(page["data"]) == 2
    assert page["has_more"] is True


def test_job_that_fails_once_then_succeeds_is_done(queue):
    client = FakeClient(ProviderError("down", status_code=503))

    job, waits = run_one_job(queue, client)

    assert job.status == DONE
    assert job.charge_id == "ch_fake"
    assert len(client.calls) == 2
    assert waits == [0.5]


def test_declined_card_is_not_retried(queue):
    client = FakeClient(ProviderError("Your card was declined.", status_code=402))

    job, waits = run_one_job(queue, client)

    assert job.status == FAILED
    assert job.last_error == "Your card was declined."
    assert len(client.calls) == 1
    assert waits == []


def test_job_that_keeps_failing_is_failed_after_five_tries(queue):
    client = FakeClient(*[ProviderError("down", status_code=500)] * 10)

    job, waits = run_one_job(queue, client)

    assert job.status == FAILED
    assert job.last_error == "down"
    assert len(client.calls) == 5
    assert waits == [0.5, 1, 2, 4]


@pytest.mark.parametrize("status, expected_wait", [(429, 7), (503, 0.5)])
def test_only_429_waits_for_the_retry_after_header(queue, monkeypatch, status, expected_wait):
    client = real_client(
        monkeypatch,
        http_response(status, headers={"Retry-After": "7"}),
        http_response(200, CHARGED),
    )

    job, waits = run_one_job(queue, client)

    assert job.status == DONE
    assert waits == [expected_wait]


@pytest.mark.parametrize("header", [None, "", "soon", "-1"])
def test_429_without_a_usable_retry_after_uses_the_normal_wait(queue, header):
    client = FakeClient(ProviderError("slow down", status_code=429, retry_after=header))

    job, waits = run_one_job(queue, client)

    assert job.status == DONE
    assert waits == [0.5]


def test_timeout_fails_the_job_without_a_retry(queue, monkeypatch):
    client = real_client(monkeypatch, requests.Timeout("timed out"))

    job, waits = run_one_job(queue, client)

    assert job.status == FAILED
    assert waits == []


@pytest.mark.parametrize("body", [b"oops", b"null", b"{}"])
def test_success_without_a_charge_fails_the_job(queue, monkeypatch, body):
    client = real_client(monkeypatch, http_response(200, body))

    job, waits = run_one_job(queue, client)

    assert job.status == FAILED
    assert waits == []


@pytest.mark.parametrize("body", [b"<html>", b"[]", b"null", b'{"error": "boom"}'])
def test_server_error_with_an_unexpected_body_is_retried(queue, monkeypatch, body):
    client = real_client(monkeypatch, http_response(502, body), http_response(200, CHARGED))

    job, _ = run_one_job(queue, client)

    assert job.status == DONE


def test_every_try_of_a_job_sends_the_same_idempotency_key(queue):
    client = FakeClient(*[ProviderError("down", status_code=500)] * 2)

    run_one_job(queue, client)

    keys = [call["idempotency_key"] for call in client.calls]
    assert len(keys) == 3
    assert len(set(keys)) == 1


def test_processing_a_job_again_does_not_charge_twice(settings, provider):
    _, state = provider
    worker = Worker.from_settings(settings)
    worker.queue.enqueue("cus_1", 900)
    job = worker.queue.claim_next()

    worker.process(job)
    worker.process(job)

    assert len(state.charges) == 1


@pytest.mark.parametrize("status, declined", [(402, True), (400, False), (500, False), (None, False)])
def test_failed_job_records_whether_the_card_was_declined(queue, status, declined):
    client = FakeClient(*[ProviderError("no", status_code=status)] * 5)

    job, _ = run_one_job(queue, client)

    assert job.status == FAILED
    assert job.declined is declined
