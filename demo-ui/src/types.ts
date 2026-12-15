// The sections of one `semgen construct` run, as the pipeline writes them. The UI shows these and adds nothing.

export type Prov = "asserted" | "derived" | "context";

export interface Coding {
  system: string;
  code: string;
  source: "record" | "hds_added" | "hds_derived_finding";
  relation: string;
  eligibility: string;
  events: number;
  display?: string;
  rule?: string;
  stage1_ids?: string[];
  verification?: string[];
}

export interface Derived {
  derived_id: string;
  patient_id?: string;
  kind: string;
  concept: string;
  status: "verified" | "summary_unverified" | "conflicting" | "source_unavailable";
  reason: string;
  words_only: boolean;
  days: number;
  first_time: string | null;
  last_time: string | null;
  dose_changes: { unit: string; from: number; to: number; from_time: string; to_time: string }[];
  supporting_fact_ids: string[];
}

export interface Member {
  member_id: string;
  role: string;
  kind: string;
  prov: Prov;
  label: string | null;
  concept: string | null;
  codes?: string[];
  codings?: Coding[];                 // record and HDS codings, each with its relation to the record and eligibility
  longitudinal?: Derived[];           // derived statements about this attribute, with status and support
  components?: any[];
  products?: any[];
  values?: any[];
  supporting?: string[];
  related?: string[];                 // relations that admit it without qualifying (an established use)
  membership_basis?: "qualifying_relation" | "established_use" | "related_to_member" | "";
  related_members?: [string, string][];
  relation_types?: string[];
  source_fact_ids?: string[];
  mapping_status?: string | null;
  disease_role?: "anchor" | "related" | "";
  disease_key?: string;
  attribute_retained: boolean | null;
  retention_kind?: "semantic_redundancy" | "review" | "";
  retention_reason: string;
  merged_into?: string | null;
  information?: any;
  temporal?: Record<string, number>;
  transferred_evidence?: any[];
}

export interface Edge {
  source: string;
  target: string;
  rel: string;
  prov: Prov;
  relation_ids?: string[];
  transferred_from?: string[];
  kg_edges?: any[];           // the OptimusKG rows between two members (a knowledge edge or a supported pair)
}

export interface GroupDisease {
  key: string;
  label: string;
  role: "anchor" | "related";
  kg_id: string | null;
  mapping: string;
  diagnosis_fact_ids: string[];
  stay_ids?: string[];
  first_recorded?: string | null;
  last_recorded?: string | null;
}

export interface Dependency {
  dependent: string;
  cause: string;
  relation_type: string;
  relation_ids: string[];
  evidence: string[];
  category?: "subtype" | "equivalence" | "dependency" | "association" | "temporal";
  anchor?: string;
  directed?: boolean;                                   // false: an association / equivalence assigns no roles
  temporal?: { relation: "same_stay" | "different_stays" | "unknown" };
}

export interface PossibleLink {
  disease: string;
  other: string;
  other_label: string;
  relation_type: string;
  direction: string;
  reason: string;
  relation_ids: string[];
  other_motif_ids: string[];
}

export interface Motif {
  motif_id: string;
  patient_id: string;
  disease_key: string;
  disease_label: string;
  disease_codes: string[];
  disease_mapping: string;
  diseases?: GroupDisease[];          // the anchor first, then the related diseases of the group
  dependencies?: Dependency[];        // links inside the group (subtype / equivalence / dependency)
  possible_links?: PossibleLink[];    // contextual records to diseases outside the group (never merged)
  relation_types: string[];
  members: Member[];
  edges: Edge[];
  enrichment?: any;                                   // relationship retrieval counts
  relationships_to_recorded_concepts?: RecordedRelationship[];   // rows to concepts recorded outside the motif
  reference_context?: Record<string, any[]>;          // exploratory mappings only
  reduced_member_ids: string[];
  reduced_qualifies: boolean | null;
  recorded_context?: RecordedContext;  // the diagnoses' encounters: references and counts, never members
}

/** what the encounters of a motif's (or pattern's) diagnoses hold: references into the patient's context */
export type Attribution = "motif_diagnosis" | "supported" | "compatible" | "unresolved" | "encounter_membership";
export interface ContextScope { encounter_id: string; stay_id: string; whole_stay: boolean; encounter_ids: string[]; diagnosis_fact_ids: string[] }
export interface RecordedContext {
  version: string; basis: string; scopes: ContextScope[]; stay_ids: string[];
  diagnosis_occurrences_without_encounter: string[];
  events_by_kind: Record<string, number>; concepts_by_kind: Record<string, number>;
  events_by_attribution: Partial<Record<Attribution, Record<string, number>>>;
  supported_events_outside_scope: Record<string, number>;
  derived_statement_ids: string[];
  context_relation_ids: Partial<Record<"contextual" | "unresolved", string[]>>;
}

/** one patient's recorded events by stay and encounter, each once (`encounter_context.jsonl`) */
export interface ContextEncounter { encounter_id: string; parent: string | null; class: string | null; start: string | null; end: string | null }
export interface ContextDiagnosis { fact_id: string; encounter_id: string; time: string | null; label: string; codes: string[];
  condition_class: string | null; disease_key: string | null; outcome: string | null }
export interface ContextProcedure { fact_id: string; encounter_id: string; time: string | null; end_time: string | null; label: string;
  codes: string[]; snomed: string[] }
export interface ContextGroup { key: string; label: string; encounter_id: string; events: (string | number | null)[][];
  ingredient_set?: boolean; units?: string[]; numeric?: number; min?: number | null; max?: number | null;
  buckets?: Record<string, number>; checks?: Record<string, number>; kg_id?: string | null }
export interface ContextStay { stay_id: string; start: string | null; end: string | null; class: string | null;
  encounters: ContextEncounter[]; diagnoses: ContextDiagnosis[]; procedures: ContextProcedure[];
  medications: ContextGroup[]; observations: ContextGroup[]; findings: ContextGroup[];
  derived: { derived_id: string; kind: string; concept: string; status: string }[] }
export interface PatientContext { patient_id: string; events_by_kind: Record<string, number>; stays: ContextStay[];
  without_encounter: { events_by_kind: Record<string, number>; diagnosis_fact_ids: string[]; procedure_fact_ids: string[] } }

/** a recorded disease no supported motif holds, or a clinical record that is not a disease anchor */
export interface ContextPattern {
  pattern_id: string; category: "context_only_disease_pattern" | "unresolved_clinical_record"; patient_id: string;
  disease_key?: string; disease_label?: string; disease_kg_id?: string | null; disease_mapping?: string; codes: string[];
  qualification_unavailable?: { candidate_status: string; kg_identity: string | null; disease_mapping: string;
    relations_by_status: Record<string, number>; summary: string; non_qualifying_by_reason: Record<string, number> };
  diagnosis_occurrences?: { fact_id: string; stay_id: string | null; encounter_id: string | null; time: string | null; label: string }[];
  recorded_context?: RecordedContext;
  label?: string; condition_class?: string; reason?: string;
  occurrences?: { fact_id: string; stay_id: string | null; encounter_id: string | null; time: string | null }[];
  in_recorded_context_of?: string[];
}

export interface ReducedMotif {
  motif_id: string;
  members: Member[];
  edges: Edge[];
  removed_member_ids: string[];
}

export interface Relation {
  relation_id: string;
  patient_id: string;
  disease_key: string;
  attribute_kind: string;
  attribute_key: string;
  relation_type: string;
  match: string;
  source: string;
  status: "qualifying" | "contextual" | "rejected" | "unresolved";
  evidence_class: string;
  evidence: string[];
  reason: string;
  ingredient: string | null;
  attribute_fact_ids?: string[];
}

export interface Candidate {
  patient_id: string;
  disease_key: string;
  disease_label: string;
  disease_mapping: string;
  status: "qualified" | "contextual_only" | "isolated";
  diagnosis_fact_ids: string[];
  relations_by_status: Record<string, number>;
  anchor_of?: string[];
  related_in?: string[];
}

export interface PatientRow {
  patient_id: string;
  graph: { facts_by_kind: Record<string, number>; encounters: number; stays: number };
  motifs: number;
  candidates: number;
  candidates_by_status: Record<string, number>;
}

/** One patient's original record as the coded build states it, before any motif (`patient_records.jsonl`) */
export interface RecordCode { system: string; code: string; display: string | null }
export interface RecordEvent {            // a diagnosis or a procedure, one row each
  fact_id: string; stay_id: string | null; time: string | null; end_time: string | null; label: string;
  codes: RecordCode[]; category: string[]; status: string | null; text: string | null; resource_type: string;
}
export interface RecordItem {             // a medication or a measurement, all events of one item grouped
  label: string; codes: RecordCode[]; category: string[]; events: number; first_time: string | null; last_time: string | null;
  stay_ids: string[]; resource_types: string[];
  doses?: string[]; routes?: string[]; statuses?: string[];
  numeric_events?: number; units?: string[]; min?: number | null; max?: number | null; last_value?: string | null;
  text_values?: Record<string, number>; recorded_ranges?: { low: number | null; high: number | null; unit: string | null }[];
}
export interface RecordStay { stay_id: string; start: string | null; end: string | null; class: string | null; encounters: number; facts: Record<string, number> }
export interface PatientRecord {
  patient_id: string; gender: string | null; birth_date: string | null; counts: Record<string, number>;
  hds_derived_findings: number; no_stay_facts: number; stays: RecordStay[];
  conditions: RecordEvent[]; procedures: RecordEvent[]; medications: RecordItem[]; observations: RecordItem[];
  other: Record<string, number>;
}

export interface Run {
  header: any;
  report: any;
  patients: PatientRow[];
  motifs: Map<string, Motif[]>;          // patient -> motifs
  reduced: Map<string, ReducedMotif>;    // motif id -> reduced projection
  relations: Map<string, Relation>;      // relation id -> record
  candidates: Map<string, Candidate[]>;  // patient -> candidates
  byDisease: Map<string, Relation[]>;    // patient + disease key -> relation records
  records: Map<string, PatientRecord>;   // patient -> original record (empty for runs written before the record file)
  derived: Map<string, Derived[]>;       // patient -> every derived statement of the coded build
  context: (patient: string) => PatientContext | null;   // patient -> recorded events (parsed when first asked for)
  patterns: Map<string, ContextPattern[]>;                // patient -> context-only patterns and unresolved records
}

/** an OptimusKG row from a motif member to a concept recorded for the patient outside the motif: an annotation,
 *  never a node of the motif */
export interface RecordedRelationship {
  member: string; category: string; relation: string; class: string; direction?: string; basis: string;
  other: { entity_type: string; kg_id: string; kg_label: string; recorded_as: string[]; held_by_motifs: string[] };
  temporal?: { relation: string }; exposure?: { overlap: string; basis: string }; sources?: string[]; row?: number;
  membership?: { category: "contextual" | "other_pattern" | "inapplicable_or_unresolved"; reason: string };
  [k: string]: any;
}
