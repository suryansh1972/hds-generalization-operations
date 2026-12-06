"""Job store: construct job JSON, error types, bounded retention and the atomic in-flight cap."""
from __future__ import annotations

import threading

import pytest

from semgen.api.jobs import ConstructResult, Job, JobStore
from semgen.construction import ConstructionError
from semgen.fhir import FhirError
from semgen.pipeline import ConstructRunError


def _construct_params() -> dict:
    return {"patients": 2, "retention_reviews": None}


@pytest.fixture
def store():
    s = JobStore(workers=1, max_construct_results=2)
    yield s
    s.shutdown()


def _finish(job: Job) -> Job:
    assert job.future is not None
    job.future.result(timeout=5)
    return job


def test_construct_job_json():
    params = {"patients": 2, "retention_reviews": "abc"}
    res = ConstructResult(b'{"a": 1}', {"patients": 2})
    job = Job("c1", "construct", params, status="succeeded", submitted=10.0, finished=12.0, result=res)
    out = job.to_json()
    assert list(out) == ["job_id", "kind", "status", "patients", "retention_reviews", "error", "elapsed_seconds",
                         "summary"]
    assert out["kind"] == "construct" and out["summary"] == {"patients": 2} and out["elapsed_seconds"] == 2.0
    queued = Job("c2", "construct", _construct_params())
    assert list(queued.to_json()) == ["job_id", "kind", "status", "patients", "retention_reviews", "error"]


def test_construct_input_error_type(store):
    def boom():
        raise FhirError("no bundle")
    job = _finish(store.submit("construct", _construct_params(), boom))
    assert job.error == {"type": "invalid_input", "message": "no bundle"}


@pytest.mark.parametrize("exc", [ConstructionError, ConstructRunError])
def test_construct_invariant_error_type(store, exc):
    def boom():
        raise exc("bad")
    job = _finish(store.submit("construct", _construct_params(), boom))
    assert job.status == "failed"
    assert job.error == {"type": "invariant_violated", "message": "bad"}


def _ok(kind="construct"):
    return lambda: ConstructResult(b"{}", {})


def test_construct_retention_bounded(store):
    cons = [_finish(store.submit("construct", _construct_params(), _ok())) for _ in range(3)]
    assert [j.id for j in store.list("construct")] == [cons[1].id, cons[2].id]   # oldest evicted first, cap 2


def test_in_flight_counts_queued_and_running(store):
    gate, started = threading.Event(), threading.Event()

    def held():
        started.set()
        gate.wait(5)
        return ConstructResult(b"{}", {})

    running = store.submit("construct", _construct_params(), held)
    assert started.wait(5)
    queued = store.submit("construct", _construct_params(), _ok("construct"))   # one worker: stays queued
    assert running.status == "running" and queued.status == "queued"
    assert store.in_flight("construct") == 2
    gate.set()
    _finish(running), _finish(queued)
    assert store.in_flight("construct") == 0


def test_submit_cap_is_atomic(store):
    from semgen.api.jobs import JobLimitExceeded
    gate, started = threading.Event(), threading.Event()

    def held():
        started.set()
        gate.wait(5)
        return ConstructResult(b"{}", {})

    store.submit("construct", _construct_params(), held)
    assert started.wait(5)
    outcomes: list[object] = []
    barrier = threading.Barrier(10)

    def go():
        barrier.wait()
        try:
            outcomes.append(store.submit("construct", _construct_params(), held, max_in_flight=2))
        except JobLimitExceeded as e:
            outcomes.append(e)

    threads = [threading.Thread(target=go) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    try:
        assert sum(isinstance(o, Job) for o in outcomes) == 1
        assert sum(isinstance(o, JobLimitExceeded) for o in outcomes) == 9
        assert store.in_flight("construct") == 2
        assert len(store.list("construct")) == 2
    finally:
        gate.set()


def test_inflight_construct_jobs_never_evicted(store):
    gate, started = threading.Event(), threading.Event()

    def held():
        started.set()
        gate.wait(5)
        return ConstructResult(b"{}", {})

    h = store.submit("construct", _construct_params(), held)
    assert started.wait(5)
    try:
        # the single worker is busy, so these would queue; release is needed for them to finish
        gate.set()
        _finish(h)
        gate.clear()
        started.clear()
        h2 = store.submit("construct", _construct_params(), held)
        assert started.wait(5)
        assert h2.status == "running"
        # a second worker is not available; evictions are exercised via direct finished jobs
        for _ in range(3):
            j = Job("x" + str(_), "construct", _construct_params(), status="succeeded")
            with store._lock:
                store._jobs[j.id] = j
                store._evict()
        assert h2.id in [j.id for j in store.list("construct")]
    finally:
        gate.set()
