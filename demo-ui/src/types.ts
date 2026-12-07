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
  context?: any;
  supporting?: string[];
  relation_types?: string[];
  source_fact_ids?: string[];
  mapping_status?: string | null;
  disease_role?: "anchor" | "related" | "";
  disease_key?: string;
  attribute_retained: boolean | null;
  retention_kind?: "semantic_redundancy" | "contextual_relevance" | "review" | "";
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
  kg_edges?: any[];           // the knowledge rows behind an enrichment edge or a supported pair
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
  enrichment?: any;
  reference_context?: Record<string, any[]>;
  reduced_member_ids: string[];
  reduced_qualifies: boolean | null;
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

export interface Run {
  header: any;
  report: any;
  patients: PatientRow[];
  motifs: Map<string, Motif[]>;          // patient -> motifs
  reduced: Map<string, ReducedMotif>;    // motif id -> reduced projection
  relations: Map<string, Relation>;      // relation id -> record
  candidates: Map<string, Candidate[]>;  // patient -> candidates
  byDisease: Map<string, Relation[]>;    // patient + disease key -> relation records
  derived: Map<string, Derived[]>;       // patient -> every derived statement of the coded build
}
