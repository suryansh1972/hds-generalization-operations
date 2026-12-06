"""In-process job runner for pipeline runs: a bounded thread pool and a bounded in-memory result store.

A run is CPU-bound pure Python, so it never runs on the event loop: each job runs in a worker thread
(``ApiLimits.workers``, default 1) and the handler only awaits its future. A process pool is not used because every
worker would have to load its own copy of the knowledge resources (several GB). Results live in memory for the
lifetime of the process (oldest finished jobs are evicted beyond ``max_construct_results``); they are not persisted.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from semgen.construction import ConstructionError
from semgen.fhir import FhirError
from semgen.pipeline import ConstructRunError

_DONE = {"succeeded", "failed"}


class JobLimitExceeded(Exception):
    """``submit(max_in_flight=...)`` found the kind already at its in-flight cap; nothing was registered."""


@dataclass(frozen=True)
class ConstructResult:
    """A finished construct job: the serialized result body and its summary. Holds no ``ConstructRun``."""

    body: bytes
    summary_: dict

    def summary(self) -> dict:
        return self.summary_

    def to_json(self) -> Any:
        return json.loads(self.body)


@dataclass
class Job:
    id: str
    kind: str                         # construct
    params: dict
    status: str = "queued"            # queued | running | succeeded | failed
    submitted: float = field(default_factory=time.time)
    finished: float | None = None
    result: Any = None               # ConstructResult
    error: dict | None = None
    future: Future | None = field(default=None, repr=False)

    def to_json(self) -> dict:
        out: dict[str, Any] = {"job_id": self.id, "kind": self.kind, "status": self.status,
                               "patients": self.params["patients"],
                               "retention_reviews": self.params["retention_reviews"], "error": self.error}
        if self.finished is not None:
            out["elapsed_seconds"] = round(self.finished - self.submitted, 3)
        if self.result is not None:
            out["summary"] = self.result.summary()
        return out


class JobStore:
    def __init__(self, workers: int, max_construct_results: int = 4) -> None:
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="semgen-construct")
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._lock = threading.Lock()
        self._max = {"construct": max_construct_results}

    def submit(self, kind: str, params: dict, fn: Callable[[], Any], max_in_flight: int | None = None) -> Job:
        job = Job(uuid.uuid4().hex, kind, params)

        def run() -> None:
            job.status = "running"
            try:
                job.result = fn()
                job.status = "succeeded"
            except (ConstructionError, ConstructRunError) as e:
                job.status, job.error = "failed", {"type": "invariant_violated", "message": str(e)}
            except FhirError as e:
                job.status, job.error = "failed", {"type": "invalid_input", "message": str(e)}
            except Exception as e:   # noqa: BLE001 - reported to the client, never swallowed silently
                job.status, job.error = "failed", {"type": type(e).__name__, "message": str(e)}
            finally:
                job.finished = time.time()

        with self._lock:
            if max_in_flight is not None and self._in_flight(kind) >= max_in_flight:
                raise JobLimitExceeded(f"{kind} jobs in flight at limit {max_in_flight}")
            self._jobs[job.id] = job
            self._evict()
        job.future = self._pool.submit(run)
        return job

    def _evict(self) -> None:
        for kind, cap in self._max.items():
            jobs = [j for j in self._jobs.values() if j.kind == kind]
            done = [j for j in jobs if j.status in _DONE]
            while len(jobs) > cap and done:
                old = done.pop(0)
                jobs.remove(old)
                self._jobs.pop(old.id, None)

    def _in_flight(self, kind: str) -> int:
        return sum(1 for j in self._jobs.values() if j.kind == kind and j.status not in _DONE)

    def in_flight(self, kind: str) -> int:
        with self._lock:
            return self._in_flight(kind)

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self, kind: str | None = None) -> list[Job]:
        with self._lock:
            return [j for j in self._jobs.values() if kind is None or j.kind == kind]

    async def wait(self, job: Job, timeout: float | None) -> None:
        if job.future is not None:
            try:
                await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(job.future)), timeout)
            except TimeoutError:
                pass

    @staticmethod
    async def run_blocking(fn: Callable[[], Any]) -> Any:
        """Run a short blocking call (listing patients, parsing a request) off the event loop, in the default thread
        executor, so it never queues behind a long run."""
        return await asyncio.to_thread(fn)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
