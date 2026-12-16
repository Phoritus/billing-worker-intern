import pytest
from typer.testing import CliRunner

from worker.cli import app
from worker.queue import DONE, FAILED, PENDING, PROCESSING


@pytest.fixture
def requeue(queue, monkeypatch):
    """Run `billing requeue` against the test queue."""
    monkeypatch.setenv("QUEUE_DB_PATH", queue.path)
    return lambda *args: CliRunner().invoke(app, ["requeue", *args])


def failed_job(queue, declined=False):
    job_id = queue.enqueue("cus_1", 900)
    assert queue.claim_next().id == job_id
    queue.mark_failed(job_id, "boom", declined=declined)
    return job_id


def test_requeues_all_failed_jobs(queue, requeue):
    ids = [failed_job(queue), failed_job(queue)]

    result = requeue()

    assert result.exit_code == 0
    assert "requeued 2" in result.output
    assert [queue.get(i).status for i in ids] == [PENDING, PENDING]
    assert queue.claim_next().id == ids[0]


def test_leaves_jobs_that_are_not_failed_alone(queue, requeue):
    done, processing, pending = [queue.enqueue("cus_1", 900) for _ in range(3)]
    queue.claim_next()
    queue.claim_next()
    queue.mark_done(done, "ch_1")
    before = [queue.get(i) for i in (done, processing, pending)]

    result = requeue()

    assert "requeued 0" in result.output
    assert [queue.get(i) for i in (done, processing, pending)] == before
    assert [job.status for job in before] == [DONE, PROCESSING, PENDING]


def test_leaves_a_requeued_job_alone_while_a_worker_has_it(queue, requeue):
    job_id = failed_job(queue)
    requeue()
    queue.claim_next()

    result = requeue()

    assert "requeued 0" in result.output
    assert queue.get(job_id).status == PROCESSING


def test_skips_declined_and_unknown_failures(queue, requeue):
    declined = failed_job(queue, declined=True)
    unknown = failed_job(queue, declined=None)
    retryable = failed_job(queue)

    result = requeue()

    assert "requeued 1" in result.output
    assert "1 declined" in result.output
    assert "1 unknown" in result.output
    assert queue.get(declined).status == FAILED
    assert queue.get(unknown).status == FAILED
    assert queue.get(retryable).status == PENDING


def test_job_id_requeues_only_that_job(queue, requeue):
    other, wanted = failed_job(queue), failed_job(queue)

    result = requeue("--job-id", str(wanted))

    assert result.exit_code == 0
    assert "requeued 1" in result.output
    assert queue.get(wanted).status == PENDING
    assert queue.get(other).status == FAILED


def test_job_id_that_does_not_exist(requeue):
    result = requeue("--job-id", "42")

    assert result.exit_code == 1
    assert "job 42 does not exist" in result.output


def test_job_id_that_is_not_failed(queue, requeue):
    job_id = queue.enqueue("cus_1", 900)

    result = requeue("--job-id", str(job_id))

    assert result.exit_code == 1
    assert "is pending, not failed" in result.output


@pytest.mark.parametrize("declined, message", [(True, "card was declined"), (None, "reason is unknown")])
def test_job_id_that_must_not_be_requeued(queue, requeue, declined, message):
    job_id = failed_job(queue, declined=declined)

    result = requeue("--job-id", str(job_id))

    assert result.exit_code == 1
    assert message in result.output
    assert queue.get(job_id).status == FAILED


def test_requeued_job_keeps_its_attempts_and_last_error_until_it_is_done(queue, requeue):
    job_id = failed_job(queue)

    requeue()

    job = queue.get(job_id)
    assert job.attempts == 1
    assert job.last_error == "boom"
    queue.claim_next()
    queue.mark_done(job_id, "ch_1")
    job = queue.get(job_id)
    assert job.attempts == 2
    assert job.last_error is None
    assert job.declined is None
