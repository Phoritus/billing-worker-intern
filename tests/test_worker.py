from worker.queue import DONE
from worker.worker import Worker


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
