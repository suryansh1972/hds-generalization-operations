"""The library entry point: get the motifs of a cohort in one call.

::

    import semgen

    motifs = semgen.find_motifs(fhir_coded="HDS_coded_fhir.zip", optimuskg="kg/3.2", umls_index="umls-index/",
                                rf2="SnomedCT_...", patients=["MIMIC-00017"])        # or configure SEMGEN_* variables
    for motif in motifs.motifs("MIMIC-00017"):
        print(motif.disease_label, [d["label"] for d in motif.diseases], len(motif.members))
    motifs.write("out/")                                   # the same files `semgen construct` writes
    sections = semgen.load_run("out/")                     # read a written run back (dicts, no pipeline needed)

``find_motifs`` runs the one production pipeline (``semgen.pipeline.run_construct``; the CLI and the HTTP API call
the same code). Arguments that are not given are read from the ``SEMGEN_*`` environment variables
(``semgen.settings.Settings``). Nothing is ranked or filtered: every matched anchor (a recorded disease with at least one recorded attribute
related to it by an eligible knowledge relationship) of every selected patient is a motif; ``MotifSet.candidates`` also
lists the unmatched anchors with their coverage reason.
"""
from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from semgen.construction.construct import PatientMotif
from semgen.identification.identify import Candidate
from semgen.pipeline import ConstructRun, ConstructSources, PatientRun, open_sources, run_construct
from semgen.reporting.export import construct_documents, construct_header, construct_summary, write_construct_run
from semgen.settings import Settings

RUN_SECTIONS = ("run_header", "patients", "patient_records", "candidates", "diagnoses", "derived_facts", "motifs",
                "relations", "mappings", "references", "report")


class MotifSet:
    """The result of one run: the patients' motifs, candidates and report, with the export in one place."""

    def __init__(self, run: ConstructRun, *, sources: ConstructSources | None = None,
                 patient_filter: Sequence[str] | None = None) -> None:
        self.run = run
        self._kg = sources.kg.snapshot if sources is not None and sources.kg is not None else None
        self._filter = patient_filter

    @property
    def patients(self) -> tuple[str, ...]:
        """Every processed patient id, including patients without a motif."""
        return tuple(p.patient_id for p in self.run.patients)

    def patient(self, patient_id: str) -> PatientRun:
        """The whole result of one patient: graph summary, candidates, diagnoses, relations, motifs."""
        for p in self.run.patients:
            if p.patient_id == patient_id:
                return p
        raise KeyError(f"patient {patient_id!r} was not part of this run")

    def motifs(self, patient: str | None = None) -> Iterator[PatientMotif]:
        """Every motif (of one patient, or of all) in a deterministic order. A motif holds its anchor disease, the
        recorded attributes matched to it, the edges with their knowledge provenance and the disease links."""
        for p in (self.run.patients if patient is None else (self.patient(patient),)):
            yield from p.motifs

    def candidates(self, patient: str | None = None, status: str | None = None) -> Iterator[Candidate]:
        """Recorded diseases (anchors) with their coverage status (``matched`` / ``unmatched``)."""
        for p in (self.run.patients if patient is None else (self.patient(patient),)):
            for c in p.candidates:
                if status is None or c.status == status:
                    yield c

    @property
    def report(self) -> dict:
        """Coverage counts of the run (every count names its unit)."""
        return self.run.report

    def summary(self) -> dict:
        """The few headline counts the CLI prints."""
        return construct_summary(self.run)

    def documents(self) -> dict[str, Any]:
        """The run as plain JSON-ready sections (``motifs``, ``relations``, ... ``report``), the
        content of the files ``semgen construct`` writes and of the HTTP API result."""
        return construct_documents(self.run, self._header())

    def write(self, out_dir: str | Path) -> dict[str, Path]:
        """Write the run files all-or-nothing into a new or empty directory; returns file name -> path."""
        return write_construct_run(self.run, self._header(), Path(out_dir))

    def _header(self) -> dict:
        return construct_header(self.run, patient_filter=self._filter, kg=self._kg)


def find_motifs(*, fhir_coded: str | Path | None = None,
                optimuskg: str | Path | None = None, umls_index: str | Path | None = None,
                rf2: str | Path | None = None, patients: Sequence[str] | None = None,
                settings: Settings | None = None) -> MotifSet:
    """Run the four-stage pipeline and return the motifs.

    ``fhir_coded`` is required (here or ``SEMGEN_FHIR_CODED_DIR``): the HDS coded build, a directory or ``.zip``. The other
    sources are optional; an unconfigured source makes its relations *unavailable* and says so in the run
    (``MotifSet.run.sources``), never "no relation". ``patients`` selects patient ids (default: every bundle).
"""
    s = settings or Settings.from_env()
    sources = open_sources(
        fhir_coded=fhir_coded or s.fhir_coded_dir,
        optimuskg=optimuskg or s.optimuskg_dir, umls_index=umls_index or s.umls_index_dir, rf2=rf2 or s.rf2_dir,
        cache_dir=s.cache_dir, mayo_db=s.mayo_db, mayo_test_map=s.mayo_test_map)
    run = run_construct(sources, patients)
    return MotifSet(run, sources=sources, patient_filter=patients)


def load_run(out_dir: str | Path) -> dict[str, Any]:
    """Read a run written by ``semgen construct`` / ``MotifSet.write`` back as plain sections: a list of dicts per
    ``.jsonl`` file (``motifs``, ``candidates``, ``relations`` ...), a dict for ``run_header`` and
    ``report``. Needs none of the knowledge sources."""
    root = Path(out_dir)
    out: dict[str, Any] = {}
    for stem in RUN_SECTIONS:
        jsonl, one = root / f"{stem}.jsonl", root / f"{stem}.json"
        if jsonl.is_file():
            out[stem] = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
        elif one.is_file():
            out[stem] = json.loads(one.read_text(encoding="utf-8"))
    if "motifs" not in out:
        raise FileNotFoundError(f"{root}: no motifs.jsonl (not a semgen run directory)")
    return out
