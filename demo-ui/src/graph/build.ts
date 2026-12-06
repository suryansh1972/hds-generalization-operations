// A motif (or a patient's motifs) as a drawable graph. Nodes and edges are the run's members and edges; the only
// presentation step is that a measurement label's many observations can be shown as one "n results" node.
import type { Edge, Member, Motif, PossibleLink, ReducedMotif, Relation } from "../types";

export type View = "core" | "enriched" | "reduced";

export type Group =
  | "patient" | "diagnosis" | "disease" | "related_disease" | "medication" | "measurement" | "phenotype" | "related" | "procedure"
  | "results" | "ctx_phenotype" | "ctx_disease" | "ctx_drug" | "ctx_gene" | "ctx_other";

export const GROUPS: Record<Group, { label: string; color: string }> = {
  patient: { label: "Patient", color: "var(--c-patient)" },
  diagnosis: { label: "Recorded diagnosis", color: "var(--c-diagnosis)" },
  disease: { label: "Disease", color: "var(--c-disease)" },
  medication: { label: "Medication", color: "var(--c-medication)" },
  measurement: { label: "Measurement finding", color: "var(--c-measurement)" },
  phenotype: { label: "Recorded symptom / finding", color: "var(--c-phenotype)" },
  related: { label: "Related disease", color: "var(--c-related)" },
  related_disease: { label: "Related disease (grouped)", color: "var(--c-related)" },
  procedure: { label: "Procedure", color: "var(--c-procedure)" },
  results: { label: "Observation results", color: "var(--c-results)" },
  ctx_phenotype: { label: "KG phenotype", color: "var(--c-phenotype)" },
  ctx_disease: { label: "KG disease", color: "var(--c-disease)" },
  ctx_drug: { label: "KG drug", color: "var(--c-medication)" },
  ctx_gene: { label: "KG gene", color: "var(--c-gene)" },
  ctx_other: { label: "KG context", color: "var(--c-results)" },
};

export type EdgeKind = "record" | "derived" | "support" | "broader" | "context" | "possible";

export interface GNode {
  id: string;
  label: string;
  group: Group;
  external: boolean;              // knowledge, not a patient finding
  ring: number;                   // 0 disease, 1 patient-grounded, 2 results and context
  removed: string;                // retention reason when the reduced projection drops it, else ""
  removedKind?: string;           // semantic_redundancy (a stand-in keeps its evidence) | contextual_relevance (not relevant)
  pending: boolean;               // retention is null: waiting for review
  members: Member[];
  badge?: string;
  recorded?: boolean;             // external concept the record holds for this patient elsewhere (other motif)
}

export interface GEdge {
  id: string; source: string; target: string; kind: EdgeKind; label: string; relationIds: string[];
  directed?: boolean;             // dependent -> cause
  rows?: any[];                   // knowledge rows behind it
}
export interface Graph { nodes: GNode[]; edges: GEdge[] }

export function groupOf(m: Member): Group {
  if (m.role === "patient") return "patient";
  if (m.role === "diagnosis") return "diagnosis";
  if (m.role === "disease_concept") return m.disease_role === "related" ? "related_disease" : "disease";
  if (m.role === "observation" || m.role === "bucket" || m.role === "context_measurement") return "results";
  if (m.role === "kg_phenotype") return "ctx_phenotype";
  if (m.role === "context_concept") {
    return ({ phenotype: "ctx_phenotype", disease: "ctx_disease", drug: "ctx_drug", gene: "ctx_gene" } as
      Record<string, Group>)[m.kind] ?? "ctx_other";
  }
  if (m.kind === "medication") return "medication";
  if (m.kind === "measurement_phenotype") return "measurement";
  if (m.kind === "disease") return "related";
  if (m.kind === "procedure") return "procedure";
  return "phenotype";
}

const UNDIRECTED = new Set(["SNOMED_associated_with", "SNOMED_same_concept"]);

export const shortLabel = (s: string, n = 34) => {
  const t = s.replace(/ \((substance|disorder|finding|procedure|medicinal product)\)/gi, "");
  return t.length > n ? `${t.slice(0, n - 1)}…` : t;
};

export function edgeKind(e: Edge, relations: Map<string, Relation>): EdgeKind {
  if (e.rel.startsWith("kg:") || e.rel === "hpo_parent_of") return "context";
  const rs = (e.relation_ids ?? []).map((i) => relations.get(i)).filter(Boolean) as Relation[];
  if (e.relation_ids?.length) {
    return rs.length > 0 && rs.every((r) => r.evidence_class === "broader_external") ? "broader" : "support";
  }
  return e.prov === "derived" ? "derived" : "record";
}

export interface Options {
  view: View;
  results: "grouped" | "all" | "hidden";
  patientLinks: boolean;          // draw patient -> every attribute record edge
  hidden: Set<Group>;
}

export function motifGraph(motif: Motif, reduced: ReducedMotif | undefined, relations: Map<string, Relation>,
                           opts: Options): Graph {
  const useReduced = opts.view === "reduced" && reduced;
  let members: Member[] = useReduced ? reduced.members : motif.members;
  const edges: Edge[] = useReduced ? reduced.edges : motif.edges;
  if (opts.view === "reduced" && !reduced) {
    const keep = new Set(motif.reduced_member_ids);
    members = members.filter((m) => keep.has(m.member_id));
  }
  if (opts.view === "core") members = members.filter((m) => m.role !== "context_concept");

  const byId = new Map(members.map((m) => [m.member_id, m]));
  const nodes = new Map<string, GNode>();
  const alias = new Map<string, string>();           // member id -> drawn node id
  const results = new Set(["observation", "bucket", "context_measurement"]);

  for (const m of members) {
    if (results.has(m.role)) continue;
    const group = groupOf(m);
    if (opts.hidden.has(group)) continue;
    nodes.set(m.member_id, {
      id: m.member_id,
      label: m.role === "patient" ? motif.patient_id : m.label ?? m.concept ?? m.role,
      group,
      external: m.role === "context_concept" || m.role === "kg_phenotype",
      recorded: m.role === "context_concept" && (m.context?.recorded_for_patient?.length ?? 0) > 0,
      ring: m.role === "disease_concept" ? 0 : m.role === "context_concept" || m.role === "kg_phenotype" ? 2 : 1,
      removed: opts.view !== "reduced" && m.attribute_retained === false ? m.retention_reason : "",
      removedKind: m.attribute_retained === false ? m.retention_kind : undefined,
      pending: m.attribute_retained === null && (m.role === "attribute" || m.role === "context_concept"),
      members: [m],
    });
    alias.set(m.member_id, m.member_id);
  }

  if (opts.results !== "hidden" && !opts.hidden.has("results")) {
    const target = new Map<string, string>();        // observation -> what it was interpreted as
    for (const e of edges) {
      if ((e.rel === "interpreted_as" || e.rel === "same_test_as_supporting_observation") && byId.has(e.source)) {
        target.set(e.source, e.target);
      }
    }
    for (const m of members) {
      if (m.role !== "observation" && m.role !== "context_measurement") continue;
      const to = target.get(m.member_id) ?? "";
      const id = opts.results === "all" ? m.member_id : `results|${m.role}|${to}|${m.concept}`;
      const node = nodes.get(id) ?? {
        id, label: m.label ?? "result", group: "results" as Group, external: false, ring: 2, removed: "",
        pending: false, members: [] as Member[],
      };
      node.members.push(m);
      nodes.set(id, node);
      alias.set(m.member_id, id);
    }
    for (const n of nodes.values()) {
      if (n.group !== "results") continue;
      const values = n.members.flatMap((m) => m.values ?? []);
      const outside = values.filter((v) => v.bucket && v.bucket !== "within_reference_interval").length;
      n.badge = String(values.length);
      n.label = n.members[0].role === "context_measurement"
        ? `${n.members[0].label} · ${values.length} other results`
        : `${n.members[0].label} · ${values.length === 1 ? `${values[0].value} ${values[0].unit ?? ""}` : `${values.length} results, ${outside} out of range`}`;
    }
  }

  const out = new Map<string, GEdge>();
  for (const e of edges) {
    const source = alias.get(e.source), target = alias.get(e.target);
    if (!source || !target || source === target) continue;
    const kind = edgeKind(e, relations);
    const attributeEdge = byId.get(e.source)?.role === "patient" && byId.get(e.target)?.role === "attribute";
    if (attributeEdge && !opts.patientLinks) continue;
    const id = `${source}|${target}|${kind}`;
    const between = byId.get(e.source)?.role === "disease_concept" && byId.get(e.target)?.role === "disease_concept";
    const dep = between ? motif.dependencies?.find((d) => (d.relation_ids ?? []).some((i) => (e.relation_ids ?? []).includes(i))) : undefined;
    const directed = between && dep?.directed !== false && !UNDIRECTED.has(e.rel);
    const classes = [...new Set((e.kg_edges ?? []).map((k) => String(k.class)))];
    const label = ((e.rel.startsWith("kg:") && classes.length ? classes.join(", ") : e.rel.replace(/^kg:/, ""))
      .replace(/^SNOMED_/, "").replace(/_/g, " ").toLowerCase())
      + (dep?.temporal?.relation === "different_stays" ? " · different admissions" : "");
    const seen = out.get(id);
    if (seen) {
      if (!seen.label.split(", ").includes(label)) seen.label += `, ${label}`;
      seen.relationIds.push(...(e.relation_ids ?? []));
      seen.rows!.push(...(e.kg_edges ?? []));
    } else out.set(id, { id, source, target, kind, label, relationIds: [...(e.relation_ids ?? [])], directed,
                         rows: [...(e.kg_edges ?? [])] });
  }

  // nothing floats: a node whose only drawn link was hidden is tied to the patient (a record) or the disease
  const linked = new Set([...out.values()].flatMap((e) => [e.source, e.target]));
  const patient = [...nodes.values()].find((n) => n.group === "patient");
  const disease = [...nodes.values()].find((n) => n.group === "disease");
  for (const n of nodes.values()) {
    const hub = n.external ? disease : patient;
    if (!linked.has(n.id) && hub && hub !== n) {
      out.set(`${hub.id}|${n.id}|record`, { id: `${hub.id}|${n.id}|record`, source: hub.id, target: n.id,
                                           kind: "record", label: "record", relationIds: [] });
    }
  }
  return { nodes: [...nodes.values()], edges: [...out.values()] };
}

/** every motif of one patient: its disease group (anchor and related diseases, dependent -> cause) and the
 *  patient-grounded attributes the motifs share */
export function patientGraph(patient: string, motifs: Motif[], relations: Map<string, Relation>): Graph {
  const nodes = new Map<string, GNode>([["patient", {
    id: "patient", label: patient, group: "patient", external: false, ring: 0, removed: "", pending: false, members: [],
  }]]);
  const edges = new Map<string, GEdge>();
  const links: PossibleLink[] = [];
  const own = new Map(motifs.map((m) => [m.disease_key, `motif|${m.motif_id}`]));     // a disease with a motif of its own
  const diseaseNode = (key: string, label: string, concept: Member | undefined) => {
    const id = own.get(key) ?? `dis|${key}`;
    if (!nodes.has(id)) {
      nodes.set(id, { id, label, group: own.has(key) ? "disease" : "related_disease", external: false, ring: 1,
                      removed: "", pending: false, members: concept ? [concept] : [] });
      edges.set(`patient|${id}`, { id: `patient|${id}`, source: "patient", target: id, kind: "record",
                                   label: "diagnosis", relationIds: [] });
    }
    return id;
  };
  for (const m of motifs) {
    const d = diseaseNode(m.disease_key, m.disease_label, m.members.find((x) => x.role === "disease_concept" && x.disease_role !== "related"));
    for (const x of m.diseases ?? []) {
      if (x.role === "anchor") continue;
      const concept = m.members.find((y) => y.role === "disease_concept" && y.disease_key === x.key);
      diseaseNode(x.key, x.label, concept);
    }
    for (const dep of m.dependencies ?? []) {
      const s = own.get(dep.dependent) ?? `dis|${dep.dependent}`, t = own.get(dep.cause) ?? `dis|${dep.cause}`;
      const id = `${s}|${t}|dep`;
      edges.set(id, { id, source: s, target: t, kind: "support", directed: dep.directed !== false && !UNDIRECTED.has(dep.relation_type),
                      label: dep.relation_type.replace(/^SNOMED_/, "").replace(/_/g, " ").toLowerCase()
                        + (dep.temporal?.relation === "different_stays" ? " · different admissions" : ""),
                      relationIds: dep.relation_ids });
    }
    links.push(...(m.possible_links ?? []));
    for (const a of m.members) {
      if (a.role !== "attribute") continue;
      const id = `attr|${a.kind}|${a.concept}`;
      const node = nodes.get(id) ?? { id, label: a.label ?? a.concept ?? "", group: groupOf(a), external: false,
                                      ring: 2, removed: "", pending: false, members: [] };
      node.members.push(a);
      nodes.set(id, node);
      const rs = (a.supporting ?? []).map((i) => relations.get(i)).filter(Boolean) as Relation[];
      const kind: EdgeKind = rs.length && rs.every((r) => r.evidence_class === "broader_external") ? "broader" : "support";
      edges.set(`${d}|${id}`, { id: `${d}|${id}`, source: d, target: id, kind,
                               label: (a.relation_types ?? []).join(", ").replace(/_/g, " ").toLowerCase(),
                               relationIds: a.supporting ?? [] });
    }
  }
  for (const l of links) {                              // a contextual link: shown, never merged
    const s = own.get(l.disease) ?? `dis|${l.disease}`, t = own.get(l.other) ?? `dis|${l.other}`;
    if (!nodes.has(s) || !nodes.has(t) || edges.has(`${t}|${s}|possible`)) continue;
    const id = `${s}|${t}|possible`;
    edges.set(id, { id, source: s, target: t, kind: "possible", relationIds: l.relation_ids,
                    label: `${l.relation_type.replace(/^SNOMED_/, "").replace(/_/g, " ")} (possible): ${l.reason}` });
  }
  for (const n of nodes.values()) {
    const shared = n.ring === 2 ? new Set(n.members.map((x) => x.member_id)).size : 0;
    if (shared > 1) n.badge = String(shared);
  }
  return { nodes: [...nodes.values()], edges: [...edges.values()] };
}

/** how a motif is named in lists: its anchor, and the related diseases grouped with it */
export const motifTitle = (m: Motif) => {
  const related = (m.diseases ?? []).filter((d) => d.role === "related");
  return related.length ? `${m.disease_label} + ${related.map((d) => shortLabel(d.label, 24)).join(", ")}` : m.disease_label;
};
