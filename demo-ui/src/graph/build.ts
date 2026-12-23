// A motif (or a patient's motifs) as a drawable graph. Nodes are the run's members (all recorded or derived from the
// record); edges are the patient's recorded FHIR references and SemGen's structural links. Knowledge decides membership
// and is explained in the panels, never drawn as an edge (a "knowledge_relation" edge of an older run is not drawn).
// The only presentation step is that a measurement label's many observations can be shown as one "n results" node.
import type { DiseaseLink, Edge, FhirRecord, Member, Motif } from "../types";

export type Group =
  | "patient" | "diagnosis" | "disease" | "related_disease" | "medication" | "measurement" | "phenotype" | "procedure"
  | "results";

export const GROUPS: Record<Group, { label: string; color: string }> = {
  patient: { label: "Patient", color: "var(--c-patient)" },
  diagnosis: { label: "Recorded diagnosis", color: "var(--c-diagnosis)" },
  disease: { label: "Disease", color: "var(--c-disease)" },
  medication: { label: "Medication", color: "var(--c-medication)" },
  measurement: { label: "Measurement finding", color: "var(--c-measurement)" },
  phenotype: { label: "Recorded symptom / finding", color: "var(--c-phenotype)" },
  related_disease: { label: "Referenced recorded disease (not a member)", color: "var(--c-related)" },
  procedure: { label: "Procedure", color: "var(--c-procedure)" },
  results: { label: "Observation results", color: "var(--c-results)" },
};

// record: a recorded reference to the patient; between: a recorded FHIR reference between two members; derived: SemGen's
// structural links (bucketing, interpretation, concept resolution); link: a disease reference; member: the patient view's
// "attribute is in this motif" (membership, no predicate drawn)
export type EdgeKind = "record" | "derived" | "between" | "link" | "member";

export interface GNode {
  id: string;
  label: string;
  group: Group;
  ring: number;                   // 0 disease, 1 patient-grounded, 2 results
  members: Member[];
  badge?: string;
  link?: DiseaseLink;             // a referenced disease: shown beside the motif, never a member
}

export interface GEdge {
  id: string; source: string; target: string; kind: EdgeKind; label: string; relationIds: string[];
  directed?: boolean;             // drawn with an arrow in the native direction
  ends?: [string, string];        // the labels of its two ends, for a plain statement
  paths?: string[];               // a recorded edge: its FHIR reference paths
  records?: FhirRecord[];         // ... and each path's recorded references
}
export interface Graph { nodes: GNode[]; edges: GEdge[] }

export function groupOf(m: Member): Group {
  if (m.role === "patient") return "patient";
  if (m.role === "diagnosis") return "diagnosis";
  if (m.role === "disease_concept") return "disease";
  if (m.role === "observation" || m.role === "bucket") return "results";
  if (m.kind === "medication") return "medication";
  if (m.kind === "measurement_phenotype") return "measurement";
  if (m.kind === "procedure") return "procedure";
  return "phenotype";
}

/** a FHIR path in plain words: "MedicationDispense.authorizingPrescription" -> "authorizing prescription" */
export const fhirName = (path: string) => (path.split(".").pop() ?? path).replace(/\(.*\)$/, "").replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase();

/** a native predicate in plain words: "SNOMED_interprets" -> "interprets", "MEDRT_may_be_treated_by" -> "may be treated by" */
export const predicate = (rel: string) => rel.replace(/^(SNOMED|MEDRT|HPO)_/, "").replace(/^[A-Z]{3}-[A-Z]{3}_/, "").replace(/_/g, " ").toLowerCase();

export const shortLabel = (s: string, n = 34) => {
  const t = s.replace(/ \((substance|disorder|finding|procedure|medicinal product)\)/gi, "");
  return t.length > n ? `${t.slice(0, n - 1)}…` : t;
};

export function edgeKind(e: Edge): EdgeKind | null {
  if (e.rel === "knowledge_relation" || e.relation_ids?.length) return null;     // knowledge: never an edge
  if (e.rel === "fhir_reference") return "between";
  return e.prov === "asserted" ? "record" : "derived";
}

export interface Options {
  results: "grouped" | "all" | "hidden";
  patientLinks: boolean;          // draw patient -> every attribute record edge
  hidden: Set<Group>;
}

const nameOf = predicate;

export function motifGraph(motif: Motif, opts: Options): Graph {
  const members: Member[] = motif.members;
  const edges: Edge[] = motif.edges;
  const byId = new Map(members.map((m) => [m.member_id, m]));
  const nodes = new Map<string, GNode>();
  const alias = new Map<string, string>();           // member id -> drawn node id
  const results = new Set(["observation", "bucket"]);

  for (const m of members) {
    if (results.has(m.role)) continue;
    const group = groupOf(m);
    if (opts.hidden.has(group)) continue;
    if (m.role === "diagnosis") {             // the same recorded diagnosis on several dates: one node, every record kept
      const id = `dx|${m.label ?? m.concept}`;
      const node = nodes.get(id) ?? { id, label: m.label ?? "diagnosis", group, ring: 1, members: [] as Member[] };
      node.members.push(m);
      if (node.members.length > 1) node.badge = String(node.members.length);
      nodes.set(id, node);
      alias.set(m.member_id, id);
      continue;
    }
    nodes.set(m.member_id, {
      id: m.member_id,
      label: m.role === "patient" ? motif.patient_id : m.label ?? m.concept ?? m.role,
      group,
      ring: m.role === "disease_concept" ? 0 : 1,
      members: [m],
    });
    alias.set(m.member_id, m.member_id);
  }

  if (opts.results !== "hidden" && !opts.hidden.has("results")) {
    const target = new Map<string, string>();        // observation -> what it was interpreted as
    for (const e of edges) if (e.rel === "interpreted_as" && byId.has(e.source)) target.set(e.source, e.target);
    for (const m of members) {
      if (m.role !== "observation") continue;
      const to = target.get(m.member_id) ?? "";
      const id = opts.results === "all" ? m.member_id : `results|${to}|${m.concept}`;
      const node = nodes.get(id) ?? { id, label: m.label ?? "result", group: "results" as Group, ring: 2, members: [] as Member[] };
      node.members.push(m);
      nodes.set(id, node);
      alias.set(m.member_id, id);
    }
    for (const n of nodes.values()) {
      if (n.group !== "results") continue;
      const values = n.members.flatMap((m) => m.values ?? []);
      const outside = values.filter((v) => v.bucket && v.bucket !== "within_reference_interval").length;
      n.badge = String(values.length);
      n.label = `${n.members[0].label} · ${values.length === 1 ? `${values[0].value} ${values[0].unit ?? ""}` : `${values.length} results, ${outside} out of range`}`;
    }
  }

  const out = new Map<string, GEdge>();
  for (const e of edges) {
    const source = alias.get(e.source), target = alias.get(e.target);
    const kind = edgeKind(e);
    if (!kind || !source || !target || source === target) continue;
    const attributeEdge = byId.get(e.source)?.role === "patient" && ["attribute", "observation"].includes(byId.get(e.target)?.role ?? "");
    if (attributeEdge && !opts.patientLinks) continue;
    // one drawn edge per vertex pair; a FHIR reference points from the referring resource to the one it references
    // when all its paths read the same way
    const records = ((e.records ?? []) as FhirRecord[]).filter((r) => r.source === "FHIR");
    const paths = [...new Set(records.map((r) => r.path).filter((p): p is string => !!p))];
    const between = kind === "between";
    const subjects = new Set(records.map((r) => (r.subject ? alias.get(r.subject) : undefined) ?? source));
    const [s, t] = between && subjects.size === 1 && [...subjects][0] === target ? [target, source] : [source, target];
    const id = between ? `${[s, t].sort().join("|")}|${kind}` : `${s}|${t}|${kind}`;
    const labels = between ? paths.map(fhirName) : [e.rel.replace(/_/g, " ")];
    const seen = out.get(id);
    if (seen) {
      for (const label of labels) if (!seen.label.split(", ").includes(label)) seen.label += `, ${label}`;
      if (between && (seen.source !== s || subjects.size > 1)) seen.directed = false;
      seen.paths = [...new Set([...(seen.paths ?? []), ...paths])];
      seen.records = [...(seen.records ?? []), ...records];
    } else out.set(id, { id, source: s, target: t, kind, label: labels.join(", "), relationIds: [],
                         directed: between && subjects.size <= 1, ...(paths.length ? { paths, records } : {}) });
  }

  // diseases the anchor references (is a / due to / associated with / parent): beside the motif, never members
  const anchor = members.find((m) => m.role === "disease_concept");
  if (anchor && nodes.has(anchor.member_id) && !opts.hidden.has("related_disease")) {
    for (const l of motif.disease_links ?? []) {
      const id = `ref|${l.other}`;
      if (!nodes.has(id)) nodes.set(id, { id, label: l.other_label, group: "related_disease", ring: 1, members: [], link: l });
      const forward = l.direction.startsWith("disease");
      const [a, b] = forward ? [anchor.member_id, id] : [id, anchor.member_id];
      const key = `${a}|${b}|link`, seen = out.get(key);     // is a + parent between the same two diseases: one arrow, both names
      if (seen) {
        if (!seen.label.split(", ").includes(nameOf(l.relation_type))) seen.label += `, ${nameOf(l.relation_type)}`;
        seen.relationIds.push(...l.relation_ids);
      } else out.set(key, { id: key, source: a, target: b, kind: "link", directed: true, label: nameOf(l.relation_type), relationIds: [...l.relation_ids] });
    }
  }

  // nothing floats: a node whose only drawn link was hidden is tied to the patient (it is a record of the patient)
  const linked = new Set([...out.values()].flatMap((e) => [e.source, e.target]));
  const hub = [...nodes.values()].find((n) => n.group === "patient");
  for (const n of nodes.values()) {
    if (!linked.has(n.id) && hub && hub !== n) {
      out.set(`${hub.id}|${n.id}|record`, { id: `${hub.id}|${n.id}|record`, source: hub.id, target: n.id,
                                           kind: "record", label: "record", relationIds: [] });
    }
  }
  for (const e of out.values()) e.ends = [nodes.get(e.source)?.label ?? "", nodes.get(e.target)?.label ?? ""];
  return { nodes: [...nodes.values()], edges: [...out.values()] };
}

/** every motif of one patient: its anchor diseases, the disease references between them, and the patient-grounded
 *  attributes the motifs share */
export function patientGraph(patient: string, motifs: Motif[]): Graph {
  const nodes = new Map<string, GNode>([["patient", {
    id: "patient", label: patient, group: "patient", ring: 0, members: [],
  }]]);
  const edges = new Map<string, GEdge>();
  const own = new Map(motifs.map((m) => [m.disease_key, `motif|${m.motif_id}`]));     // a disease with a motif of its own
  const diseaseNode = (key: string, label: string, concept: Member | undefined) => {
    const id = own.get(key) ?? `dis|${key}`;
    if (!nodes.has(id)) {
      nodes.set(id, { id, label, group: own.has(key) ? "disease" : "related_disease", ring: 1, members: concept ? [concept] : [] });
      edges.set(`patient|${id}`, { id: `patient|${id}`, source: "patient", target: id, kind: "record",
                                   label: "diagnosis", relationIds: [] });
    }
    return id;
  };
  for (const m of motifs) {
    const d = diseaseNode(m.disease_key, m.disease_label, m.members.find((x) => x.role === "disease_concept"));
    for (const l of m.disease_links ?? []) {         // a reference: shown, never merged
      const t = diseaseNode(l.other, l.other_label, undefined);
      const out = l.direction.startsWith("disease");
      const [s, e] = out ? [d, t] : [t, d];
      const id = `${s}|${e}|${l.relation_type}`;
      edges.set(id, { id, source: s, target: e, kind: "link", directed: l.direction !== "equivalent",
                      label: nameOf(l.relation_type), relationIds: l.relation_ids });
    }
    for (const a of m.members) {
      if (a.role !== "attribute") continue;
      const id = `attr|${a.kind}|${a.concept}`;
      const node = nodes.get(id) ?? { id, label: a.label ?? a.concept ?? "", group: groupOf(a), ring: 2, members: [] };
      node.members.push(a);
      nodes.set(id, node);
      // membership: the attribute is in this disease's motif (why: in the panels, never a drawn predicate)
      edges.set(`${d}|${id}`, { id: `${d}|${id}`, source: d, target: id, kind: "member", label: "in motif",
                               relationIds: a.supporting ?? [] });
    }
  }
  for (const n of nodes.values()) {
    const shared = n.ring === 2 ? new Set(n.members.map((x) => x.member_id)).size : 0;
    if (shared > 1) n.badge = String(shared);
  }
  return { nodes: [...nodes.values()], edges: [...edges.values()] };
}

/** how a motif is named in lists: its anchor disease */
export const motifTitle = (m: Motif) => m.disease_label;
