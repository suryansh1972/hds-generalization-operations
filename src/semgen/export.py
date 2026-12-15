"""Deterministic export of a pipeline run (no timestamps, no machine-specific paths), all-or-nothing.

Files: ``run_header.json`` (versions, policy, sources, input digests), ``patients.jsonl`` (patient graph summary,
candidate and bucketing counts), ``patient_records.jsonl`` (each patient's original record as stated, before any motif), ``candidates.jsonl`` (every recorded disease candidate with its qualification
status), ``diagnoses.jsonl`` (one assessment per recorded Condition), ``derived_facts.jsonl`` (every derived statement of the
coded build with its status and support), ``motifs.jsonl`` (complete patient-constrained
motifs: recorded and derived members, the disease concepts, supporting relations, knowledge rows between members,
relationships to concepts recorded outside the motif, and retention decisions),
``reduced_motifs.jsonl`` (the attribute-removal projection of each motif, with its recorded-context references and
relationships to recorded concepts),
``encounter_context.jsonl`` (each patient's recorded events by stay and encounter, once each; motifs and patterns refer
to it), ``context_patterns.jsonl`` (context-only disease patterns and unresolved clinical records), ``relations.jsonl`` (every typed relation
record with its status), ``mappings.jsonl`` (terminology resolutions), ``references.jsonl`` (unresolvable
references) and ``report.json`` (coverage counts). The run header records content hashes only, never local paths.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
from collections import Counter
from collections.abc import Iterable, Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from semgen.construction import MOTIF_DEFINITION_VERSION, PatientMotif
from semgen.knowledge import KnowledgeSnapshot
from semgen.pipeline import STAGES, ConstructRun
from semgen.retention import reduced_edges


def semgen_version() -> str:
    try:
        return version("semgen")
    except PackageNotFoundError:   # imported from a source tree without being installed
        return "0+unknown"


def _write(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def reduced_motif(m: PatientMotif) -> dict:
    """The attribute-removal projection of one motif: the members it keeps (each with the evidence transferred from
    removed members that it stands for) and its edges."""
    keep = set(m.reduced_member_ids)
    transferred: dict[str, list[dict]] = {}
    for x in m.members:
        if x.member_id not in keep and x.merged_into is not None:
            transferred.setdefault(x.merged_into, []).append(
                {"member_id": x.member_id, "label": x.label, "concept": x.concept, "prov": x.prov,
                 "reason": x.retention_reason, "supporting": list(x.supporting), "codes": list(x.codes),
                 "source_fact_ids": list(x.source_fact_ids),
                 "codings": list(x.codings), "longitudinal": list(x.longitudinal)})
    return {"motif_id": m.motif_id, "patient_id": m.patient_id, "disease_key": m.disease_key,
            "disease_label": m.disease_label, "diseases": list(m.diseases), "dependencies": list(m.dependencies),
            "reduced_qualifies": m.reduced_qualifies,
            "recorded_context": m.recorded_context,
            "relationships_to_recorded_concepts": list(m.relationships_to_recorded_concepts),
            "removed_member_ids": sorted(x.member_id for x in m.members if x.member_id not in keep),
            "members": [{**x.model_dump(mode="json"), "transferred_evidence": transferred.get(x.member_id, [])}
                        for x in m.members if x.member_id in keep],
            "edges": reduced_edges(m)}


class OutputExistsError(Exception):
    """The construct output directory cannot be used or published: not new or empty, is the cwd, its parent is
    missing or not writable, or the final rename failed."""


def _jsonl(rows: Iterable[dict]) -> str:
    return "".join(json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False) + "\n"
                   for r in rows)


def _doc(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False) + "\n"


def construct_header(run: ConstructRun, *, patient_filter: Sequence[str] | None, kg: KnowledgeSnapshot | None = None,
                     reviews_sha256: str | None = None) -> dict:
    """Provenance of a construct run: versions, policy, sources and input digests (content hashes only)."""
    inputs = sorted((p.patient_id, p.source_sha256) for p in run.patients)
    digest = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    try:
        polars_version = version("polars")
    except PackageNotFoundError:
        polars_version = None
    return {
        "semgen_version": semgen_version(), "polars_version": polars_version, "stages": list(STAGES),
        "motif_definition_version": MOTIF_DEFINITION_VERSION, "policy_version": run.policy_version,
        "policy_sha256": run.policy_sha256, "sources": run.sources, "coded_build": run.coded_build,
        "optimuskg": kg.model_dump(mode="json") if kg is not None else None,
        "input_digest": digest, "patients": len(run.patients),
        "patient_filter": sorted(patient_filter) if patient_filter else None,
        "retention_reviews_sha256": reviews_sha256,
        "claim": ("research candidates built from the patient's recorded and derived clinical concepts; terminology "
                  "and external knowledge only relate recorded concepts and never add a node; not clinically "
                  "validated"),
    }


def check_output_dir(out_dir: Path) -> None:
    """``OutputExistsError`` unless ``out_dir`` is new or an empty directory whose parent exists and is writable, and
    not the cwd (an ancestor of the cwd is never empty)."""
    out_dir = Path(out_dir)
    if out_dir.resolve() == Path.cwd().resolve():
        raise OutputExistsError(f"{out_dir} is the current directory")
    if not out_dir.parent.is_dir():
        raise OutputExistsError(f"parent directory of {out_dir} does not exist")
    if not os.access(out_dir.parent, os.W_OK):
        raise OutputExistsError(f"parent directory of {out_dir} is not writable")
    if out_dir.is_symlink() or (out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir()))):
        raise OutputExistsError(f"{out_dir} exists and is not an empty directory")


def construct_documents(run: ConstructRun, header: dict) -> dict[str, list[dict] | dict]:
    """The run's sections by file stem: a list of rows per ``.jsonl`` file, a dict per ``.json`` file."""
    ps = run.patients
    dump = lambda x: x.model_dump(mode="json")  # noqa: E731
    return {
        "run_header": header,
        "patients": [{"patient_id": p.patient_id, "source_sha256": p.source_sha256, "graph": p.graph,
                      "motifs": len(p.motifs), "candidates": len(p.candidates),
                      "candidates_by_status": dict(sorted(Counter(c.status for c in p.candidates).items())),
                      "diagnosis_facts": len(p.diagnoses), "unresolved": len(p.unresolved),
                      "observations_by_bucket_status": p.bucket_status, "buckets": p.bucket_counts} for p in ps],
        "patient_records": [p.record for p in ps if p.record],
        "encounter_context": [p.context for p in ps if p.context],
        "context_patterns": [x for p in ps for x in p.patterns],
        "candidates": [dump(c) for p in ps for c in p.candidates],
        "diagnoses": [dump(d) for p in ps for d in p.diagnoses],
        "derived_facts": [dump(d) for p in ps for d in p.derived],
        "motifs": [dump(m) for p in ps for m in p.motifs],
        "reduced_motifs": [reduced_motif(m) for p in ps for m in p.motifs],
        "relations": [dump(r) for p in ps for r in p.relations],
        "mappings": [{"patient_id": p.patient_id, **dump(m)} for p in ps for m in p.mappings],
        "references": [{"patient_id": p.patient_id, "reference": ref, "field": fld, "detail": det}
                       for p in ps for ref, fld, det in p.unresolved],
        "report": run.report,
    }


def construct_summary(run: ConstructRun) -> dict:
    r = run.report
    st = r["candidates_by_status"]
    return {"patients": r["patients"], "candidates": r["candidates"], "motifs": r["motifs"],
            "multi_disease_motifs": r["multi_disease_motifs"],
            "patients_with_motifs": r["patients_with_motifs"], "contextual_only": st.get("contextual_only", 0),
            "isolated": st.get("isolated", 0), "unrecorded_kg_nodes": r["unrecorded_kg_nodes_in_motifs"],
            "knowledge_rows_between_members": r["knowledge_rows_between_members"]}


def write_construct_run(run: ConstructRun, header: dict, out_dir: Path) -> dict[str, Path]:
    """Write the construct files all-or-nothing: into a sibling temp directory renamed onto ``out_dir``, which must not
    exist or be an empty directory (its parent must exist). Returns file name -> final path."""
    out_dir = Path(out_dir)
    check_output_dir(out_dir)
    files = {f"{stem}.json{'l' if isinstance(doc, list) else ''}": _jsonl(doc) if isinstance(doc, list) else _doc(doc)
             for stem, doc in construct_documents(run, header).items()}
    tmp = out_dir.parent / f".semgen-construct-{secrets.token_hex(8)}"
    os.mkdir(tmp)
    try:
        for name, text in files.items():
            _write(tmp / name, text)
        try:   # POSIX rename(2) atomically replaces an empty directory; on failure out_dir is untouched
            os.rename(tmp, out_dir)
        except OSError as e:   # e.g. ENOTEMPTY (out_dir gained content after the check), EXDEV, EACCES
            raise OutputExistsError(f"{out_dir}: cannot publish the run ({e})") from e
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return {name: out_dir / name for name in files}
