"""A synthetic world for the motif pipeline: a coded FHIR build, an OptimusKG release, a UMLS index and a SNOMED
CT hierarchy with concept-model attributes. Every identifier is invented; nothing here is clinical data.

Patient ``SYN-1`` (stays E1 <- E1b (partOf E1), E3; plus facts without encounter):

=====  ======  ========================================================  =================================================
fact   stay    record / HDS reading                                       expected
=====  ======  ========================================================  =================================================
c1     E1      ICD-10-CM E11.9, HDS SNOMED T2DM + MONDO_T2DM              anchor KG:MONDO_T2DM (exact: node xref E11.9)
c2     E3      ICD-10-CM E11.9 again                                      same anchor (grouping across stays)
c3     E1b     ICD-10-CM E10.9, HDS MONDO_T1DM                            anchor KG:MONDO_T1DM (exact: node xref E10.9)
c4     E1      ICD-10-CM R50.9 (T184), HDS HP_FEVER                       symptom; the T2DM row for it is negated
c5     E3      ICD-10-CM N18.9 + raw SNOMED CKD, no HDS node              record anchor; disease link with c6
c6     E1      raw SNOMED "anaemia due to CKD"                            record anchor; R4 due_to -> CKD
c6b    E3      the same anaemia again                                     same anchor; one CKD attribute, 2 occurrences
c7     E1      ICD-10-CM R99, HDS OBA_1                                   OBA node: not a disease -> record anchor
o1     E3      glucose 250 (70-100), finding HP_HYPERGLY                  R1: T1DM exact, T2DM HPO descendant
o2     E1      glucose 90 (70-100)                                        within range: no phenotype
o4     E3      glucose 260 (70-100), finding HP_COURSE                    a DIS-PHE row with aspect C only: unmatched
o3     none    glucose 300 (70-100), finding HP_HYPERGLY                  no_stay_context
m1,m2  E1, E3  RxNorm metformin, HDS SNOMED substance + CHEMBL_MET        R2 DrugCentral T2DM, R3 MED-RT T2DM
p1     E1      raw SNOMED procedure focused on T2DM                       R5 exact
p2     E3      raw SNOMED procedure focused on diabetes (ancestor)        R5 disease_descendant_of_focus
=====  ======  ========================================================  =================================================

``SYN-2``: one ICD-10-CM disease without any relation (zero motifs). ``SYN-3``: a dangling encounter reference and a
resource of another subject (reported, not facts). ``SYN-4``: T2DM, metformin and a low glucose whose HP_DRUGONLY
reading is related only to the drug (DRG-PHE: never a member); diabetes (parent of T2DM in the KG and in SNOMED CT: a
disease link, no attributes, no motif); asthma, mapped only to a broader node (kg_broader: not an identity, so the
node's phenotype and indication rows are never matched).
"""
from __future__ import annotations

import copy
import gzip
import hashlib
import json
from pathlib import Path

import polars as pl

from semgen.terminology.concept_model import ConceptModel
from semgen.terminology.snomed import Hierarchy
from semgen.terminology.umls import INDEX_VERSION
from tests.support.optimuskg import context_edge, disease_gene_row, write_release

ICD10, ICD9, SCT = "http://hl7.org/fhir/sid/icd-10-cm", "http://hl7.org/fhir/sid/icd-9-cm", "http://snomed.info/sct"
LOINC, RXN, HPO = "http://loinc.org", "http://www.nlm.nih.gov/research/umls/rxnorm", "http://purl.obolibrary.org/obo/hp.owl"
CHEMBL = "https://www.ebi.ac.uk/chembl"
LOCAL = "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-d-labitems"

# SNOMED CT (synthetic ids)
ROOT, FIND, DISEASE, DM, T2DM, T1DM, KIDNEY, CKD, ANEMIA, ANEMIA_CKD = (
    "1000", "1001", "1002", "1003", "1004", "1005", "1006", "1007", "1008", "1009")
PROC, PROC_T2DM, PROC_DM, SUBST, MET, DRUG_A, DRUG_B = "1100", "1101", "1102", "1200", "1201", "1202", "1203"
PROC_ANEMIA = "1103"
ASSOC_A, AFTER_A = "1010", "1011"
ASTHMA, MIGRAINE = "1012", "1013"     # A2: the record's ICD and SNOMED CT codes are filed under different concepts
DUE_TO, HAS_FOCUS = "42752001", "363702006"
ASSOC_WITH, AFTER = "47429007", "255234002"


def hierarchy() -> Hierarchy:
    isa = {FIND: {ROOT}, DISEASE: {FIND}, DM: {DISEASE}, T2DM: {DM}, T1DM: {DM}, KIDNEY: {DISEASE}, CKD: {KIDNEY},
           ANEMIA: {DISEASE}, ANEMIA_CKD: {ANEMIA}, ASTHMA: {DISEASE}, MIGRAINE: {DISEASE}, ASSOC_A: {DISEASE}, AFTER_A: {DISEASE}, PROC: {ROOT}, PROC_T2DM: {PROC}, PROC_DM: {PROC}, PROC_ANEMIA: {PROC}, SUBST: {ROOT},
           MET: {SUBST}, DRUG_A: {SUBST}, DRUG_B: {SUBST}, ROOT: set()}
    fsn = {ROOT: "Root (root)", FIND: "Finding (finding)", DISEASE: "Disease (disorder)", DM: "Diabetes (disorder)",
           T2DM: "Type 2 diabetes (disorder)", T1DM: "Type 1 diabetes (disorder)", KIDNEY: "Kidney disease (disorder)",
           CKD: "Chronic kidney disease (disorder)", ANEMIA: "Anaemia (disorder)",
           ANEMIA_CKD: "Anaemia due to chronic kidney disease (disorder)", ASTHMA: "Asthma (disorder)",
           MIGRAINE: "Migraine (disorder)",
           ASSOC_A: "Condition associated with CKD (disorder)", AFTER_A: "Condition after CKD (disorder)", PROC: "Procedure (procedure)",
           PROC_T2DM: "T2DM education (procedure)", PROC_DM: "Diabetes review (procedure)", PROC_ANEMIA: "Anaemia work-up (procedure)",
           SUBST: "Substance (substance)", MET: "Metformin (substance)", DRUG_A: "Drug A (substance)",
           DRUG_B: "Drug B (substance)"}
    return Hierarchy.from_maps(isa, fsn, frozenset(fsn), "TEST", "TEST")


def concept_model() -> ConceptModel:
    return ConceptModel(None, {ANEMIA_CKD: ((DUE_TO, CKD, "1"),), PROC_T2DM: ((HAS_FOCUS, T2DM, "1"),),
                               PROC_DM: ((HAS_FOCUS, DM, "1"),),
                               PROC_ANEMIA: ((HAS_FOCUS, ANEMIA_CKD, "1"),),
                               ASSOC_A: ((ASSOC_WITH, CKD, "1"),), AFTER_A: ((AFTER, CKD, "1"),)}, {"source": "synthetic"})


# --- UMLS index ------------------------------------------------------------------------------------------------------
C_T2DM, C_T1DM_NOC, C_T1DM, C_FEVER, C_CKD, C_ANEMIA_CKD, C_MET, C_R99, C_ABN = (
    "C0000001", "C0000010", "C0000011", "C0000040", "C0000020", "C0000030", "C0000100", "C0000050", "C0000060")
# independent resolution: I10 -> one concept -> exactly one KG disease node (no HDS proposal needed); E78.5 -> one
# concept whose KG node is contradicted by another node's ICD cross-reference (the unspecified -> familial trap)
C_HTN, C_HLD, C_DM = "C0000080", "C0000090", "C0000002"
C_ASTHMA_ICD, C_ASTHMA, C_MIGRAINE_ICD, C_MIGRAINE = "C0000410", "C0000411", "C0000412", "C0000413"


def write_umls(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    conso = [(C_T2DM, "ICD10CM", "E11.9"), (C_T2DM, "SNOMEDCT_US", T2DM), (C_T1DM_NOC, "ICD10CM", "E10.9"),
             (C_T1DM, "SNOMEDCT_US", T1DM), (C_FEVER, "ICD10CM", "R50.9"), (C_FEVER, "HPO", "HP:0000001"),
             (C_CKD, "ICD10CM", "N18.9"), (C_CKD, "SNOMEDCT_US", CKD), (C_ANEMIA_CKD, "SNOMEDCT_US", ANEMIA_CKD),
             (C_MET, "DRUGBANK", "DB00331"), (C_MET, "SNOMEDCT_US", MET), (C_R99, "ICD10CM", "R99"),
             (C_ABN, "HPO", "HP:0000003"), ("C0000070", "ICD10CM", "K00.0"),
             ("C0000200", "DRUGBANK", "DB00001"), ("C0000200", "SNOMEDCT_US", DRUG_A),
             ("C0000201", "DRUGBANK", "DB00002"), ("C0000201", "SNOMEDCT_US", DRUG_B),
             ("C0000300", "ICD10CM", "Z99.9"), ("C0000301", "ICD10CM", "Z99.9"),   # one code, two preferred concepts
             (C_HTN, "ICD10CM", "I10"), (C_HLD, "ICD10CM", "E78.5"), ("C0000095", "ICD10CM", "Q99.9"),
             (C_ASTHMA_ICD, "ICD10CM", "J45.909"), (C_ASTHMA, "SNOMEDCT_US", ASTHMA),
             (C_MIGRAINE_ICD, "ICD10CM", "G43.909"), (C_MIGRAINE, "SNOMEDCT_US", MIGRAINE), (C_DM, "ICD10CM", "E14.9"),
             ("C0000401", "HPO", "HP:DRUGONLY")]
    tty = {"DRUGBANK": "IN", "SNOMEDCT_US": "FN"}
    rows = [(c, s, k, tty.get(s, "PT"), "N") for c, s, k in conso]
    rows += [("C0000999", "ICD10CM", "E11.9", "ET", "N"),    # an entry term in another concept: never the code's meaning
             ("C0000998", "ICD10CM", "N18.9", "AB", "Y")]    # a suppressible abbreviation: never read
    pl.DataFrame(rows, schema=["cui", "sab", "code", "tty", "suppress"], orient="row").write_parquet(
        root / "conso.parquet")
    sty = [(C_T2DM, "T047"), (C_T1DM_NOC, "T047"), (C_T1DM, "T047"), (C_FEVER, "T184"), (C_CKD, "T047"),
           (C_ANEMIA_CKD, "T047"), (C_MET, "T121"), (C_R99, "T047"), (C_ABN, "T033"), ("C0000070", "T047"),
           (C_HTN, "T047"), (C_HLD, "T047"), (C_ASTHMA_ICD, "T047"), (C_ASTHMA, "T047"), (C_MIGRAINE_ICD, "T047"),
           (C_MIGRAINE, "T047"), (C_DM, "T047")]
    pl.DataFrame(sty, schema=["cui", "tui"], orient="row").write_parquet(root / "sty.parquet")
    rel = [(C_T1DM_NOC, C_T1DM, "PAR", "", "SNOMEDCT_US"),          # the KG node's concept is broader than E10.9
           (C_T2DM, C_MET, "RO", "may_treat", "MED-RT"),              # disease CUI1, drug CUI2 (the real orientation)
           (C_MET, C_CKD, "RO", "may_treat", "MED-RT"),               # wrong orientation: never read
           (C_T2DM, "C0000200", "RO", "may_prevent", "MED-RT"),       # may_prevent stays distinct
           (C_ASTHMA_ICD, C_ASTHMA, "PAR", "", "ICD10CM")]            # the SNOMED CT concept is broader than J45.909
    pl.DataFrame(rel, schema=["cui1", "cui2", "rel", "rela", "sab"], orient="row").write_parquet(root / "rel.parquet")
    pl.DataFrame([("T047", "T046"), ("T191", "T046")], schema=["tui", "parent"], orient="row").write_parquet(
        root / "srstre1.parquet")
    (root / "manifest.json").write_text(json.dumps({"index_version": INDEX_VERSION, "release": "TEST", "sabs": [],
                                                    "rows": {}}))
    return root


# --- OptimusKG -------------------------------------------------------------------------------------------------------
def dp(disease: str, phenotype: str, **props) -> dict:
    p = {"aspect": ["P"], "bio_curation": ["HPO:x"], "evidence_type": ["PCS"], "frequency": [], "modifiers": [],
         "onset": [], "qualifier_not": False, "references": ["OMIM:1"], "sexes": [],
         "sources": {"direct": ["OPEN_TARGETS"], "indirect": ["HPO"]},
         "relation_assertions": [{"source": "OPEN_TARGETS", "relation": "PHENOTYPE_PRESENT"}],
         "relation_conflict": False}
    p.update(props)
    return {"from": disease, "to": phenotype, "label": "DIS-PHE", "relation": "PHENOTYPE_PRESENT", "undirected": True,
            "properties": p}


def dd(drug: str, disease: str, assertions: list[tuple[str, str]], phase: float | None, refs: list[str],
       relation: str = "INDICATION") -> dict:
    return {"from": drug, "to": disease, "label": "DRG-DIS", "relation": relation, "undirected": True,
            "properties": {"sources": {"direct": sorted({s for s, _ in assertions}), "indirect": []},
                           "structure_id": "1", "drug_disease_id": "1", "reference_ids": refs,
                           "highest_clinical_trial_phase": phase,
                           "relation_assertions": [{"source": s, "relation": r} for s, r in assertions],
                           "relation_conflict": len({r for _, r in assertions}) > 1}}


def write_kg(root: Path) -> Path:
    return write_release(
        root,
        diseases=[{"id": "MONDO_T2DM", "xrefs": ["ICD10CM:E11.9", "UMLS:C0000001", "OMIM:1"],
                   "therapeutic_areas": ["EFO_0000589"]},
                  {"id": "MONDO_T1DM", "xrefs": ["ICD10CM:E10.9", "UMLS:C0000011", "OMIM:1"]},
                  {"id": "OBA_1", "xrefs": ["UMLS:C0000050"], "therapeutic_areas": ["EFO_0001444"]},
                  {"id": "MONDO_LONE", "xrefs": ["ICD10CM:K00.0"]},
                  {"id": "MONDO_DM", "xrefs": ["UMLS:C0000002"]},
                  {"id": "MONDO_HTN", "xrefs": ["UMLS:C0000080"]},
                  {"id": "MONDO_HLD", "xrefs": ["UMLS:C0000090"]},
                  {"id": "MONDO_FAMHLD", "xrefs": ["ICD10CM:E78.5", "OMIM:5"]},
                  {"id": "MONDO_GEN", "xrefs": ["UMLS:C0000095"]},
                  {"id": "MONDO_OTHER", "xrefs": ["ICD10CM:Q99.9"]},
                  {"id": "MONDO_ASTHMA", "xrefs": [f"UMLS:{C_ASTHMA}"]},
                  {"id": "MONDO_MIGRAINE", "xrefs": [f"UMLS:{C_MIGRAINE}"]},
                  # two nodes state the recorded anaemia-in-CKD concept: no single node can be accepted for the record
                  # (ambiguous), yet each is verifiably the same concept
                  {"id": "MONDO_ANAEMIA_A", "xrefs": [f"UMLS:{C_ANEMIA_CKD}"]},
                  {"id": "MONDO_ANAEMIA_B", "xrefs": [f"UMLS:{C_ANEMIA_CKD}"]}],
        phenotypes=[{"id": "HP_FEVER", "xrefs": ["UMLS:C0000040"], "version": "2025-05-06"},
                    {"id": "HP_HYPERGLY", "version": "2025-05-06"}, {"id": "HP_ABN", "version": "2025-05-06"},
                    {"id": "HP_OTHER", "version": "2025-05-06"}, {"id": "HP_COURSE", "version": "2025-05-06"},
                    {"id": "HP_DRUGONLY", "version": "2025-05-06"}],
        drugs=[{"id": "CHEMBL_MET", "source_ids": ["DB00331", "123"]}, {"id": "CHEMBL_A", "source_ids": ["DB00001"]},
               {"id": "CHEMBL_B", "source_ids": ["DB00002"]},
               {"id": "CHEMBL_Z", "source_ids": ["DB00077"]}],
        disease_phenotype=[dp("MONDO_T1DM", "HP_HYPERGLY", frequency=["HP:0040281"]),
                           dp("MONDO_T2DM", "HP_ABN"),                                   # cites OMIM:1, a record of T2DM: applicable
                           dp("MONDO_T2DM", "HP_FEVER", qualifier_not=True),
                           dp("MONDO_T2DM", "HP_OTHER", references=["OMIM:999"]),
                           dp("MONDO_T2DM", "HP_COURSE", aspect=["C"]),                  # clinical course, not a phenotype
                           dp("MONDO_ASTHMA", "HP_DRUGONLY"),                            # matched only through a broader node
                           dp("MONDO_OTHER", "HP_HYPERGLY", references=["PMID:2"]),
                           dp("MONDO_ANAEMIA_A", "HP_HYPERGLY", references=["PMID:3"]),     # a recorded disease, by concept
                           dp("MONDO_ANAEMIA_B", "HP_HYPERGLY", references=["PMID:4"], qualifier_not=True),      # a phenotype of the record that another disease has
                           # literature only (source_mapped): the curation unit cannot be verified, never membership
                           dp("MONDO_T2DM", "HP_HYPERGLY", references=["PMID:1"])],
        drug_disease=[dd("CHEMBL_MET", "MONDO_T2DM", [("DRUG_CENTRAL", "INDICATION")], None, []),
                      dd("CHEMBL_MET", "MONDO_OTHER", [("DRUG_CENTRAL", "INDICATION")], None, []),   # unrecorded disease
                      dd("CHEMBL_MET", "MONDO_T1DM", [("OPEN_TARGETS", "INDICATION")], 3.0, ["NCT1"]),
                      dd("CHEMBL_MET", "MONDO_ASTHMA", [("DRUG_CENTRAL", "INDICATION")], None, []),
                      # B is contraindicated for T2DM: a product that contains B has no supported match for T2DM
                      dd("CHEMBL_B", "MONDO_T2DM", [("DRUG_CENTRAL", "CONTRAINDICATION")], None, [],
                         relation="CONTRAINDICATION"),
                      # one combination product's label, cited for both of its ingredients
                      dd("CHEMBL_A", "MONDO_T1DM", [("OPEN_TARGETS", "INDICATION")], 4.0, ["label/2020/ab.pdf"]),
                      dd("CHEMBL_B", "MONDO_T1DM", [("OPEN_TARGETS", "INDICATION")], 4.0, ["label/2020/ab.pdf"])],
        phe_parents=[("HP_ABN", "HP_HYPERGLY")],
        context_edges=[context_edge("MONDO_DM", "MONDO_T2DM", "DIS-DIS", "PARENT"),
                       context_edge("CHEMBL_MET", "HP_DRUGONLY", "DRG-PHE", "INDICATION"),   # drug-phenotype: never membership
                       context_edge("MONDO_HLD", "MONDO_FAMHLD", "DIS-DIS", "PARENT"),
                       context_edge("MONDO_T2DM", "MONDO_T2DM_CHILD", "DIS-DIS", "PARENT"),   # child: not a disease node
                       context_edge("CHEMBL_MET", "GENE_C", "DRG-GEN", "TARGET",
                                    sources={"direct": ["DRUG_BANK"], "indirect": []},
                                    relation_assertions=[{"source": "DRUG_BANK", "relation": "TARGET"}],
                                    mechanisms_of_action=["synthetic mechanism"]),
                       context_edge("CHEMBL_MET", "GENE_A", "DRG-GEN", "INHIBITOR",
                                    sources={"direct": ["OPEN_TARGETS"], "indirect": []}),
                       context_edge("CHEMBL_MET", "GENE_E", "DRG-GEN", "ENZYME",
                                    sources={"direct": ["DRUG_BANK"], "indirect": []}),
                       context_edge("HP_HYPERGLY", "GENE_P", "PHE-GEN", "ASSOCIATED_WITH",
                                    sources={"direct": ["OPEN_TARGETS"], "indirect": []}),
                       context_edge("CHEMBL_MET", "HP_FEVER", "DRG-PHE", "ADVERSE_DRUG_REACTION",
                                    sources={"direct": ["SIDER"], "indirect": []}),
                       context_edge("CHEMBL_MET", "CHEMBL_A", "DRG-DRG", "SYNERGISTIC_INTERACTION",     # a recorded pair
                                    interaction_description="synthetic: may increase the effect of the other drug"),
                       context_edge("CHEMBL_MET", "CHEMBL_B", "DRG-DRG", "SYNERGISTIC_INTERACTION",     # points, one stay
                                    interaction_description="synthetic: may change the effect of the other drug"),
                       context_edge("CHEMBL_MET", "CHEMBL_Z", "DRG-DRG", "SYNERGISTIC_INTERACTION",     # an unrecorded drug
                                    interaction_description="synthetic: unrecorded partner"),
                       context_edge("EXP_1", "MONDO_T2DM", "EXP-DIS", "LINKED_TO",
                                    sources={"direct": ["CTD"], "indirect": []}, references=["1"],
                                    outcome_relationships=["positive correlation"])],
        disease_genes=[disease_gene_row("MONDO_T2DM", "GENE_A", ["DISGENET", "OPEN_TARGETS"]),
                       disease_gene_row("MONDO_T2DM", "GENE_B", ["OPEN_TARGETS"]),
                       disease_gene_row("MONDO_T2DM", "GENE_P", ["DISGENET", "OPEN_TARGETS"]),
                       disease_gene_row("MONDO_T2DM", "GENE_U", ["DISGENET", "OPEN_TARGETS"])],
        genes=[{"id": "GENE_A", "symbol": "GA", "name": "gene a"}, {"id": "GENE_B", "symbol": "GB", "name": "gene b"},
               {"id": "GENE_C", "symbol": "GC", "name": "gene c"}, {"id": "GENE_E", "symbol": "GE", "name": "gene e"},
               {"id": "GENE_P", "symbol": "GP", "name": "gene p"}, {"id": "GENE_U", "symbol": "GU", "name": "gene u"}],
        exposures=[{"id": "EXP_1", "name": "synthetic exposure"}])


# --- FHIR ------------------------------------------------------------------------------------------------------------
def coding(system: str, code: str) -> dict:
    return {"system": system, "code": code}


def added(system: str, code: str, *stage1: str, rule: str = "synthetic rule") -> dict:
    ext = [{"url": "rule", "valueString": rule}] + [{"url": "stage1-id", "valueString": s} for s in stage1]
    return {"system": system, "code": code, "extension": [{"url": "urn:hds:fhir:coding-added", "extension": ext}]}


def _res(kind: str, rid: str, pid: str, enc: str | None, **body) -> dict:
    r = {"resourceType": kind, "id": rid, "subject": {"reference": f"Patient/{pid}"}, **body}
    if enc is not None:
        r["context" if kind.startswith("Medication") else "encounter"] = {"reference": f"Encounter/{enc}"}
    return r


def condition(rid, pid, enc, raw, add=()):
    return _res("Condition", rid, pid, enc, code={"coding": raw},
                category=[{"coding": [coding("http://terminology.hl7.org/CodeSystem/condition-category",
                                             "encounter-diagnosis")]}]), list(add)


def observation(rid, pid, enc, value, low, high, time, findings=(), unit="mg/dL"):
    rng = {"low": {"value": low, "unit": unit}, "high": {"value": high, "unit": unit}}
    r = _res("Observation", rid, pid, enc, code={"coding": [coding(LOCAL, "50931")]}, status="final",
             effectiveDateTime=time, valueQuantity={"value": value, "unit": unit}, referenceRange=[rng])
    return r, [added(LOINC, "2345-7", rule="LOINC")], list(findings)


def medication(rid, pid, enc, time, add, rx="6809", dose=None, end=None):
    extra = {"dosage": {"dose": {"value": dose[0], "unit": dose[1]}, "route": {"coding": [coding(LOCAL, dose[2])]}}} \
        if dose else {}
    when = {"effectivePeriod": {"start": time, "end": end}} if end else {"effectiveDateTime": time}
    return _res("MedicationAdministration", rid, pid, enc, status="completed", **when,
                medicationCodeableConcept={"coding": [coding(RXN, rx)]}, **extra), list(add)


def procedure(rid, pid, enc, code, time):
    return _res("Procedure", rid, pid, enc, code={"coding": [coding(SCT, code)]}, status="completed",
                performedDateTime=time), []


def encounter(rid, pid, start, end, part_of=None):
    r = {"resourceType": "Encounter", "id": rid, "subject": {"reference": f"Patient/{pid}"},
         "period": {"start": start, "end": end}, "class": {"code": "IMP"}}
    if part_of:
        r["partOf"] = {"reference": f"Encounter/{part_of}"}
    return r


def syn1() -> list:
    pid = "SYN-1"
    hyper = [added(HPO, "HP:HYPERGLY", "HP_HYPERGLY")]
    out = [encounter("E1", pid, "2100-01-01T00:00:00+00:00", "2100-01-05T00:00:00+00:00"),
           encounter("E1b", pid, "2100-01-02T00:00:00+00:00", "2100-01-03T00:00:00+00:00", part_of="E1"),
           encounter("E3", pid, "2100-06-01T00:00:00+00:00", "2100-06-04T00:00:00+00:00"),
           condition("c1", pid, "E1", [coding(ICD10, "E11.9")], [added(SCT, T2DM, "MONDO_T2DM")]),
           condition("c2", pid, "E3", [coding(ICD10, "E11.9")], [added(SCT, T2DM, "MONDO_T2DM")]),
           condition("c3", pid, "E1b", [coding(ICD10, "E10.9")], [added(SCT, T1DM, "MONDO_T1DM")]),
           condition("c4", pid, "E1", [coding(ICD10, "R50.9")], [added(HPO, "HP:FEVER", "HP_FEVER")]),
           condition("c5", pid, "E3", [coding(ICD10, "N18.9"), coding(SCT, CKD)]),
           condition("c6", pid, "E1", [coding(SCT, ANEMIA_CKD)]),
           condition("c6b", pid, "E3", [coding(SCT, ANEMIA_CKD)]),   # the same related disease in another stay
           condition("c7", pid, "E1", [coding(ICD10, "R99")], [added(SCT, "9999", "OBA_1")]),
           observation("o1", pid, "E3", 250, 70, 100, "2100-06-02T10:00:00+00:00", hyper),
           observation("o2", pid, "E1", 90, 70, 100, "2100-01-02T10:00:00+00:00"),
           observation("o4", pid, "E3", 260, 70, 100, "2100-06-03T10:00:00+00:00", [added(HPO, "HP:COURSE", "HP_COURSE")]),
           observation("o3", pid, None, 300, 70, 100, "2100-09-01T10:00:00+00:00", hyper),
           medication("m1", pid, "E1", "2100-01-02T08:00:00+00:00", [added(SCT, MET, "CHEMBL_MET")],
                      dose=(500, "mg", "PO")),
           medication("m2", pid, "E3", "2100-06-02T08:00:00+00:00", [added(SCT, MET, "CHEMBL_MET")]),
           medication("m4", pid, "E1", "2100-01-02T07:00:00+00:00", [added(SCT, DRUG_A, "CHEMBL_A")], rx="111",
                      end="2100-01-02T12:00:00+00:00"),            # a recorded period that contains metformin's m1
           medication("m5", pid, "E3", "2100-06-02T09:00:00+00:00",
                      [added(SCT, DRUG_A, "CHEMBL_A"), added(SCT, DRUG_B, "CHEMBL_B")], rx="222"),
           procedure("p1", pid, "E1", PROC_T2DM, "2100-01-03T08:00:00+00:00"),
           procedure("p2", pid, "E3", PROC_DM, "2100-06-03T08:00:00+00:00")]
    return [pid, out]


def syn2() -> list:
    pid = "SYN-2"
    return [pid, [encounter("F1", pid, "2101-01-01T00:00:00+00:00", "2101-01-02T00:00:00+00:00"),
                  condition("d1", pid, "F1", [coding(ICD10, "K00.0")], [added(SCT, "8888", "MONDO_LONE")])]]


def syn3() -> list:
    pid = "SYN-3"
    other = _res("Condition", "x1", "SOMEONE-ELSE", None, code={"coding": [coding(ICD10, "E11.9")]})
    return [pid, [condition("g1", pid, "MISSING", [coding(ICD10, "E11.9")], [added(SCT, T2DM, "MONDO_T2DM")]),
                  (other, [])]]


def syn4() -> list:
    pid = "SYN-4"
    return [pid, [encounter("G1", pid, "2102-01-01T00:00:00+00:00", "2102-01-05T00:00:00+00:00"),
                  condition("t1", pid, "G1", [coding(ICD10, "E11.9")], [added(SCT, T2DM, "MONDO_T2DM")]),
                  condition("t2", pid, "G1", [coding(ICD10, "E14.9"), coding(SCT, DM)]),
                  condition("t3", pid, "G1", [coding(ICD10, "J45.909"), coding(SCT, ASTHMA)]),
                  observation("u1", pid, "G1", 40, 70, 100, "2102-01-02T10:00:00+00:00",
                              [added(HPO, "HP:DRUGONLY", "HP_DRUGONLY")]),
                  medication("n1", pid, "G1", "2102-01-02T08:00:00+00:00", [added(SCT, MET, "CHEMBL_MET")])]]


def _bundle(pid: str, items: list) -> dict:
    """The coded bundle of one synthetic patient, in the HDS build's own form."""
    patient = {"resourceType": "Patient", "id": pid, "gender": "female", "birthDate": "2050-01-01"}
    out = [patient]
    for it in items:
        if isinstance(it, dict):
            out.append(copy.deepcopy(it))
            continue
        r, add, *rest = it
        y = copy.deepcopy(r)
        key = "medicationCodeableConcept" if "medicationCodeableConcept" in y else "code"
        if add:
            y[key] = {"coding": add, "extension": [{"url": "urn:hds:fhir:replaced-codings",
                                                    "valueCodeableConcept": r[key]}]}
        if rest and rest[0]:
            y["extension"] = [{"url": "urn:hds:fhir:derived-finding", "valueCodeableConcept": {"coding": [f]}}
                              for f in rest[0]]
        out.append(y)
    return {"resourceType": "Bundle", "type": "collection",
            "entry": [{"fullUrl": f"urn:uuid:{r['id']}", "resource": r} for r in out]}


def derived_fact(kind: str, system: str | None, code: str | None, stay: str | None, *stage1: str,
                 words: str | None = None) -> dict:
    """One row of a ``derived/<patient>.json.gz`` file."""
    concept = f"words:{words}" if words else f"{'SCTID' if system == SCT else 'HP'}:{code}"
    return {"stay": stay or "record (no stay named)", "fact": f"{kind}|{concept}", "words_only": bool(words),
            "code": None if words else {"system": system, "code": code}, "rule": "synthetic rule",
            "stage1_ids": list(stage1) or ([f"words:{words}"] if words else [])}


def write_fhir(root: Path, patients: list | None = None, derived: dict[str, list] | None = None) -> Path:
    """A coded build (``bundles/``, ``derived/``, ``SHA256SUMS.txt``, ``manifest.json``): the only patient input."""
    coded = root / "coded"
    (coded / "bundles").mkdir(parents=True)
    (coded / "derived").mkdir()
    sums = []
    for pid, items in patients or [syn1(), syn2(), syn3(), syn4()]:
        for folder, doc in (("bundles", _bundle(pid, items)),
                            ("derived", {"patient": pid, "facts": (derived or {}).get(pid, [])})):
            data = gzip.compress(json.dumps(doc).encode(), mtime=0)
            (coded / folder / f"{pid}.json.gz").write_bytes(data)
            sums.append(f"{hashlib.sha256(data).hexdigest()}  {folder}/{pid}.json.gz")
    (coded / "manifest.json").write_text(json.dumps({"name": "synthetic", "created_utc": "0"}))
    (coded / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n")
    return coded


def world(root: Path) -> dict:
    coded = write_fhir(root / "fhir")
    return {"coded": coded, "kg": write_kg(root / "kg" / "3.2"), "umls": write_umls(root / "umls")}
