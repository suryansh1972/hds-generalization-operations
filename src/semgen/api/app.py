"""The Litestar application: health/readiness, the active policy and sources, and the pipeline as a job
(``POST /v1/construct``), the same ``semgen.pipeline.run_construct`` the CLI runs.

Every source is server-configured only: the raw and coded MIMIC FHIR directories (``SEMGEN_FHIR_RAW_DIR``,
``SEMGEN_FHIR_CODED_DIR``), the SNOMED CT release (``SEMGEN_RF2_DIR``), the OptimusKG release
(``SEMGEN_OPTIMUSKG_DIR``), the UMLS index (``SEMGEN_UMLS_INDEX``) and the optional Mayo source (``SEMGEN_MAYO_DB``).
The knowledge resources are opened once, in a background thread at startup; each is ``not_configured``, ``loading``,
``loaded`` or ``failed: <reason>``. ``/ready`` is 503 while a configured one is loading or failed (a configured
source is never silently dropped).

``POST /v1/construct`` body: ``{"patients": ["<patient id>", ...] | null, "retention_reviews": [...] | null}``.
``patients`` null runs every patient of the raw FHIR directory; an id without a bundle, a duplicate id or an invalid
review is 422. The result (``GET /v1/jobs/{id}/result``) has the sections ``run_header``, ``patients``,
``candidates``, ``diagnoses``, ``motifs``, ``reduced_motifs``, ``relations``, ``mappings``, ``references`` and
``report``.

Exposure. There is no authentication. The construct route is served on loopback only, and this is enforced:
``semgen serve --host`` with a non-loopback address builds the app with ``expose_construct=False`` (the route is not
registered), and the handler answers 403 to any non-loopback peer. A job id (uuid4) is a bearer capability: whoever
holds it can read the patient-derived result; jobs are never listed. A 422 detail names the field and never echoes
input values.
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import ipaddress
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from litestar import Litestar, Request, Response, get, post
from litestar.datastructures import State
from litestar.di import NamedDependency, Provide
from litestar.exceptions import HTTPException, NotFoundException
from litestar.openapi import OpenAPIConfig
from litestar.params import FromPath, FromQuery
from litestar.status_codes import (
    HTTP_202_ACCEPTED,
    HTTP_403_FORBIDDEN,
    HTTP_422_UNPROCESSABLE_ENTITY,
    HTTP_429_TOO_MANY_REQUESTS,
    HTTP_503_SERVICE_UNAVAILABLE,
)
from pydantic import BaseModel, ConfigDict, ValidationError

from semgen.api.jobs import ConstructResult, JobLimitExceeded, JobStore
from semgen.concept_model import load_concept_model
from semgen.export import construct_documents, construct_header, construct_summary, semgen_version
from semgen.fhir import FhirError, patient_ids
from semgen.knowledge import OptimusKG
from semgen.pipeline import ConstructSources, run_construct
from semgen.refrange import open_mayo
from semgen.retention import RetentionReview, load_reviews
from semgen.settings import ConfigError, Settings
from semgen.snomed import load_rf2
from semgen.terminology import load_policy
from semgen.umls import UmlsIndex


@dataclass(frozen=True)
class ApiLimits:
    """Server-side bounds."""

    workers: int = 1                  # concurrent runs
    max_construct_results: int = 4    # finished construct jobs kept in memory
    max_body_bytes: int = 5 * 1024 * 1024
    wait_seconds: float = 30.0        # longest ?wait the server honours
    max_construct_body_bytes: int = 32 * 1024 * 1024
    max_construct_patients: int = 1000
    max_construct_in_flight: int = 2  # construct jobs queued or running, in total


SOURCE_NAMES = ("snomed", "concept_model", "optimuskg", "umls_index", "mayo")


def is_loopback(host: str | None) -> bool:
    """``localhost`` or a loopback address (127.0.0.0/8, ::1)."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


class ConstructIn(BaseModel):
    """Patient ids of the server-configured raw FHIR directory (null: all) and optional reviewed retention
    decisions."""

    model_config = ConfigDict(extra="forbid")

    patients: list[str] | None = None
    retention_reviews: list[RetentionReview] | None = None


def _jobs(state: State) -> JobStore:
    return state["jobs"]


def _limits(state: State) -> ApiLimits:
    return state["limits"]


def _pydantic_detail(e: ValidationError, prefix: str = "") -> str:
    """``loc: msg`` per error, without the offending input values."""
    return "; ".join(f"{'.'.join(str(x) for x in (*([prefix] if prefix else []), *err['loc'])) or 'body'}: {err['msg']}"
                     for err in e.errors(include_input=False, include_url=False))


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict:
    keys = [k for k, _ in pairs]
    if dup := sorted({k for k in keys if keys.count(k) > 1}):
        raise ValueError(f"duplicate key {dup[0]!r} in a JSON object")
    return dict(pairs)


@dataclass(frozen=True)
class _ConstructInput:
    patients: list[str] | None
    reviews: dict[tuple[str, str], RetentionReview] | None
    reviews_sha256: str | None


def _parse_construct(raw: bytes, max_patients: int, available: list[str]) -> _ConstructInput:
    """Validate a construct request body completely; every failure is a 422 naming the field."""
    def bad(detail: str) -> HTTPException:
        return HTTPException(status_code=HTTP_422_UNPROCESSABLE_ENTITY, detail=detail)
    try:
        obj = json.loads(raw, object_pairs_hook=_no_duplicate_keys)
    except (ValueError, RecursionError) as e:
        raise bad(f"body: {e}") from e
    try:
        req = ConstructIn.model_validate(obj)
    except ValidationError as e:
        raise bad(_pydantic_detail(e)) from e
    if req.patients is not None:
        if len(req.patients) > max_patients:
            raise bad(f"patients: {len(req.patients)} ids exceed the limit of {max_patients}")
        seen: dict[str, int] = {}
        for i, pid in enumerate(req.patients):
            if pid in seen:
                raise bad(f"patients[{i}]: duplicate patient id (also patients[{seen[pid]}])")
            seen[pid] = i
        if unknown := sorted(set(req.patients) - set(available)):
            raise bad(f"patients: {len(unknown)} id(s) have no raw FHIR bundle")
    reviews, sha = None, None
    if req.retention_reviews is not None:
        rows = [r.model_dump(mode="json") for r in req.retention_reviews]
        reviews = load_reviews(rows)
        sha = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return _ConstructInput(req.patients, reviews, sha)


def _loaded(sources: dict[str, tuple[Any, str]]) -> dict[str, Any]:
    """The opened resources a request runs with; a configured one that is loading or failed is 503."""
    for name, (_, st) in sources.items():
        if st == "loading":
            raise HTTPException(status_code=HTTP_503_SERVICE_UNAVAILABLE, detail=f"{name} loading")
        if st.startswith("failed"):
            raise HTTPException(status_code=HTTP_503_SERVICE_UNAVAILABLE,
                                detail=f"{name} unavailable: {st.removeprefix('failed: ')}")
    return {name: obj for name, (obj, _) in sources.items()}


def _openers(settings: Settings) -> dict[str, Callable[[], Any]]:
    """The configured knowledge resources and how to open each (unconfigured ones are absent)."""
    out: dict[str, Callable[[], Any]] = {}
    if settings.rf2_dir is not None:
        out["snomed"] = functools.partial(load_rf2, settings.rf2_dir, settings.cache_dir)
        out["concept_model"] = functools.partial(load_concept_model, settings.rf2_dir, settings.cache_dir)
    if settings.optimuskg_dir is not None:
        out["optimuskg"] = functools.partial(OptimusKG.open, Path(settings.optimuskg_dir).resolve())
    if settings.umls_index_dir is not None:
        out["umls_index"] = functools.partial(UmlsIndex, settings.umls_index_dir)
    if settings.mayo_db is not None:
        out["mayo"] = functools.partial(open_mayo, settings.mayo_db, settings.mayo_test_map)
    return out


# --- handlers ----------------------------------------------------------------------------------------------------
@get("/health", tags=["service"])
async def health() -> dict:
    """Liveness: the process is serving requests (resources may still be loading)."""
    return {"status": "ok", "version": semgen_version()}


@get("/ready", tags=["service"])
async def ready(state: State) -> Response[dict]:
    """Readiness: 200 once every configured knowledge resource is loaded, 503 while one loads or after a failure."""
    sources = {k: st for k, (_, st) in state["sources"].items()}
    for name, st in sources.items():
        if st == "loading" or st.startswith("failed"):
            return Response({"status": "loading" if st == "loading" else "failed",
                             "error": None if st == "loading" else f"{name} {st}", "sources": sources},
                            status_code=HTTP_503_SERVICE_UNAVAILABLE)
    return Response({"status": "ready", "sources": sources})


@get("/v1/config", tags=["config"])
async def config(limits: NamedDependency[ApiLimits], state: State) -> dict:
    """The active motif policy (version and sha256), the source states, locations (configured / exists, no paths)
    and the server's limits."""
    pol = state["policy"]
    return {"motif_policy": {"version": pol.version, "sha256": pol.sha256},
            "sources": {k: st for k, (_, st) in state["sources"].items()},
            "locations": state["settings"].describe(), "limits": asdict(limits)}


@get("/v1/jobs/{job_id:str}", tags=["construct"])
async def get_job(job_id: FromPath[str], jobs: NamedDependency[JobStore]) -> dict:
    job = jobs.get(job_id)
    if job is None:
        raise NotFoundException(f"no job {job_id}")
    return job.to_json()


@get("/v1/jobs/{job_id:str}/result", tags=["construct"])
async def get_result(job_id: FromPath[str], jobs: NamedDependency[JobStore]) -> Response[Any]:
    """The construct sections as one canonical JSON object. 409 while the job is not finished or after it failed."""
    job = jobs.get(job_id)
    if job is None:
        raise NotFoundException(f"no job {job_id}")
    if job.status == "failed":
        return Response({"job_id": job.id, "status": job.status, "error": job.error}, status_code=409)
    if job.result is None:
        return Response({"job_id": job.id, "status": job.status}, status_code=409)
    return Response(content=job.result.body, media_type="application/json")


async def construct(request: Request, state: State, jobs: NamedDependency[JobStore],
                    limits: NamedDependency[ApiLimits], wait: FromQuery[float] = 0.0) -> Response[dict]:
    """Run the pipeline over server-configured MIMIC FHIR data for the requested patient ids, as a job. Loopback
    peers only (403 otherwise). 413 oversize body, 422 invalid input, 503 a source unavailable, 429 at the in-flight
    limit; otherwise the job (202), or 200 when ``?wait=SECONDS`` saw it finish."""
    peer = request.client
    if peer is None or not is_loopback(peer.host):
        raise HTTPException(status_code=HTTP_403_FORBIDDEN, detail="construct is served to loopback peers only")
    settings: Settings = state["settings"]
    if settings.fhir_raw_dir is None:
        raise HTTPException(status_code=HTTP_503_SERVICE_UNAVAILABLE,
                            detail="no raw FHIR directory configured (SEMGEN_FHIR_RAW_DIR)")
    raw = b"".join([chunk async for chunk in request.stream()])
    try:
        available = await jobs.run_blocking(functools.partial(patient_ids, settings.fhir_raw_dir))
    except FhirError as e:
        raise HTTPException(status_code=HTTP_503_SERVICE_UNAVAILABLE, detail=str(e)) from e
    inp = await jobs.run_blocking(functools.partial(_parse_construct, raw, limits.max_construct_patients, available))
    del raw
    res = _loaded(state["sources"])
    coded = Path(settings.fhir_coded_dir) if settings.fhir_coded_dir is not None else None
    if coded is not None and not (coded / "bundles").is_dir():
        raise HTTPException(status_code=HTTP_503_SERVICE_UNAVAILABLE, detail="coded FHIR build has no bundles/")
    sources = ConstructSources(fhir_raw=Path(settings.fhir_raw_dir), fhir_coded=coded, kg=res.get("optimuskg"),
                               umls=res.get("umls_index"), hierarchy=res.get("snomed"),
                               concept_model=res.get("concept_model"), mayo=res.get("mayo"), policy=state["policy"])
    params = {"patients": len(inp.patients) if inp.patients is not None else len(available),
              "retention_reviews": inp.reviews_sha256}

    def run() -> ConstructResult:
        result = run_construct(sources, inp.patients, inp.reviews)
        header = construct_header(result, patient_filter=inp.patients,
                                  kg=sources.kg.snapshot if sources.kg else None, reviews_sha256=inp.reviews_sha256)
        body = json.dumps(construct_documents(result, header), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=True, allow_nan=False).encode()
        return ConstructResult(body, construct_summary(result))

    try:
        job = jobs.submit("construct", params, run, max_in_flight=limits.max_construct_in_flight)
    except JobLimitExceeded as e:
        raise HTTPException(status_code=HTTP_429_TOO_MANY_REQUESTS, detail=str(e)) from e
    if wait > 0:
        await jobs.wait(job, min(wait, limits.wait_seconds))
    done = job.status in {"succeeded", "failed"}
    return Response(job.to_json(), status_code=200 if done else HTTP_202_ACCEPTED)


# --- application -------------------------------------------------------------------------------------------------
def _error_handler(_: Request, exc: ConfigError) -> Response:
    return Response({"status_code": 500, "detail": f"configuration error: {exc}"}, status_code=500)


def create_app(*, settings: Settings | None = None, limits: ApiLimits | None = None, debug: bool = False,
               sources: dict[str, Any] | None = None, expose_construct: bool = True) -> Litestar:
    """A Litestar app. Without ``sources`` (name -> already opened resource, e.g. in tests), every resource
    configured in ``settings`` (default ``Settings.from_env()``) is opened in a background thread at startup.
    ``expose_construct=False`` leaves ``POST /v1/construct`` unregistered."""
    settings = settings if settings is not None else Settings.from_env()
    limits = limits or ApiLimits()
    openers = {} if sources is not None else _openers(settings)
    initial: dict[str, tuple[Any, str]] = {n: (None, "not_configured") for n in SOURCE_NAMES}
    if sources is not None:
        initial.update({n: (obj, "loaded") for n, obj in sources.items() if obj is not None})
    initial.update({n: (None, "loading") for n in openers})

    @contextlib.asynccontextmanager
    async def lifespan(app: Litestar) -> AsyncIterator[None]:
        app.state.jobs = JobStore(limits.workers, limits.max_construct_results)
        app.state.limits, app.state.settings = limits, settings
        app.state.sources = dict(initial)
        app.state.policy = load_policy()
        task = None
        if openers:
            async def load() -> None:
                for name, opener in openers.items():
                    try:
                        obj = await asyncio.to_thread(opener)
                        st = (obj, "loaded" if obj is not None else "failed: file not found")
                    except Exception as e:   # noqa: BLE001 - surfaced through /ready and the construct route
                        st = (None, f"failed: {type(e).__name__}: {e}")
                    app.state.sources = {**app.state.sources, name: st}
            task = asyncio.create_task(load())
        try:
            yield
        finally:
            if task is not None:
                task.cancel()
            app.state.jobs.shutdown()

    handlers: list[Any] = [health, ready, config, get_job, get_result]
    if expose_construct:
        handlers.append(post("/v1/construct", tags=["construct"], status_code=HTTP_202_ACCEPTED,
                             request_max_body_size=limits.max_construct_body_bytes)(construct))
    return Litestar(
        route_handlers=handlers,
        dependencies={"jobs": Provide(_jobs, sync_to_thread=False), "limits": Provide(_limits, sync_to_thread=False)},
        lifespan=[lifespan],
        exception_handlers={ConfigError: _error_handler},
        request_max_body_size=limits.max_body_bytes,
        openapi_config=OpenAPIConfig(title="semgen", version=semgen_version(),
                                     description="Knowledge-enriched clinical patient motifs and attribute removal"),
        debug=debug,
    )
