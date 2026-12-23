// A tiny synthetic run in the pipeline's output shape (invented ids and values, no patient data).
const m = (member_id: string, role: string, kind: string, label: string, extra: object = {}) => ({
  member_id, role, kind, label, prov: role === "disease_concept" ? "context" : "asserted", concept: member_id, ...extra,
});
const e = (source: string, target: string, rel: string, relation_ids: string[] = [], extra: object = {}) =>
  ({ source, target, rel, prov: "context", relation_ids, ...extra });
// a recorded edge: the FHIR reference path(s) the resources state, subject -> object
const fhir = (source: string, target: string, rel: string, path: string, subject: string, object: string, refs: [string, string][]) =>
  e(source, target, rel, [], { prov: "asserted", relation_types: [path],
    records: [{ source: "FHIR", path, subject, object, assertions: refs }] });

const obs = (i: number) => m(`o${i}`, "observation", "Observation", "Platelet Count", {
  concept: "lab|plt", values: [{ value: 90 + i, unit: "K/uL", time: `2100-01-0${i}`, range_low: 150, range_high: 400, bucket: "below_reference_interval" }],
});

export const motif = {
  motif_id: "mo1", patient_id: "SYN-1", disease_key: "KG:D1", disease_label: "Synthetic disease", disease_codes: [],
  disease_mapping: "exact", relation_types: ["INDICATION"], diagnosis_fact_ids: ["c1"],
  disease_links: [{ other: "UMLS:C2", other_label: "Related disease", other_kg_id: null, relation_type: "SNOMED_due_to",
    direction: "disease->other_disease", source: "SNOMED CT", relation_ids: ["r2"], source_ids: ["snomed:1->2:due_to"],
    evidence: ["synthetic due to"], other_diagnosis_fact_ids: ["c2"] }],
  members: [
    m("p", "patient", "Patient", "SYN-1"), m("dx", "diagnosis", "Condition", "Synthetic disease"),
    m("d", "disease_concept", "disease", "Synthetic disease", { disease_key: "KG:D1" }),
    m("med", "attribute", "medication", "Synthdrug", { supporting: ["r1"], relation_types: ["INDICATION"],
      components: [{ code: "1", label: "Synthdrug", mapping: "equivalent" }],
      codings: [{ system: "http://snomed.info/sct", code: "1", source: "hds_added", relation: "ingredient_reading", eligibility: "reasoning", events: 1 },
        { system: "http://www.nlm.nih.gov/research/umls/rxnorm", code: "111", source: "record", relation: "original", eligibility: "record", events: 1 }],
      longitudinal: [{ derived_id: "derived/SYN-1#0", kind: "dose raised", concept: "SCTID:1", status: "verified", reason: "synthetic reason",
        words_only: false, days: 2, first_time: "2100-01-01", last_time: "2100-01-02", supporting_fact_ids: ["f"],
        dose_changes: [{ unit: "mg", from: 5, to: 10, from_time: "2100-01-01", to_time: "2100-01-02" }] }], products: [{ codes: ["x|1"], text: "Synthdrug 5 mg", events: 1 }],
      source_fact_ids: ["f"],
      values: [{ fact_id: "f", time: "2100-01-01", resource_type: "MedicationRequest", dose: 5, dose_unit: "mg", route: "PO" }] }),
    m("med2", "attribute", "medication", "Synthdrug hydrochloride", { supporting: ["r6"], relation_types: ["MEDRT_may_treat"],
      source_fact_ids: ["MedicationRequest/q1"] }),
    m("lab", "attribute", "measurement_phenotype", "Low platelets", { prov: "derived", supporting: ["r4"], relation_types: ["SNOMED_interprets"] }),
    obs(1), obs(2),
  ],
  edges: [
    fhir("p", "dx", "has_diagnosis", "Condition.subject", "dx", "p", [["Condition/c1", "Patient/SYN-1"]]), e("dx", "d", "resolves_to"),
    fhir("p", "med", "has_medication_record", "MedicationAdministration.subject", "med", "p", [["MedicationAdministration/a1", "Patient/SYN-1"]]),
    fhir("p", "med2", "has_medication_record", "MedicationRequest.subject", "med2", "p", [["MedicationRequest/q1", "Patient/SYN-1"]]),
    fhir("med", "med2", "fhir_reference", "MedicationAdministration.request", "med", "med2", [["MedicationAdministration/a1", "MedicationRequest/q1"]]),
    fhir("p", "o1", "has_observation", "Observation.subject", "o1", "p", [["Observation/o1", "Patient/SYN-1"]]),
    fhir("p", "o2", "has_observation", "Observation.subject", "o2", "p", [["Observation/o2", "Patient/SYN-1"]]),
    { ...e("o1", "lab", "interpreted_as"), prov: "derived" }, { ...e("o2", "lab", "interpreted_as"), prov: "derived" },
  ],
};

export const relation = {
  relation_id: "r1", patient_id: "SYN-1", disease_key: "KG:D1", attribute_kind: "medication", attribute_key: "med",
  relation_type: "INDICATION", direction: "drug->disease", match: "exact", source: "OptimusKG", source_ids: ["DRG-DIS:a->D1"],
  matched: true, evidence: ["synthetic evidence"], reason: "", ingredient: "1",
};

export const medrtRelation = {
  ...relation, relation_id: "r6", attribute_key: "med2", relation_type: "MEDRT_may_treat", source: "UMLS MED-RT",
  source_ids: ["mrrel:a->b:may_treat"], evidence: ["MED-RT: synthdrug hydrochloride may_treat synthetic disease"], ingredient: "2",
};

export const unsupportedRelation = {
  ...relation, relation_id: "r5", attribute_key: "med9", matched: false, evidence: [], reason: "the sources conflict on the relation",
};

export const dueToRelation = {
  ...relation, relation_id: "r2", disease_key: "KG:D1", attribute_kind: "disease", attribute_key: "123",
  relation_type: "SNOMED_due_to", direction: "disease->other_disease", source: "SNOMED CT", evidence: ["synthetic due to"],
};

export const files = [
  { name: "motifs.jsonl", text: JSON.stringify(motif) + "\n" },
  { name: "relations.jsonl", text: [relation, medrtRelation, unsupportedRelation, dueToRelation].map((x) => JSON.stringify(x)).join("\n") },
  { name: "derived_facts.jsonl", text: JSON.stringify({ derived_id: "derived/SYN-1#1", patient_id: "SYN-1", kind: "given on more than one day",
    concept: "words:abc", status: "source_unavailable", reason: "no resource", words_only: true, days: 0, first_time: null, last_time: null,
    dose_changes: [], supporting_fact_ids: [] }) },
  { name: "report.json", text: JSON.stringify({ motifs: 1, patients_with_motifs: 1, patients: 2, matched_relations_by_type: { INDICATION: 1 } }) },
  { name: "run_header.json", text: JSON.stringify({ policy_version: "motif-policy-8" }) },
  { name: "patients.jsonl", text: [
    { patient_id: "SYN-1", graph: {}, motifs: 1, candidates: 2 }, { patient_id: "SYN-2", graph: {}, motifs: 0, candidates: 1 },
  ].map((x) => JSON.stringify(x)).join("\n") },
  { name: "candidates.jsonl", text: [
    { patient_id: "SYN-1", disease_key: "KG:D1", disease_label: "Synthetic disease", disease_mapping: "exact", status: "matched",
      diagnosis_fact_ids: ["c1"], matched_by_kind: { medication: 1 }, unsupported: {}, coverage_reason: "", motif_id: "mo1" },
    { patient_id: "SYN-1", disease_key: "UMLS:C9", disease_label: "Unsupported disease", disease_mapping: "record_code", status: "unmatched",
      diagnosis_fact_ids: ["c"], matched_by_kind: {}, unsupported: {}, coverage_reason: "no recorded attribute is related to it by an eligible knowledge relationship" },
  ].map((x) => JSON.stringify(x)).join("\n") },
];

// the original record of SYN-1 (invented): what the pipeline read before it built the motif
const ev = (fact_id: string, label: string, time: string) => ({ fact_id, stay_id: "s1", time, end_time: null, label, category: ["encounter-diagnosis"],
  status: null, text: null, resource_type: "Condition", codes: [{ system: "http://hl7.org/fhir/sid/icd-9-cm", code: "000.1", display: label }] });
export const patientRecord = {
  patient_id: "SYN-1", gender: "female", birth_date: "2050-01-01", counts: { condition: 3, medication: 2, observation: 2 },
  hds_derived_findings: 4, no_stay_facts: 0, other: {},
  stays: [{ stay_id: "s1", start: "2100-01-01T08:00:00", end: "2100-01-04T08:00:00", class: "EMER", encounters: 1, facts: { condition: 3 } }],
  conditions: [ev("c1", "Synthetic disease", "2100-01-01T08:00:00"), ev("c2", "Related disease", "2100-01-01T08:00:00"), ev("c", "Unsupported disease", "2100-01-01T08:00:00")],
  procedures: [],
  medications: [{ label: "Synthdrug", codes: [], category: [], events: 2, first_time: "2100-01-01T09:00:00", last_time: "2100-01-02T09:00:00",
    stay_ids: ["s1"], resource_types: ["MedicationRequest"], doses: ["5 mg", "10 mg"], routes: ["PO"], statuses: [] }],
  observations: [{ label: "Platelet Count", codes: [], category: ["laboratory"], events: 2, first_time: "2100-01-01T09:00:00", last_time: "2100-01-02T09:00:00",
    stay_ids: ["s1"], resource_types: ["Observation"], numeric_events: 2, units: ["K/uL"], min: 91, max: 92, last_value: "92 K/uL", text_values: {},
    recorded_ranges: [{ low: 150, high: 400, unit: "K/uL" }] }],
  references: {
    by_path: [{ path: "Observation.subject", target_type: "Patient", count: 2 }, { path: "MedicationAdministration.request", target_type: "MedicationRequest", count: 1 }],
    between_records: [{ path: "MedicationAdministration.request", source_type: "MedicationAdministration", source: "Synthdrug",
      target_type: "MedicationRequest", target: "Synthdrug hydrochloride", count: 1 }],
    unresolved: [],
  },
};
export const filesWithRecord = [...files, { name: "patient_records.jsonl", text: JSON.stringify(patientRecord) }];
