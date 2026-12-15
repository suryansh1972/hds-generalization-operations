"""``POST /v1/construct``: patient ids against server-configured FHIR data (D-8); the same pipeline as the CLI."""
import json
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("litestar")
from litestar.testing import TestClient  # noqa: E402

from semgen import Settings, cli  # noqa: E402
from semgen.api import ApiLimits, create_app  # noqa: E402
from semgen.export import _doc, _jsonl  # noqa: E402
from semgen.knowledge import OptimusKG  # noqa: E402
from semgen.umls import UmlsIndex  # noqa: E402
from tests.support import motif_data as D  # noqa: E402

pytestmark = pytest.mark.api
REPO = Path(__file__).resolve().parents[1]
RF2 = REPO / "tests" / "fixtures" / "rf2"
LOOPBACK, REMOTE = ("127.0.0.1", 123), ("10.0.0.1", 123)
SECTIONS = {"run_header", "patients", "patient_records", "encounter_context", "context_patterns", "candidates", "diagnoses", "derived_facts", "motifs", "reduced_motifs", "relations", "mappings",
            "references", "report"}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return D.world(tmp_path_factory.mktemp("w"))


@pytest.fixture(scope="module")
def loaded(world):
    return {"optimuskg": OptimusKG.open(world["kg"].resolve()), "umls_index": UmlsIndex(world["umls"])}


@pytest.fixture
def engine():   # kept as a parameter name only: the app has no engine, it runs semgen.pipeline.run_construct
    return None


def peer_client(app, peer=LOOPBACK) -> TestClient:
    async def asgi(scope, receive, send):
        if scope["type"] == "http":
            scope = {**scope, "client": peer}
        await app(scope, receive, send)
    return TestClient(asgi)


def settings_for(world, tmp_path, **kw) -> Settings:
    return Settings(cache_dir=tmp_path, fhir_coded_dir=world["coded"], **kw)


def make_client(engine, world, tmp_path, *, knowledge=None, limits=None, expose=True, peer=LOOPBACK, settings=None):
    app = create_app(settings=settings or settings_for(world, tmp_path), limits=limits, sources=knowledge,
                     expose_construct=expose)
    return app, peer_client(app, peer)


def post(c, body, wait=30):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return c.post(f"/v1/construct?wait={wait}", content=raw, headers={"content-type": "application/json"})


def _wait(pred, timeout=30.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError("condition never held")


def result(c, job):
    return c.get(f"/v1/jobs/{job['job_id']}/result").content


def test_construct_roundtrip(engine, world, tmp_path, loaded):
    app, c = make_client(engine, world, tmp_path, knowledge=loaded)
    with c:
        r = post(c, {"patients": ["SYN-1", "SYN-2"]})
        assert r.status_code == 200 and r.json()["status"] == "succeeded", r.text
        body = json.loads(result(c, r.json()))
        assert set(body) == SECTIONS and body["report"]["patients"] == 2
        assert [p["patient_id"] for p in body["patients"]] == ["SYN-1", "SYN-2"]
        assert r.json()["summary"]["patients_with_motifs"] == 1
        all_ = post(c, {"patients": None}).json()
        assert json.loads(result(c, all_))["report"]["patients"] == 3       # null: every bundle of the build


def test_identical_requests_give_identical_bytes(engine, world, tmp_path, loaded):
    _, c = make_client(engine, world, tmp_path, knowledge=loaded)
    with c:
        a, b = (result(c, post(c, {"patients": ["SYN-1"]}).json()) for _ in range(2))
        assert a == b


@pytest.mark.parametrize("body,detail", [
    ({"patients": ["NOPE"]}, "no bundle"),
    ({"patients": ["SYN-1", "SYN-1"]}, "duplicate patient id"),
    ({"patients": ["SYN-1"], "extra": 1}, "extra"),
    ({"patients": "SYN-1"}, "patients"),
    ({"retention_reviews": [{"motif_id": "m"}]}, "retention_reviews"),
    (b'{"patients": [], "patients": []}', "duplicate key"),
    (b"{not json", "body"),
])
def test_invalid_input_is_422_and_no_job(engine, world, tmp_path, loaded, body, detail):
    app, c = make_client(engine, world, tmp_path, knowledge=loaded)
    with c:
        r = post(c, body)
        assert r.status_code == 422 and detail in r.json()["detail"]
        assert "SYN-1" not in r.json()["detail"] or detail.startswith("duplicate")


def test_too_many_patients_is_422(engine, world, tmp_path, loaded):
    _, c = make_client(engine, world, tmp_path, knowledge=loaded, limits=ApiLimits(max_construct_patients=1))
    with c:
        assert post(c, {"patients": ["SYN-1", "SYN-2"]}).status_code == 422


def test_body_over_limit_is_413(engine, world, tmp_path, loaded):
    _, c = make_client(engine, world, tmp_path, knowledge=loaded, limits=ApiLimits(max_construct_body_bytes=8))
    with c:
        assert post(c, {"patients": ["SYN-1", "SYN-2"]}).status_code == 413


def test_in_flight_limit_is_429(engine, world, tmp_path, loaded, monkeypatch):
    import semgen.api.app as appmod
    gate = threading.Event()
    real = appmod.run_construct

    def slow(*a, **k):
        gate.wait(30)
        return real(*a, **k)
    monkeypatch.setattr(appmod, "run_construct", slow)
    app, c = make_client(engine, world, tmp_path, knowledge=loaded)
    with c:
        assert post(c, {"patients": ["SYN-2"]}, wait=0).status_code == 202
        assert post(c, {"patients": ["SYN-2"]}, wait=0).status_code == 202
        assert post(c, {"patients": ["SYN-2"]}, wait=0).status_code == 429
        gate.set()


def test_non_loopback_peer_is_403(engine, world, tmp_path, loaded):
    _, c = make_client(engine, world, tmp_path, knowledge=loaded, peer=REMOTE)
    with c:
        assert post(c, {"patients": ["SYN-1"]}).status_code == 403


def test_construct_not_registered_when_not_exposed(engine, world, tmp_path, loaded):
    _, c = make_client(engine, world, tmp_path, knowledge=loaded, expose=False)
    with c:
        assert post(c, {"patients": ["SYN-1"]}).status_code in (404, 405)


@pytest.mark.parametrize("ready", ["loading", "failed"])
def test_unavailable_source_is_503(engine, world, tmp_path, ready, monkeypatch):
    import semgen.api.app as appmod
    gate = threading.Event()

    def opener(*a, **k):
        if ready == "loading":
            gate.wait(30)
        raise RuntimeError("broken release")
    monkeypatch.setattr(appmod.OptimusKG, "open", opener)
    app = create_app(settings=settings_for(world, tmp_path, optimuskg_dir=world["kg"]))
    with peer_client(app) as c:
        if ready == "failed":
            _wait(lambda: c.get("/ready").json()["status"] == "failed")
        r = c.get("/ready")
        assert r.status_code == 503 and r.json()["status"] == ready
        assert post(c, {"patients": ["SYN-1"]}).status_code == 503
        gate.set()


def test_no_coded_build_is_503(engine, world, tmp_path):
    _, c = make_client(engine, world, tmp_path, settings=Settings(cache_dir=tmp_path))
    with c:
        assert post(c, {"patients": None}).status_code == 503


def test_not_configured_sources_run_without_their_relations(engine, world, tmp_path):
    _, c = make_client(engine, world, tmp_path, knowledge={})
    with c:
        body = json.loads(result(c, post(c, {"patients": ["SYN-1"]}).json()))
        assert body["run_header"]["sources"]["optimuskg"] == "not_configured" and body["report"]["motifs"] == 0


def test_config_reports_policy_and_sources(engine, world, tmp_path, loaded):
    _, c = make_client(engine, world, tmp_path, knowledge=loaded)
    with c:
        cfg = c.get("/v1/config").json()
        assert cfg["motif_policy"]["version"] == "motif-policy-6"
        assert cfg["sources"] == {"snomed": "not_configured", "concept_model": "not_configured",
                                  "optimuskg": "loaded", "umls_index": "loaded", "mayo": "not_configured"}


def test_api_equals_the_cli(world, tmp_path, monkeypatch):
    """The app loads SNOMED CT, the KG and the UMLS index from settings; the same inputs through ``semgen construct``
    give byte-identical sections (the one production pipeline)."""
    import os
    for k in [k for k in os.environ if k.startswith("SEMGEN_") and k != "SEMGEN_CACHE_DIR"]:
        monkeypatch.delenv(k)          # the CLI reads SEMGEN_*; the app here gets explicit settings only
    monkeypatch.setenv("SEMGEN_ENV_FILE", "")   # and no ./.env
    settings = settings_for(world, tmp_path / "cache", rf2_dir=RF2, optimuskg_dir=world["kg"],
                            umls_index_dir=world["umls"])
    app = create_app(settings=settings)
    with peer_client(app) as c:
        _wait(lambda: c.get("/ready").status_code == 200, timeout=120)
        got = json.loads(result(c, post(c, {"patients": None}).json()))
    out = tmp_path / "out"
    assert cli.main(["construct", "--fhir-coded", str(world["coded"]),
                     "--optimuskg", str(world["kg"]), "--umls-index", str(world["umls"]), "--rf2", str(RF2),
                     "--out", str(out)]) == 0
    for path in out.iterdir():
        text = _jsonl(got[path.stem]) if path.suffix == ".jsonl" else _doc(got[path.stem])
        assert text == path.read_text(), path.stem
