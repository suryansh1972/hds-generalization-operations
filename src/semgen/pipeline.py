"""The one production pipeline: MIMIC FHIR to disease-centred patient motifs. The CLI (``semgen construct``) and the
API (``POST /v1/construct``) both call ``run_construct``.

Per patient, in this order (``STAGES``):

1. ``patient_graph_preparation``    ``fhir.load_record`` (longitudinal patient graph from the HDS coded build) and
                                    ``bucketing.bucket`` (normative bucketing of every numeric Observation: below /
                                    within / above its reference interval; numerical only)
2. ``concept_resolution``           ``terminology``: condition classes; disease / phenotype / ingredient reconciliation
                                    (only an exact or equivalent mapping identifies a concept with a knowledge node)
3. ``motif_identification``         ``identification.identify``: relationship matching of every recorded disease with
                                    the patient's other recorded attributes through the eligible knowledge relationships
4. ``motif_construction``           ``construction.construct``: one connected subgraph per matched anchor

Then ``report.summary`` over all patients. Patients are processed one at a time; nothing is ranked, filtered, grouped,
enriched or reduced. An unavailable source makes the dependent relations unavailable and is recorded in the run
(``sources``); it is never read as "no relation".
"""
from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from semgen.bucketing.refrange import MayoSource, open_mayo
from semgen.construction.construct import ConstructionError, PatientMotif, construct
from semgen.identification.identify import Candidate, identify
from semgen.identification.relations import Sources
from semgen.ingestion.fhir import CodedBuild, Fact, FhirError, load_record
from semgen.ingestion.record_view import record_summary
from semgen.knowledge.optimuskg import OptimusKG
from semgen.model import Subject
from semgen.reporting.report import summary
from semgen.reporting.trace import LOG, StageClock, trace_patient
from semgen.terminology.concept_model import ConceptModel, load_concept_model
from semgen.terminology.reconciliation import MotifPolicy, Terminology, load_policy
from semgen.terminology.snomed import Hierarchy, load_rf2
from semgen.terminology.umls import UmlsIndex

STAGES = ("patient_graph_preparation", "concept_resolution", "motif_identification", "motif_construction")
SNOMED = "http://snomed.info/sct"


class ConstructRunError(Exception):
    """An internal invariant of the pipeline failed."""


@dataclass(frozen=True)
class ConstructSources:
    fhir_coded: Path                       # the HDS coded build (directory or .zip): the only patient data input
    kg: OptimusKG | None = None
    umls: UmlsIndex | None = None
    hierarchy: Hierarchy | None = None
    concept_model: ConceptModel | None = None
    mayo: MayoSource | None = None
    policy: MotifPolicy = field(default_factory=load_policy)

    def describe(self) -> dict:
        return {
            "fhir_coded": "configured",
            "optimuskg": self.kg.digest if self.kg else "not_configured",
            "umls_index": self.umls.digest if self.umls else "not_configured",
            "snomed": f"{self.hierarchy.edition}/{self.hierarchy.release}" if self.hierarchy else "not_configured",
            "snomed_concept_model": "loaded" if self.concept_model else "not_configured",
            "mayo": ({"sha256": self.mayo.sha256, "test_map_sha256": self.mayo.test_map_sha256} if self.mayo
                     else "not_configured"),
            "relations_available": {
                "disease_phenotype_optimuskg": self.kg is not None,
                "disease_medication_optimuskg_indication": self.kg is not None,
                "disease_medication_medrt": self.umls is not None,
                "disease_measurement_snomed": self.concept_model is not None and self.hierarchy is not None,
                "disease_procedure_snomed_has_focus": self.concept_model is not None and self.hierarchy is not None,
                "disease_disease_references": self.concept_model is not None or self.kg is not None},
        }


@dataclass(frozen=True)
class PatientRun:
    """What a run keeps of one patient (the record's facts are released after the patient is processed)."""

    patient_id: str
    source_sha256: dict
    graph: dict                          # the longitudinal patient graph, summarised (facts by kind, stays, span)
    candidates: tuple[Candidate, ...]
    diagnoses: tuple
    relations: tuple
    mappings: tuple
    motifs: tuple[PatientMotif, ...]
    unresolved: tuple[tuple[str, str, str], ...]
    bucket_status: dict
    bucket_counts: dict
    derived: tuple = ()                  # every derived statement of the patient with its status and support
    finding_checks: dict = field(default_factory=dict)   # HDS finding agreement with the normative bucket -> count
    record: dict = field(default_factory=dict)           # the original record as stated (``semgen.ingestion.record_view``)


@dataclass(frozen=True)
class ConstructRun:
    patients: tuple[PatientRun, ...]
    sources: dict
    coded_build: dict | None
    policy_version: str
    policy_sha256: str
    report: dict


def _prepare_umls(t: Terminology, facts: Sequence[Fact]) -> None:
    if t.umls is None:
        return
    codes: set[tuple[str, str]] = set()
    nodes: set[str] = set()
    for f in facts:
        codes.update(t.record_codes(f))
        for a in f.added:
            if a.system == SNOMED:
                codes.add(("SNOMEDCT_US", a.code))
            nodes.update(a.stage1_ids)
    cuis: set[str] = set()
    if t.kg is not None:
        for n in nodes:
            if (node := t.kg.node(n)) is not None:
                cuis.update(node.umls_cuis)
                cuis.update(c for db in node.drugbank_ids for c in t.umls.cuis("DRUGBANK", db))
                if n.startswith("HP_"):
                    codes.add(("HPO", n.replace("_", ":")))
    t.umls.prepare(codes, cuis)


def _log_sources(sources: ConstructSources) -> None:
    """INFO: which knowledge sources the run has; WARNING for each one that is unavailable (its relations are then
    unavailable, never read as "no relation")."""
    d = sources.describe()
    for key in ("optimuskg", "umls_index", "snomed", "snomed_concept_model"):
        if d[key] == "not_configured":
            LOG.warning("source %s is not configured: the relations that need it are unavailable", key)
    if d["mayo"] == "not_configured":   # optional and normally off: bucketing then blocks `reference_source_unavailable`
        LOG.info("source mayo is not configured: observations without their own reference range are not bucketed")
    LOG.info("run started at %s: sources=%s", time.strftime("%Y-%m-%dT%H:%M:%S"),
             {k: ("configured" if v != "not_configured" else v) for k, v in d.items() if k != "relations_available"})


def _graph_summary(record) -> dict:
    kinds: dict[str, int] = {}
    for f in record.facts:
        kinds[f.kind] = kinds.get(f.kind, 0) + 1
    times = sorted(t for f in record.facts if (t := f.time))
    return {"facts_by_kind": dict(sorted(kinds.items())), "encounters": len(record.encounters),
            "stays": len({e.stay_id for e in record.encounters.values()}),
            "first_time": times[0] if times else None, "last_time": times[-1] if times else None}


def run_construct(sources: ConstructSources, patients: Sequence[str] | None = None,
                  trace: Sequence[str] | None = None) -> ConstructRun:
    """Every selected patient (default: every raw bundle) through every stage. Unknown ids raise ``FhirError``.
    ``trace`` names the patients whose per-disease trace is logged at DEBUG (``semgen.reporting.trace``; none: all)."""
    build = CodedBuild(sources.fhir_coded)
    available = build.patient_ids()
    selected = list(patients) if patients is not None else available
    if missing := sorted(set(selected) - set(available)):
        raise FhirError(f"patient(s) without a bundle in the coded build: {missing}")
    if len(set(selected)) != len(selected):
        raise FhirError("duplicate patient ids in the selection")
    coded = build.verify()
    terms = Terminology(sources.policy, sources.kg, sources.umls, sources.hierarchy, sources.concept_model)
    src = Sources(sources.policy, sources.kg, sources.umls, sources.hierarchy, sources.concept_model)
    kg_version = sources.kg.digest if sources.kg else None
    runs = []
    clock = StageClock()
    _log_sources(sources)
    for pid in selected:
        with clock.stage("patient_graph_preparation"):
            record = load_record(build, pid)                                                  # stage 1
        clock.count("patient_graph_preparation", inputs=1, outputs=len(record.facts))
        with clock.stage("concept_resolution..motif_identification"):
            _prepare_umls(terms, record.facts)
            ident = identify(record, terms, src, mayo=sources.mayo, subject=Subject(sex=record.gender))   # stages 1-3
        clock.count("concept_resolution..motif_identification", inputs=len(record.facts),
                    outputs=len(ident.candidates))
        with clock.stage("motif_construction"):
            try:
                motifs = construct(ident, terms, policy_version=sources.policy.version, kg_version=kg_version)  # 4
            except ConstructionError as e:
                raise ConstructRunError(str(e)) from e
        clock.count("motif_construction", inputs=len(ident.matched), outputs=len(motifs))
        if record.unresolved:
            LOG.warning("%d clinical record(s) of a patient could not be resolved (see unresolved_records in the "
                        "report; -vv --trace-patient ID names them)", len(record.unresolved))
        trace_patient(pid, record, ident, motifs, trace)
        status: dict[str, int] = {}
        counts: dict[str, int] = {}
        for b in ident.buckets.values():
            status[b.status] = status.get(b.status, 0) + 1
            k = b.bucket or f"{b.status}:{b.blocked_reason}"
            counts[k] = counts.get(k, 0) + 1
        checks: dict[str, int] = {}
        for v in ident.finding_checks.values():
            checks[v] = checks.get(v, 0) + 1
        runs.append(PatientRun(pid, dict(record.source_sha256), _graph_summary(record), ident.candidates,
                               ident.diagnoses, ident.relations, ident.mappings, motifs, record.unresolved,
                               dict(sorted(status.items())), dict(sorted(counts.items())), ident.derived,
                               dict(sorted(checks.items())), record_summary(record)))
    clock.log(len(runs))
    return ConstructRun(patients=tuple(runs), sources=sources.describe(), coded_build=coded,
                        policy_version=sources.policy.version, policy_sha256=sources.policy.sha256,
                        report=summary(runs))


def open_sources(*, fhir_coded: str | Path | None, optimuskg: str | Path | None = None,
                 umls_index: str | Path | None = None, rf2: str | Path | None = None,
                 cache_dir: str | Path | None = None, mayo_db: str | Path | None = None,
                 mayo_test_map: str | Path | None = None, hierarchy: Hierarchy | None = None,
                 concept_model: ConceptModel | None = None, policy: MotifPolicy | None = None) -> ConstructSources:
    """The sources of a run from explicit locations (the CLI and the API resolve them from flags / settings).
    ``fhir_coded`` (the HDS coded build, directory or .zip) is required. A SNOMED CT release ``rf2`` loads the hierarchy
    and concept model unless they are given already loaded."""
    if fhir_coded is None:
        raise FhirError("no coded FHIR build configured (--fhir-coded or SEMGEN_FHIR_CODED_DIR)")
    coded = Path(fhir_coded)
    CodedBuild(coded)                                   # fails now, not after the knowledge sources are loaded
    if rf2 is not None:
        hierarchy = hierarchy or load_rf2(rf2, cache_dir)
        concept_model = concept_model or load_concept_model(rf2, cache_dir)
    return ConstructSources(
        fhir_coded=coded,
        kg=OptimusKG.open(Path(optimuskg).resolve()) if optimuskg is not None else None,
        umls=UmlsIndex(umls_index) if umls_index is not None else None,
        hierarchy=hierarchy, concept_model=concept_model,
        mayo=open_mayo(mayo_db, mayo_test_map) if mayo_db is not None else None,   # explicit: no environment read
        policy=policy or load_policy())
