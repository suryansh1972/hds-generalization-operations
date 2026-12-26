"""Pipeline layer: registry, plug-ins, ordering, resume, links, failure stop. Uses toy stages only (no data)."""
import json

import pytest

from semgen2.pipeline import Stage, register, run
from semgen2.pipeline.registry import load
from semgen2.pipeline.runner import load_config, plan


def _writer(name, ok=True):
    def fn(ctx):
        ctx.out.mkdir(parents=True, exist_ok=True)
        ups = {k: (v / "value.txt").read_text() for k, v in ctx.inputs.items()}
        (ctx.out / "value.txt").write_text(name + "(" + ",".join(f"{k}={ups[k]}" for k in sorted(ups)) + ")" + str(ctx.params.get("x", "")))
        return {"all_checks_pass": ok, "checks": [{"check": "toy", "pass": ok}]}
    return fn


@pytest.fixture
def toy():
    register(Stage("t_a", "A", _writer("a")), replace=True)
    register(Stage("t_b", "B", _writer("b"), requires=("t_a",), defaults={"x": 1}), replace=True)
    register(Stage("t_c", "C", _writer("c"), requires=("t_a", "t_b")), replace=True)
    return {"stages": ["t_a", {"stage": "t_b", "params": {"x": 2}}, "t_c"]}


def test_builtin_default_config_is_valid():
    stages, _ = plan(load_config())
    assert [s.name for s in stages] == ["observations", "vertical", "temporal", "anchors", "anchor_correction", "evidence",
                                        "evidence_final", "motifs", "physio", "anchor_profiles"]


def test_runs_in_order_with_params(toy, tmp_path):
    m = run(toy, tmp_path, log=lambda *a: None)
    assert m["passed"] and [s["status"] for s in m["stages"]] == ["pass"] * 3
    assert (tmp_path / "t_c" / "value.txt").read_text() == "c(t_a=a(),t_b=b(t_a=a())2)"
    assert json.loads((tmp_path / "t_b" / "_stage.json").read_text())["params"]["x"] == 2


def test_resume_skips_completed_and_override(toy, tmp_path):
    run(toy, tmp_path, log=lambda *a: None)
    m = run(toy, tmp_path, start="t_b", overrides={"t_b": {"x": 9}}, log=lambda *a: None)
    assert [s["status"] for s in m["stages"]] == ["skipped (already complete)"] * 2
    m = run(toy, tmp_path, only=["t_b"], force=True, overrides={"t_b": {"x": 9}}, log=lambda *a: None)
    assert (tmp_path / "t_b" / "value.txt").read_text().endswith("9")


def test_link_uses_existing_directory(toy, tmp_path):
    ext = tmp_path / "frozen_a"
    ext.mkdir()
    (ext / "value.txt").write_text("FROZEN")
    m = run(toy, tmp_path / "r", links={"t_a": str(ext)}, log=lambda *a: None)
    assert m["stages"][0]["status"] == "linked" and not (tmp_path / "r" / "t_a").exists()
    assert (tmp_path / "r" / "t_b" / "value.txt").read_text() == "b(t_a=FROZEN)2"


def test_failure_stops_pipeline(toy, tmp_path):
    register(Stage("t_b", "B", _writer("b", ok=False), requires=("t_a",)), replace=True)
    m = run(toy, tmp_path, log=lambda *a: None)
    assert not m["passed"] and [s["stage"] for s in m["stages"]] == ["t_a", "t_b"] and not (tmp_path / "t_c").exists()
    assert m["stages"][-1]["failed_checks"] == ["toy"]


def test_dependency_order_and_unknown_stage_rejected(toy):
    with pytest.raises(ValueError):
        plan({"stages": ["t_b", "t_a"]})
    with pytest.raises(KeyError):
        plan({"stages": ["no_such_stage"]})


def test_plugin_module_and_replacement(tmp_path, monkeypatch):
    (tmp_path / "toy_plugin_mod.py").write_text(
        "from semgen2.pipeline import Stage, register\n"
        "register(Stage('t_plugin', 'plugin', lambda ctx: {'all_checks_pass': True}), replace=True)\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert "t_plugin" in load(["toy_plugin_mod"])
    with pytest.raises(ValueError):
        register(Stage("t_plugin", "dup", lambda ctx: {}))
