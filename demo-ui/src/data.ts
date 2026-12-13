// Reading a run: the CLI's files (`motifs.jsonl`, ...), or the API's single result object with the same sections.
import type { Candidate, ContextPattern, Derived, Motif, PatientContext, PatientRecord, PatientRow, Relation, Run } from "./types";

export const SECTIONS = ["run_header", "report", "patients", "candidates", "motifs", "reduced_motifs", "relations",
  "derived_facts", "patient_records", "encounter_context", "context_patterns"] as const;
export type Sections = Partial<Record<(typeof SECTIONS)[number], any>>;

export const key = (patient: string, disease: string) => `${patient}\u001f${disease}`;

// the patient context file is large: its lines are kept as text and a patient's line is parsed when first opened
const LAZY = new Set(["encounter_context.jsonl"]);

export function parseSection(name: string, text: string): any {
  if (LAZY.has(name)) return text.split("\n").filter((l) => l.trim());
  if (name.endsWith(".jsonl")) return text.split("\n").filter((l) => l.trim()).map((l) => JSON.parse(l));
  return JSON.parse(text);
}

/** files by name -> sections; a single result object (API download) is spread into its sections */
export function sectionsFromFiles(files: { name: string; text: string }[]): Sections {
  const out: Sections = {};
  for (const { name, text } of files) {
    const stem = name.replace(/\.(jsonl|json)$/, "");
    const value = parseSection(name, text);
    // a whole API result carries the motif list (report.json also has a "motifs" key, but it is a count)
    if (value && !Array.isArray(value) && Array.isArray(value.motifs)) Object.assign(out, value);
    else if ((SECTIONS as readonly string[]).includes(stem)) (out as any)[stem] = value;
  }
  return out;
}

function group<T>(rows: T[], by: (r: T) => string): Map<string, T[]> {
  const m = new Map<string, T[]>();
  for (const r of rows) {
    const k = by(r);
    (m.get(k) ?? m.set(k, []).get(k)!).push(r);
  }
  return m;
}

export function buildRun(s: Sections): Run {
  if (!s.motifs) throw new Error("no motifs section: load motifs.jsonl (and the other run files) or an API result");
  const motifs = s.motifs as Motif[];
  const relations = (s.relations ?? []) as Relation[];
  let patients = (s.patients ?? []) as PatientRow[];
  if (!patients.length) {
    patients = [...new Set(motifs.map((m) => m.patient_id))].sort().map((id) => ({
      patient_id: id, graph: { facts_by_kind: {}, encounters: 0, stays: 0 },
      motifs: motifs.filter((m) => m.patient_id === id).length, candidates: 0, candidates_by_status: {},
    }));
  }
  return {
    header: s.run_header ?? {},
    report: s.report ?? {},
    patients,
    motifs: group(motifs, (m) => m.patient_id),
    reduced: new Map((s.reduced_motifs ?? []).map((m: any) => [m.motif_id, m])),
    relations: new Map(relations.map((r) => [r.relation_id, r])),
    candidates: group((s.candidates ?? []) as Candidate[], (c) => c.patient_id),
    byDisease: group(relations, (r) => key(r.patient_id, r.disease_key)),
    records: new Map(((s.patient_records ?? []) as PatientRecord[]).map((r) => [r.patient_id, r])),
    derived: group((s.derived_facts ?? []) as Derived[], (d) => d.patient_id ?? ""),
    context: lazyContext(s.encounter_context ?? []),
    patterns: group((s.context_patterns ?? []) as ContextPattern[], (p) => p.patient_id),
  };
}

/** patient -> context row; rows are text lines (bundled files) or objects (an API result), parsed once when asked */
function lazyContext(rows: (string | PatientContext)[]): (patient: string) => PatientContext | null {
  const raw = new Map<string, string | PatientContext>();
  for (const r of rows) {
    const id = typeof r === "string" ? /"patient_id":"([^"]+)"/.exec(r)?.[1] : r.patient_id;
    if (id) raw.set(id, r);
  }
  const parsed = new Map<string, PatientContext>();
  return (patient) => {
    if (parsed.has(patient)) return parsed.get(patient)!;
    const r = raw.get(patient);
    if (r === undefined) return null;
    const row = typeof r === "string" ? (JSON.parse(r) as PatientContext) : r;
    parsed.set(patient, row);
    return row;
  };
}

/** a run copied into `public/run/` is loaded on start; null when there is none */
export async function loadBundled(onProgress: (name: string) => void): Promise<Run | null> {
  const files: { name: string; text: string }[] = [];
  for (const stem of SECTIONS) {
    const name = stem === "run_header" || stem === "report" ? `${stem}.json` : `${stem}.jsonl`;
    onProgress(name);
    const r = await fetch(`/run/${name}`);
    const text = r.ok ? await r.text() : "";
    if (!text || text.startsWith("<")) {         // the dev server answers a missing file with the app page
      if (stem === "motifs") return null;
      continue;
    }
    files.push({ name, text });
  }
  return buildRun(sectionsFromFiles(files));
}
