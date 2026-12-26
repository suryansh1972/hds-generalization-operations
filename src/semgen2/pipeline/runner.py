"""End-to-end runner: resolves the stage graph from a pipeline config and runs the stages in order.

Each stage writes into ``<root>/<dir>``; a stage whose directory already holds a passing ``_stage.json`` marker is
skipped unless forced, so an interrupted run resumes where it stopped. ``links`` point a stage at an existing run
directory instead of computing it (e.g. reuse frozen Stage 1-3 outputs while developing a later stage).
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from semgen2.pipeline.registry import load
from semgen2.pipeline.stage import RESOURCES, Stage, StageContext, checks, passed
from semgen2.settings import REPO_ROOT

DEFAULT_CONFIG = RESOURCES / "pipeline_default.json"
MARKER = "_stage.json"


def load_config(path: str | Path | None = None) -> dict:
    p = Path(path) if path else DEFAULT_CONFIG
    return json.loads(p.read_text())


def plan(config: dict, start: str | None = None, stop: str | None = None, only: list[str] | None = None) -> tuple[list[Stage], dict[str, Stage]]:
    reg = load(config.get("plugins"))
    order = [s["stage"] if isinstance(s, dict) else s for s in config["stages"]]
    missing = [n for n in order if n not in reg]
    if missing:
        raise KeyError(f"unknown stages {missing}; registered: {sorted(reg)}")
    for i, n in enumerate(order):
        bad = [r for r in reg[n].requires if r not in order[:i]]
        if bad:
            raise ValueError(f"stage '{n}' requires {bad}, which must come earlier in the pipeline")
    lo = order.index(start) if start else 0
    hi = order.index(stop) + 1 if stop else len(order)
    sel = [n for n in order[lo:hi] if not only or n in only]
    return [reg[n] for n in sel], {n: reg[n] for n in order}


def _entries(config: dict) -> dict[str, dict]:
    return {(s["stage"] if isinstance(s, dict) else s): (s if isinstance(s, dict) else {}) for s in config["stages"]}


def stage_dirs(config: dict, root: Path, links: dict[str, str] | None = None) -> dict[str, Path]:
    out = {}
    for name, e in _entries(config).items():
        out[name] = root / e.get("dir", name)
    for name, e in _entries(config).items():
        if e.get("link"):
            out[name] = (REPO_ROOT / e["link"]) if not Path(e["link"]).is_absolute() else Path(e["link"])
    for name, p in (links or {}).items():
        out[name] = Path(p)
    return out


def _done(d: Path) -> bool:
    m = d / MARKER
    return m.is_file() and json.loads(m.read_text()).get("passed", False)


def run(config: dict, root: str | Path, start: str | None = None, stop: str | None = None, only: list[str] | None = None,
        force: bool = False, links: dict[str, str] | None = None, overrides: dict[str, dict[str, Any]] | None = None,
        log: Callable[..., None] = print) -> dict:
    root = Path(root)
    selected, allst = plan(config, start, stop, only)
    dirs = stage_dirs(config, root, links)
    entries = _entries(config)
    linked = set(links or {}) | {n for n, e in entries.items() if e.get("link")}
    manifest: dict[str, Any] = {"root": str(root), "started_utc": datetime.now(timezone.utc).isoformat(), "stages": []}
    ok = True
    for st in selected:
        d = dirs[st.name]
        rec: dict[str, Any] = {"stage": st.name, "title": st.title, "dir": str(d)}
        if st.name in linked:
            rec["status"] = "linked"
            log(f"[link] {st.name:18} -> {d}")
        elif _done(d) and not force:
            rec["status"] = "skipped (already complete)"
            log(f"[skip] {st.name:18} {d}")
        else:
            for r in st.requires:
                if not dirs[r].exists():
                    raise FileNotFoundError(f"stage '{st.name}' needs '{r}' at {dirs[r]}, which does not exist; run it first or link it")
            params = {**st.defaults, **entries[st.name].get("params", {}), **(overrides or {}).get(st.name, {})}
            ctx = StageContext(out=d, inputs={r: dirs[r] for r in st.requires + st.optional if r in dirs and dirs[r].exists()},
                               params=params, log=log)
            log(f"[run ] {st.name:18} {st.title}")
            t0 = time.time()
            report = st.run(ctx)
            secs = round(time.time() - t0, 1)
            good = passed(report)
            failed = [k for k, v in checks(report) if not v]
            rec.update(status="pass" if good else "FAIL", seconds=secs, failed_checks=failed)
            d.mkdir(parents=True, exist_ok=True)
            (d / MARKER).write_text(json.dumps({"stage": st.name, "version": st.version, "passed": good, "seconds": secs,
                                                "params": params, "inputs": {k: str(v) for k, v in ctx.inputs.items()},
                                                "finished_utc": datetime.now(timezone.utc).isoformat()}, indent=2, default=str))
            log(f"       {'PASS' if good else 'FAIL'} in {secs}s" + (f"; failed checks: {failed}" if failed else ""))
            if not good:
                ok = False
                manifest["stages"].append(rec)
                break
        manifest["stages"].append(rec)
    manifest["passed"] = ok
    manifest["finished_utc"] = datetime.now(timezone.utc).isoformat()
    root.mkdir(parents=True, exist_ok=True)
    (root / "pipeline_manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest
