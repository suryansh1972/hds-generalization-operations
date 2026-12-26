"""The plug-in contract: a Stage is a named step with declared upstream stages and a run function.

A stage reads only its declared inputs (upstream run directories) and its parameters, and writes only into ``ctx.out``.
Its run function returns a report dict; ``passed`` normalises the different report shapes of the built-in stages.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

RESOURCES = Path(__file__).resolve().parents[1] / "resources"


@dataclass
class StageContext:
    out: Path                                   # this stage's run directory
    inputs: dict[str, Path]                     # upstream stage name -> its run directory
    params: dict[str, Any] = field(default_factory=dict)
    log: Callable[..., None] = print

    def input(self, name: str) -> Path:
        if name not in self.inputs:
            raise KeyError(f"stage input '{name}' was not provided (declare it in Stage.requires)")
        return self.inputs[name]

    def resource(self, key: str, default: str | None = None) -> Path:
        """A parameter naming a file: a bare file name is looked up in semgen2/resources, anything else is a path."""
        v = self.params.get(key, default)
        if v is None:
            raise KeyError(f"parameter '{key}' is required")
        p = Path(v)
        return RESOURCES / p if len(p.parts) == 1 and (RESOURCES / p).exists() else p


@dataclass(frozen=True)
class Stage:
    name: str                                   # unique id, e.g. "motifs"
    title: str                                  # human label, e.g. "Stage 6: motif construction"
    run: Callable[[StageContext], dict]
    requires: tuple[str, ...] = ()              # upstream stage names, in the order the run function expects
    optional: tuple[str, ...] = ()              # upstream stages used when present (comparisons only)
    defaults: dict[str, Any] = field(default_factory=dict)
    version: str = "1"


def passed(report: dict) -> bool:
    if "all_checks_pass" in report:
        return bool(report["all_checks_pass"])
    if "software_pass" in report:
        return bool(report["software_pass"])
    if "run" in report and "failures" in report["run"]:
        return not report["run"]["failures"]
    return True


def checks(report: dict) -> list[tuple[str, bool]]:
    c = report.get("checks")
    if isinstance(c, dict):
        return [(k, bool(v)) for k, v in c.items()]
    if isinstance(c, list):
        return [(x.get("check", "?"), bool(x.get("pass"))) for x in c if isinstance(x, dict)]
    return []
