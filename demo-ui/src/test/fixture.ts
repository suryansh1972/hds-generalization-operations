// A tiny synthetic run in the pipeline's output shape (invented ids and values, no patient data).
const m = (member_id: string, role: string, kind: string, label: string, extra: object = {}) => ({
  member_id, role, kind, label, prov: role === "context_concept" || role === "disease_concept" ? "context" : "asserted",
  concept: member_id, attribute_retained: role === "attribute" || role === "context_concept" ? true : null,
  retention_reason: role === "attribute" ? "no_removal_policy_for_kind" : "not_an_attribute", ...extra,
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
  reduced_member_ids: ["p", "dx", "d", "d2", "med", "o1", "o2", "x1"], reduced_qualifies: true,
  reference_context: { disease_genes: [{ kg_id: "g9", label: "GENE9", reason: "no_shared_clinical_evidence" }] },
  members: [
    m("p", "patient", "Patient", "SYN-1"), m("dx", "diagnosis", "Condition", "Synthetic disease"),
    m("d", "disease_concept", "disease", "Synthetic disease", { disease_role: "anchor", disease_key: "KG:D1" }),
    m("d2", "disease_concept", "disease", "Related disease", { disease_role: "related", disease_key: "UMLS:C2" }),
    m("x1", "context_concept", "drug", "Interactdrug", { context: { recorded_for_patient: ["Interactdrug (substance)"], held_by_motifs: ["mo7", "mo1"], basis: ["recorded_interaction"], kg_edges: [] } }),
    m("med", "attribute", "medication", "Synthdrug", { supporting: ["r1"], relation_types: ["INDICATION_broader_parent"],
      components: [{ code: "1", label: "Synthdrug", mapping: "equivalent" }],
      codings: [{ system: "http://snomed.info/sct", code: "1", source: "hds_added", relation: "ingredient_reading", eligibility: "reasoning", events: 1 },
        { system: "http://www.nlm.nih.gov/research/umls/rxnorm", code: "111", source: "record", relation: "original", eligibility: "record", events: 1 }],
      longitudinal: [{ derived_id: "derived/SYN-1#0", kind: "dose raised", concept: "SCTID:1", status: "verified", reason: "synthetic reason",
        words_only: false, days: 2, first_time: "2100-01-01", last_time: "2100-01-02", supporting_fact_ids: ["f"],
        dose_changes: [{ unit: "mg", from: 5, to: 10, from_time: "2100-01-01", to_time: "2100-01-02" }] }], products: [{ codes: ["x|1"], text: "Synthdrug 5 mg", events: 1 }],
      values: [{ fact_id: "f", time: "2100-01-01", resource_type: "MedicationRequest", dose: 5, dose_unit: "mg", route: "PO" }] }),
    m("lab", "attribute", "measurement_phenotype", "Low platelets", { attribute_retained: false, merged_into: "d",
      retention_kind: "semantic_redundancy", retention_reason: "entailed_by_the_recorded_disease_definition" }),
    m("x2", "context_concept", "drug", "Genericdrug", { attribute_retained: false, retention_kind: "contextual_relevance",
      retention_reason: "generic_external_knowledge", context: { recorded_for_patient: [], kg_edges: [] } }),
    obs(1), obs(2),
    m("g1", "context_concept", "gene", "GENE1", { context: { kg_edges: [{ label: "DIS-GEN", relation: "ASSOCIATED_WITH", from: "D1", to: "g1" }] } }),
  ],
  edges: [
    e("p", "dx", "has_diagnosis"), e("dx", "d", "resolves_to"), e("med", "d", "INDICATION_broader_parent", ["r1"]),
    e("p", "med", "has_medication_record"), e("p", "o1", "has_observation"), e("p", "o2", "has_observation"),
    e("o1", "lab", "interpreted_as"), e("o2", "lab", "interpreted_as"), e("d", "lab", "SNOMED_interprets"),
    e("d", "g1", "kg:ASSOCIATED_WITH"), e("d", "x2", "kg:INDICATION"), e("d2", "d", "SNOMED_due_to", ["r2"]),
    { ...e("med", "x1", "kg:SYNERGISTIC_INTERACTION"), kg_edges: [{ class: "interaction", seed_type: "medication", label: "DRG-DRG",
      relation: "SYNERGISTIC_INTERACTION", from: "a", to: "b", detail: ["synthetic interaction text"] }] },
  ],
};

export const reduced = {
  motif_id: "mo1", removed_member_ids: ["lab", "g1"],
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
