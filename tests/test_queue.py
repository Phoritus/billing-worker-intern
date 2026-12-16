import sqlite3

from worker.queue import DONE, FAILED, PENDING, PROCESSING, JobQueue


def test_enqueue_creates_pending_job(queue):
    job_id = queue.enqueue("cus_1", 900, "usd", "Starter plan")
    job = queue.get(job_id)
    assert job.status == PENDING
    assert job.attempts == 0
    assert job.amount == 900


def test_claim_next_returns_oldest_pending_and_marks_processing(queue):
    first = queue.enqueue("cus_1", 900)
    queue.enqueue("cus_2", 900)

    job = queue.claim_next()

    assert job.id == first
    assert job.status == PROCESSING
    assert job.attempts == 1
    assert queue.get(first).status == PROCESSING


def test_claim_next_skips_non_pending(queue):
    a = queue.enqueue("cus_1", 900)
    b = queue.enqueue("cus_2", 900)
    queue.claim_next()

    assert queue.claim_next().id == b
    assert queue.claim_next() is None
    assert queue.get(a).status == PROCESSING


def test_claim_next_on_empty_queue(queue):
    assert queue.claim_next() is None


def test_mark_done_and_failed(queue):
    a = queue.enqueue("cus_1", 900)
    b = queue.enqueue("cus_2", 900)
    queue.claim_next()
    queue.claim_next()

    queue.mark_done(a, "ch_123")
    queue.mark_failed(b, "boom")

    assert queue.get(a).status == DONE
    assert queue.get(a).charge_id == "ch_123"
    assert queue.get(b).status == FAILED
    assert queue.get(b).last_error == "boom"


def test_count_by_status(queue):
    for i in range(3):
        queue.enqueue(f"cus_{i}", 900)
    queue.claim_next()

    assert queue.count_by_status() == {PENDING: 2, PROCESSING: 1, DONE: 0, FAILED: 0}


def test_opening_an_older_database_keeps_its_jobs(tmp_path):
    path = str(tmp_path / "old.db")
    old = JobQueue(path)
    job_id = old.enqueue("cus_1", 900)
    old.mark_failed(job_id, "boom")
    old.close()
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE jobs DROP COLUMN declined")
    conn.close()

    queue = JobQueue(path)

    job = queue.get(job_id)
    assert job.status == FAILED
    assert job.declined is None
    queue.close()
