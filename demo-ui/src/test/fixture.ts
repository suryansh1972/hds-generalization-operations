// A tiny synthetic run in the pipeline's output shape (invented ids and values, no patient data).
const m = (member_id: string, role: string, kind: string, label: string, extra: object = {}) => ({
  member_id, role, kind, label, prov: role === "disease_concept" ? "context" : "asserted",
  concept: member_id, attribute_retained: role === "attribute" ? true : null,
  retention_reason: role === "attribute" ? "unique_patient_information" : "not_an_attribute", ...extra,
});
const e = (source: string, target: string, rel: string, relation_ids: string[] = []) => ({ source, target, rel, prov: "context", relation_ids });

const obs = (i: number) => m(`o${i}`, "observation", "Observation", "Platelet Count", {
  concept: "lab|plt", values: [{ value: 90 + i, unit: "K/uL", time: `2100-01-0${i}`, range_low: 150, range_high: 400, bucket: "below_reference_interval" }],
});

export const motif = {
  motif_id: "mo1", patient_id: "SYN-1", disease_key: "KG:D1", disease_label: "Synthetic disease", disease_codes: [],
  disease_mapping: "exact", relation_types: ["INDICATION_broader_parent"],
  diseases: [
    { key: "KG:D1", label: "Synthetic disease", role: "anchor", kg_id: "D1", mapping: "exact", diagnosis_fact_ids: ["c1"] },
    { key: "UMLS:C2", label: "Related disease", role: "related", kg_id: null, mapping: "umls", diagnosis_fact_ids: ["c2"] },
  ],
  dependencies: [{ dependent: "UMLS:C2", cause: "KG:D1", relation_type: "SNOMED_due_to", relation_ids: ["r2"], evidence: ["synthetic"],
    category: "dependency", anchor: "KG:D1", directed: true, temporal: { relation: "different_stays" } }],
  possible_links: [{ disease: "KG:D1", other: "KG:D7", other_label: "Other episode disease", relation_type: "SNOMED_is_a",
    direction: "disease->other_disease", reason: "recorded in different stays: the same episode cannot be established",
    relation_ids: ["r3"], other_motif_ids: ["mo7"] }],
  reduced_member_ids: ["p", "dx", "d", "d2", "med", "med2", "o1", "o2"], reduced_qualifies: true,
  recorded_context: {
    version: "encounter-context-1", basis: "synthetic", stay_ids: ["s1"], diagnosis_occurrences_without_encounter: [],
    scopes: [{ encounter_id: "s1", stay_id: "s1", whole_stay: true, encounter_ids: ["s1", "s1b"], diagnosis_fact_ids: ["c1"] }],
    events_by_kind: { diagnosis: 2, procedure: 1, medication: 1 }, concepts_by_kind: { diagnosis: 2, procedure: 1, medication: 1 },
    events_by_attribution: { motif_diagnosis: { diagnosis: 1 }, supported: { medication: 1 }, encounter_membership: { diagnosis: 1, procedure: 1 } },
    supported_events_outside_scope: {}, derived_statement_ids: [], context_relation_ids: {},
  },
  reference_context: { exploratory_mappings: [{ kg_id: "D9", label: "Exploratory disease", code: "999", reason: "unconfirmed_hds_mapping_exploratory_only" }] },
  relationships_to_recorded_concepts: [{ member: "med", category: "drug_diseases", relation: "INDICATION", class: "approved_indication",
    label: "DRG-DIS", from: "a", to: "D7", basis: "recorded_outside_motif", sources: ["DRUG_CENTRAL"], temporal: { relation: "different_stays" },
    other: { entity_type: "disease", kg_id: "D7", kg_label: "Other episode disease", recorded_as: ["Other episode disease"], held_by_motifs: ["mo7"] } }],
  members: [
    m("p", "patient", "Patient", "SYN-1"), m("dx", "diagnosis", "Condition", "Synthetic disease"),
    m("d", "disease_concept", "disease", "Synthetic disease", { disease_role: "anchor", disease_key: "KG:D1" }),
    m("d2", "disease_concept", "disease", "Related disease", { disease_role: "related", disease_key: "UMLS:C2" }),
    m("med2", "attribute", "medication", "Interactdrug", { supporting: ["r1"], source_fact_ids: ["f2"] }),
    m("med", "attribute", "medication", "Synthdrug", { supporting: ["r1"], relation_types: ["INDICATION_broader_parent"],
      components: [{ code: "1", label: "Synthdrug", mapping: "equivalent" }],
      codings: [{ system: "http://snomed.info/sct", code: "1", source: "hds_added", relation: "ingredient_reading", eligibility: "reasoning", events: 1 },
        { system: "http://www.nlm.nih.gov/research/umls/rxnorm", code: "111", source: "record", relation: "original", eligibility: "record", events: 1 }],
      longitudinal: [{ derived_id: "derived/SYN-1#0", kind: "dose raised", concept: "SCTID:1", status: "verified", reason: "synthetic reason",
        words_only: false, days: 2, first_time: "2100-01-01", last_time: "2100-01-02", supporting_fact_ids: ["f"],
        dose_changes: [{ unit: "mg", from: 5, to: 10, from_time: "2100-01-01", to_time: "2100-01-02" }] }], products: [{ codes: ["x|1"], text: "Synthdrug 5 mg", events: 1 }],
      source_fact_ids: ["f"],
      values: [{ fact_id: "f", time: "2100-01-01", resource_type: "MedicationRequest", dose: 5, dose_unit: "mg", route: "PO" }] }),
    m("lab", "attribute", "measurement_phenotype", "Low platelets", { attribute_retained: false, merged_into: "d",
      retention_kind: "semantic_redundancy", retention_reason: "entailed_by_the_recorded_disease_definition" }),
    obs(1), obs(2),
  ],
  edges: [
    e("p", "dx", "has_diagnosis"), e("dx", "d", "resolves_to"), e("med", "d", "INDICATION_broader_parent", ["r1"]),
    e("p", "med", "has_medication_record"), e("p", "o1", "has_observation"), e("p", "o2", "has_observation"),
    e("o1", "lab", "interpreted_as"), e("o2", "lab", "interpreted_as"), e("d", "lab", "SNOMED_interprets"),
    e("d2", "d", "SNOMED_due_to", ["r2"]), e("p", "med2", "has_medication_record"), e("med2", "d", "INDICATION_broader_parent", ["r1"]),
    { ...e("med", "med2", "kg:SYNERGISTIC_INTERACTION"), kg_edges: [{ class: "interaction", seed_type: "medication", label: "DRG-DRG",
      relation: "SYNERGISTIC_INTERACTION", from: "a", to: "b", basis: "member_interaction", detail: ["synthetic interaction text"],
      exposure: { overlap: "overlap", basis: "recorded_administrations_coincide", administrations: [1, 1] } }] },
  ],
};

export const reduced = {
  motif_id: "mo1", removed_member_ids: ["lab"],
  members: motif.members.filter((x) => motif.reduced_member_ids.includes(x.member_id)),
  edges: [e("p", "dx", "has_diagnosis"), e("dx", "d", "resolves_to"), e("med", "d", "INDICATION_broader_parent", ["r1"]),
    e("o1", "d", "interpreted_as"), e("o2", "d", "interpreted_as")],
};

export const relation = {
  relation_id: "r1", patient_id: "SYN-1", disease_key: "KG:D1", attribute_kind: "medication", attribute_key: "med",
  relation_type: "INDICATION_broader_parent", match: "kg_parent:D0", source: "OptimusKG", status: "qualifying",
  evidence_class: "broader_external", evidence: ["synthetic evidence"], reason: "", ingredient: "1",
};

export const dependencyRelation = {
  ...relation, relation_id: "r2", disease_key: "UMLS:C2", attribute_kind: "disease", attribute_key: "123",
  relation_type: "SNOMED_due_to", match: "exact", source: "SNOMED CT", evidence_class: "exact", evidence: ["synthetic due to"],
};

export const files = [
  { name: "motifs.jsonl", text: JSON.stringify(motif) + "\n" },
  { name: "reduced_motifs.jsonl", text: JSON.stringify(reduced) },
  { name: "relations.jsonl", text: [relation, dependencyRelation].map((x) => JSON.stringify(x)).join("\n") },
  { name: "derived_facts.jsonl", text: JSON.stringify({ derived_id: "derived/SYN-1#1", patient_id: "SYN-1", kind: "given on more than one day",
    concept: "words:abc", status: "source_unavailable", reason: "no resource", words_only: true, days: 0, first_time: null, last_time: null,
    dose_changes: [], supporting_fact_ids: [] }) },
  { name: "report.json", text: JSON.stringify({ motifs: 1, patients_with_motifs: 1, patients: 2, motifs_by_relation_type: { INDICATION_broader_parent: 1 } }) },
  { name: "run_header.json", text: JSON.stringify({ policy_version: "motif-policy-3" }) },
  { name: "patients.jsonl", text: [
    { patient_id: "SYN-1", graph: {}, motifs: 1, candidates: 2 }, { patient_id: "SYN-2", graph: {}, motifs: 0, candidates: 1 },
  ].map((x) => JSON.stringify(x)).join("\n") },
  { name: "candidates.jsonl", text: JSON.stringify({ patient_id: "SYN-1", disease_key: "UMLS:C9", disease_label: "Unsupported disease",
    disease_mapping: "record_code", status: "isolated", diagnosis_fact_ids: ["c"], relations_by_status: {} }) },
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
};
export const filesWithRecord = [...files, { name: "patient_records.jsonl", text: JSON.stringify(patientRecord) }];

// the patient's recorded events by stay and encounter, and one context-only disease pattern (invented)
export const encounterContext = {
  patient_id: "SYN-1", events_by_kind: { diagnosis: 2, procedure: 2, medication: 1 },
  without_encounter: { events_by_kind: {}, diagnosis_fact_ids: [], procedure_fact_ids: [] },
  stays: [
    { stay_id: "s1", start: "2100-01-01T08:00:00", end: "2100-01-04T08:00:00", class: "EMER",
      encounters: [{ encounter_id: "s1", parent: null, class: "EMER", start: null, end: null }, { encounter_id: "s1b", parent: "s1", class: "ACUTE", start: null, end: null }],
      diagnoses: [{ fact_id: "c1", encounter_id: "s1", time: null, label: "Synthetic disease", codes: [], condition_class: "disease", disease_key: "KG:D1", outcome: "qualified" },
        { fact_id: "c", encounter_id: "s1", time: null, label: "Unsupported disease", codes: [], condition_class: "disease", disease_key: "UMLS:C9", outcome: "isolated" }],
      procedures: [{ fact_id: "pr1", encounter_id: "s1b", time: "2100-01-02T08:00:00", end_time: null, label: "Drainage of cavity", codes: [], snomed: [] }],
      medications: [{ key: "med", label: "Synthdrug", encounter_id: "s1b", ingredient_set: true, events: [["f", "2100-01-01T09:00:00", "MedicationRequest", "active"]] }],
      observations: [], findings: [], derived: [] },
    { stay_id: "s2", start: "2101-01-01T08:00:00", end: null, class: "EMER", encounters: [{ encounter_id: "s2", parent: null, class: "EMER", start: null, end: null }],
      diagnoses: [], procedures: [{ fact_id: "pr2", encounter_id: "s2", time: "2101-01-01T09:00:00", end_time: null, label: "Other stay procedure", codes: [], snomed: [] }],
      medications: [], observations: [], findings: [], derived: [] },
  ],
};
export const contextPattern = {
  pattern_id: "pat1", category: "context_only_disease_pattern", patient_id: "SYN-1", disease_key: "UMLS:C9", disease_label: "Unsupported disease",
  disease_kg_id: null, disease_mapping: "record_code", codes: [],
  qualification_unavailable: { candidate_status: "isolated", kg_identity: null, disease_mapping: "record_code", relations_by_status: {},
    summary: "no accepted knowledge-graph identity and no terminology relation to a recorded attribute", non_qualifying_by_reason: {} },
  diagnosis_occurrences: [{ fact_id: "c", stay_id: "s1", encounter_id: "s1", time: null, label: "Unsupported disease" }],
  recorded_context: { ...motif.recorded_context, scopes: [{ encounter_id: "s1", stay_id: "s1", whole_stay: true, encounter_ids: ["s1", "s1b"], diagnosis_fact_ids: ["c"] }],
    events_by_attribution: { motif_diagnosis: { diagnosis: 1 }, encounter_membership: { diagnosis: 1, procedure: 1, medication: 1 } } },
};
export const filesWithContext = [...files, { name: "encounter_context.jsonl", text: JSON.stringify(encounterContext) + "\n" },
  { name: "context_patterns.jsonl", text: JSON.stringify(contextPattern) + "\n" }];
