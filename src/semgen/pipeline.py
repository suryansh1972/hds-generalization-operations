"""The one production pipeline: MIMIC FHIR to knowledge-enriched patient motifs, then attribute removal. The CLI
(``semgen construct``) and the API (``POST /v1/construct``) both call ``run_construct``.

Per patient, in this order (``STAGES``):

1. ``fhir.load_record``             longitudinal patient graph from the HDS coded build (bundles and derived facts)
2. ``bucketing.bucket``             normative bucketing of every numeric Observation (inside ``identify``)
3. ``terminology``                  condition classes, disease / phenotype / ingredient reconciliation
4. ``identification.identify``      typed relations per recorded disease; candidate status
                                    (qualified / contextual_only / isolated)
5. ``construction.construct``       one patient-grounded core per qualified candidate, enriched with one hop of typed
                                    OptimusKG context; then ``encounter_context.attach``: the recorded context of the
                                    diagnoses' encounters (references, never members), the context-only disease
                                    patterns and the unresolved clinical records
6. ``retention.assess``             attribute removal: retention decision per attribute and the reduced projection

Then ``report.summary`` over all patients. Patients are processed one at a time; nothing is ranked or filtered. An
unavailable source makes the dependent relations or enrichment unavailable and is recorded in the run (``sources``);
it is never read as "no relation".
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from semgen.concept_model import ConceptModel, load_concept_model
from semgen.construction import ConstructionError, PatientMotif, construct
from semgen.encounter_context import attach
from semgen.fhir import CodedBuild, Fact, FhirError, load_record
from semgen.identification import Candidate, IdentificationResult, identify
from semgen.knowledge import OptimusKG
from semgen.model import Subject
from semgen.record_view import record_summary
from semgen.refrange import MayoSource, open_mayo
from semgen.relations import Anchor, Sources
from semgen.report import summary
from semgen.retention import MotifFacts, RetentionReview, assess
from semgen.snomed import Hierarchy, load_rf2
from semgen.terminology import MotifPolicy, Terminology, load_policy
from semgen.umls import UmlsIndex

STAGES = ("patient_graph", "normative_bucketing", "terminology_reconciliation", "motif_identification",
          "enriched_motif_construction", "attribute_removal")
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
                "R1_phenotype": self.kg is not None,
                "R2_indication": self.kg is not None and self.umls is not None,
                "R3_medrt": self.umls is not None,
                "R4_snomed_disease_disease": self.concept_model is not None,
                "R5_snomed_has_focus": self.concept_model is not None and self.hierarchy is not None,
                "R6_snomed_measurement": self.concept_model is not None and self.hierarchy is not None},
            "enrichment_available": self.kg is not None,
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
    record: dict = field(default_factory=dict)           # the original record as stated (``semgen.record_view``)
    context: dict = field(default_factory=dict)          # the recorded events by stay and encounter, once each
    patterns: tuple = ()                                 # context-only disease patterns and unresolved records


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


def _retention_facts(motifs: Sequence[PatientMotif], ident: IdentificationResult,
                     t: Terminology) -> dict[str, MotifFacts]:
    """Per motif, what attribute removal reads: relation frequencies and definitional relations, the recorded
    diseases' own concepts, and which context concepts are verifiably broader than a retained one."""
    freq = {r.relation_id: r.frequency for r in ident.relations}
    definitional = frozenset(r.relation_id for r in ident.relations if r.definitional)
    anchors = {a.key: a for a in ident.anchors}
    out = {}
    for m in motifs:
        keys = [d["key"] for d in m.diseases]
        out[m.motif_id] = MotifFacts(freq, definitional, frozenset().union(*(anchors[k].record_cuis for k in keys)),
                                     _broader_context(m, [anchors[k] for k in keys], t))
    return out


def _broader_context(m: PatientMotif, group: list[Anchor], t: Terminology) -> dict[str, str]:
    """Context member -> the more specific member it is redundant with, only when it connects at most one
    patient-grounded member (knowledge that links several members is kept). Phenotypes: HPO ancestor of a retained
    phenotype of the motif. Parent diseases: the KG parent whose concept SNOMED CT also states as an ancestor of a
    recorded disease of the motif (both hierarchies agree); the stand-in is that disease."""
    if t.kg is None:
        return {}
    grounded = {x.member_id for x in m.members if x.role in ("attribute", "disease_concept")}
    links: dict[str, set[str]] = defaultdict(set)
    for e in m.edges:
        for one, other in ((e.source, e.target), (e.target, e.source)):
            if other in grounded:
                links[one].add(other)
    out: dict[str, str] = {}
    phenotypes: dict[str, str] = {}      # HPO id -> member id, patient-grounded first
    for x in sorted(m.members, key=lambda x: (x.role != "attribute", x.member_id)):
        if x.concept and x.concept.startswith("HP_") and (x.role == "attribute" or
                                                          (x.role == "context_concept" and x.kind == "phenotype")):
            phenotypes.setdefault(x.concept, x.member_id)
    context = {x.concept: x.member_id for x in m.members
               if x.role == "context_concept" and x.kind == "phenotype" and x.concept}
    for specific, member_id in sorted(phenotypes.items()):
        for broader in t.kg.phenotype_ancestors(specific):
            if broader in context and context[broader] != member_id and len(links[context[broader]]) < 2:
                out.setdefault(context[broader], member_id)
    if t.h is not None and t.umls is not None:
        diseases = {x.disease_key: x.member_id for x in m.members if x.role == "disease_concept"}
        for da in group:
            ancestors = frozenset().union(*(t.h.ancestors(c) for c in da.snomed)) if da.snomed else frozenset()
            for x in m.members:
                if x.role == "context_concept" and x.kind == "disease" and len(links[x.member_id]) < 2:
                    codes = {c for cui in x.context.get("umls_cuis", ()) for c in t.umls.snomed_codes(cui)}
                    if codes & ancestors:
                        out.setdefault(x.member_id, diseases[da.key])
    return out


def _graph_summary(record) -> dict:
    kinds: dict[str, int] = {}
    for f in record.facts:
        kinds[f.kind] = kinds.get(f.kind, 0) + 1
    times = sorted(t for f in record.facts if (t := f.time))
    return {"facts_by_kind": dict(sorted(kinds.items())), "encounters": len(record.encounters),
            "stays": len({e.stay_id for e in record.encounters.values()}),
            "first_time": times[0] if times else None, "last_time": times[-1] if times else None}


def run_construct(sources: ConstructSources, patients: Sequence[str] | None = None,
                  reviews: dict[tuple[str, str], RetentionReview] | None = None) -> ConstructRun:
    """Every selected patient (default: every raw bundle) through every stage. Unknown ids raise ``FhirError``."""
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
    for pid in selected:
        record = load_record(build, pid)                                                      # stage 1
        _prepare_umls(terms, record.facts)
        ident = identify(record, terms, src, mayo=sources.mayo, subject=Subject(sex=record.gender))   # stages 2-4
        try:
            motifs = construct(ident, terms, policy_version=sources.policy.version, kg_version=kg_version)  # 5
        except ConstructionError as e:
            raise ConstructRunError(str(e)) from e
        motifs, context, patterns = attach(motifs, ident, terms)                                     # 5 (context)
        facts_by_key = _retention_facts(motifs, ident, terms)
        motifs = tuple(assess(m, facts_by_key[m.motif_id], sources.policy, reviews) for m in motifs)   # stage 6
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
                               dict(sorted(checks.items())), record_summary(record), context, tuple(patterns)))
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
