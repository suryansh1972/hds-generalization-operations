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
  supporting?: string[];              // the matched relation ids behind an attribute (why it is a member; never an edge)
  internal_references?: FhirRecord[]; // FHIR references between resources this member itself holds
  relation_types?: string[];
  source_fact_ids?: string[];
  mapping_status?: string | null;
  disease_key?: string;
  temporal?: Record<string, number>;
}

/** one relation behind a knowledge edge: native predicate direction, source, knowledge ids, mapping evidence, occurrences */
/** one FHIR reference path on a recorded edge, read subject -> object as the resources state it, with every
 *  [source resource, target resource] assertion */
export interface FhirRecord { source: "FHIR"; path: string; subject?: string; object?: string; assertions: [string, string][] }

/** one knowledge statement on an edge of runs before patient-grounded edges (never drawn) */
export interface EdgeRecord {
  relation_id: string; direction: string; match: string; source: string; source_ids: string[]; ingredient?: string | null;
  mapping_evidence?: string[]; evidence: string[]; frequency?: string[]; occurrence_fact_ids: string[];
  relation_type?: string; subject?: string; object?: string; subject_concept?: string; object_concept?: string;
  reciprocal_of?: string | null;   // the same source statement read from the other end
}

export interface Edge {
  source: string;
  target: string;
  rel: string;                // a record relation ("has_diagnosis", "fhir_reference" ...) or a structural one
  prov: Prov;
  relation_ids?: string[];    // older runs only: the knowledge statements of a "knowledge_relation" edge
  relation_types?: string[];  // a recorded edge: the FHIR paths of its records
  records?: (FhirRecord | EdgeRecord)[];
}

/** a lightweight reference from the anchor to another recorded disease: never a merge, never a member */
export interface DiseaseLink {
  other: string;
  other_label: string;
  other_kg_id: string | null;
  relation_type: string;
  direction: string;
  source: string;
  relation_ids: string[];
  source_ids: string[];
  evidence: string[];
  other_diagnosis_fact_ids: string[];
}

export interface Motif {
  motif_id: string;
  patient_id: string;
  disease_key: string;
  disease_kg_id?: string | null;
  disease_label: string;
  disease_codes: string[];
  disease_mapping: string;
  disease_links?: DiseaseLink[];
  diagnosis_fact_ids?: string[];
  source_stay_ids?: (string | null)[];
  relation_types: string[];
  members: Member[];
  edges: Edge[];
}

export interface Relation {
  relation_id: string;
  patient_id: string;
  disease_key: string;
  attribute_kind: string;
  attribute_key: string;
  relation_type: string;
  direction: string;
  match: string;
  source: string;
  source_ids: string[];
  matched: boolean;
  evidence: string[];
  mapping_evidence?: string[];
  reason: string;
  ingredient: string | null;
  attribute_fact_ids?: string[];
  reciprocal_of?: string | null;   // the same source statement read from the other end
}

/** one recorded disease (an anchor): matched (one motif) or unmatched with its coverage reason */
export interface Candidate {
  patient_id: string;
  disease_key: string;
  disease_label: string;
  disease_mapping: string;
  status: "matched" | "unmatched";
  diagnosis_fact_ids: string[];
  matched_by_kind: Record<string, number>;
  unsupported: Record<string, number>;
  coverage_reason: string;
  motif_id?: string | null;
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
/** the record's FHIR references as written (absent in runs before it was exported) */
export interface RecordReferences {
  by_path: { path: string; target_type: string; count: number }[];
  between_records: { path: string; source_type: string; source: string; target_type: string; target: string; count: number }[];
  unresolved: { resource: string; field: string; detail: string }[];
}

export interface PatientRecord {
  patient_id: string; gender: string | null; birth_date: string | null; counts: Record<string, number>;
  hds_derived_findings: number; no_stay_facts: number; stays: RecordStay[];
  conditions: RecordEvent[]; procedures: RecordEvent[]; medications: RecordItem[]; observations: RecordItem[];
  other: Record<string, number>;
  references?: RecordReferences;
}

export interface Run {
  header: any;
  report: any;
  patients: PatientRow[];
  motifs: Map<string, Motif[]>;          // patient -> motifs
  relations: Map<string, Relation>;      // relation id -> record
  candidates: Map<string, Candidate[]>;  // patient -> anchors (matched and unmatched)
  byDisease: Map<string, Relation[]>;    // patient + disease key -> relation records
  records: Map<string, PatientRecord>;   // patient -> original record (empty for runs written before the record file)
  derived: Map<string, Derived[]>;       // patient -> every derived statement of the coded build
}
