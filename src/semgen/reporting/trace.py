"""Run observability: stage logging and the patient-level trace (``semgen -v`` / ``-vv`` / ``--trace-patient``).

Levels. ``WARNING`` (default): unavailable sources, unresolved records. ``INFO`` (``-v``): one line per stage with its
counts and runtime, counts only, no patient id and no clinical wording. ``DEBUG`` (``-vv``): per patient, why each
disease did or did not become a motif and which relations were not matched and why. A
patient id and clinical labels appear only there, and only for the patients named by ``--trace-patient`` (every patient
when none is named). Logs read what a run already computed; they never change it.
"""
from __future__ import annotations

import logging
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import contextmanager

LOG = logging.getLogger("semgen")
FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def configure(verbosity: int = 0, stream=None) -> None:
    """``0`` warnings only, ``1`` stage summaries, ``2`` per-patient trace. Idempotent."""
    LOG.setLevel((logging.WARNING, logging.INFO, logging.DEBUG)[min(max(verbosity, 0), 2)])
    for old in [h for h in LOG.handlers if getattr(h, "_semgen", False)]:   # replaced, so it binds the current stderr
        LOG.removeHandler(old)
    h = logging.StreamHandler(stream or sys.stderr)
    h.setFormatter(logging.Formatter(FORMAT))
    h._semgen = True   # type: ignore[attr-defined]
    LOG.addHandler(h)


class StageClock:
    """Accumulates the runtime and the input / output counts of each stage over the patients of a run."""

    def __init__(self) -> None:
        self.seconds: defaultdict[str, float] = defaultdict(float)
        self.inputs: Counter[str] = Counter()
        self.outputs: Counter[str] = Counter()

    @contextmanager
    def stage(self, name: str):
        t = time.perf_counter()
        try:
            yield
        finally:
            self.seconds[name] += time.perf_counter() - t

    def count(self, name: str, *, inputs: int, outputs: int) -> None:
        self.inputs[name] += inputs
        self.outputs[name] += outputs

    def log(self, patients: int) -> None:
        if not LOG.isEnabledFor(logging.INFO):
            return
        for name in self.seconds:
            LOG.info("stage=%s patients=%d in=%d out=%d seconds=%.2f", name, patients, self.inputs[name],
                     self.outputs[name], self.seconds[name])


def wanted(patient_id: str, only: Iterable[str] | None) -> bool:
    return LOG.isEnabledFor(logging.DEBUG) and (not only or patient_id in set(only))


def trace_patient(pid: str, record, ident, motifs, only: Iterable[str] | None = None) -> None:
    """DEBUG: the answers to "why" for one patient, from what the stages already produced."""
    if not wanted(pid, only):
        return
    d = LOG.debug
    d("patient %s: %d facts, %d stays, %d unresolved record(s)", pid, len(record.facts),
      len({e.stay_id for e in record.encounters.values()}), len(record.unresolved))
    for rid, why, detail in record.unresolved:
        d("  unresolved %s: %s (%s)", rid, why, detail)
    blocked = Counter(f"{b.status}:{b.blocked_reason}" for b in ident.buckets.values() if not b.bucket)
    for k, n in sorted(blocked.items()):
        d("  bucketing not applied: %s x%d", k, n)
    in_motif = {m.disease_key: m.motif_id for m in motifs}
    for c in ident.candidates:
        d("  disease %s [%s] mapping=%s status=%s matched=%s -> %s", c.disease_key, c.disease_label, c.disease_mapping,
          c.status, dict(sorted(c.matched_by_kind.items())),
          f"motif {in_motif[c.disease_key]}" if c.disease_key in in_motif else f"no motif ({c.coverage_reason})")
    why = Counter(r.reason for r in ident.relations if not r.matched)
    for reason, n in sorted(why.items(), key=lambda x: (-x[1], x[0])):
        d("  relation not matched: %s x%d", reason or "-", n)
    for m in motifs:
        d("  motif %s: %d members, %d edges, %d disease link(s)", m.motif_id, len(m.members), len(m.edges),
          len(m.disease_links))
