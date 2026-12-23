// How one motif was built, step by step, read only from the run: the recorded diagnosis and its concept, every member
// with the knowledge that made it a member (explained here, never drawn), the references the patient's record states
// between members, the references to other recorded diseases, and what the motif does not claim. Nothing here is
// computed beyond grouping what the run wrote.
import { GROUPS, fhirName, groupOf, predicate, shortLabel } from "../graph/build";
import type { FhirRecord, Member, Motif, Relation } from "../types";
import { Chip, words } from "./ui";

const SYSTEM: Record<string, string> = {
  "http://snomed.info/sct": "SNOMED CT", "http://hl7.org/fhir/sid/icd-9-cm": "ICD-9-CM", "http://hl7.org/fhir/sid/icd-10-cm": "ICD-10-CM",
};
const MAPPING: Record<string, string> = {
  exact: "the recorded code is a cross-reference of a knowledge-graph disease node (exact)",
  equivalent: "the recorded code and a knowledge-graph disease node share one verified UMLS concept (equivalent)",
  record_code: "no knowledge-graph node is an identity for it, so the recorded code's own concept is used",
};

export interface Statement {
  record: Relation;
  subject: Member | undefined;
  object: Member | undefined;
  bothWays: boolean;              // the source states it twice (its inverse row): one fact, not two
}

/** why each attribute is in the motif: the matched knowledge statements of its ``supporting`` (one per fact, a
 *  source's inverse row folded into the statement it mirrors). Membership evidence, never a drawn edge. */
export function statements(motif: Motif, related: Relation[]): Map<string, Statement[]> {
  const anchor = motif.members.find((m) => m.role === "disease_concept");
  const byId = new Map(related.map((r) => [r.relation_id, r]));
  const out = new Map<string, Statement[]>();
  for (const a of motif.members) {
    const ids = new Set(a.supporting ?? []);
    const folded = new Set<string>(), list: Statement[] = [];
    for (const id of a.supporting ?? []) {
      const r = byId.get(id);
      if (!r || folded.has(id)) continue;
      const mirror = r.reciprocal_of && ids.has(r.reciprocal_of) ? r.reciprocal_of : null;
      if (mirror) folded.add(mirror);
      const forward = r.direction.startsWith("disease");
      list.push({ record: r, subject: forward ? anchor : a, object: forward ? a : anchor, bothWays: !!mirror });
    }
    if (list.length) out.set(a.member_id, list);
  }
  return out;
}

/** one recorded FHIR reference path between two members, as the resources state it */
export interface Reference { path: string; subject: Member | undefined; object: Member | undefined; assertions: [string, string][] }

/** the patient's recorded references between two members (``fhir_reference`` edges) */
export function references(motif: Motif): Reference[] {
  const byId = new Map(motif.members.map((m) => [m.member_id, m]));
  return motif.edges.filter((e) => e.rel === "fhir_reference").flatMap((e) => (e.records ?? []) as FhirRecord[])
    .map((r) => ({ path: r.path, subject: byId.get(r.subject ?? ""), object: byId.get(r.object ?? ""), assertions: r.assertions }));
}

/** the part of a source's evidence that says why it counts, kept as the source wrote it */
export function why(r: { evidence: string[] }): string {
  const text = r.evidence[0] ?? "";
  const decision = text.match(/decision: (.*)$/);
  if (decision) return decision[1];
  const row = text.match(/DIS-PHE row \d+: ([^;]+); aspect ([^;]+); references ([^;]+)/);
  if (row) return `curated phenotype annotation (${row[1]}, aspect ${row[2]}, ${row[3]})`;
  const drugbank = text.match(/references [^;]*; (.+)$/);
  if (drugbank) return drugbank[1];
  // SNOMED CT definitions: keep the terms, drop the identifiers and the |pipes| around them
  return text.replace(/\s*\(definition of the concepts, not a statement about this patient\)/, "")
    .replace(/\b\d{6,}\s*\|([^|]+)\|/g, "$1").replace(/\s+/g, " ").trim();
}

const name = (m: Member | undefined, motif: Motif) =>
  m?.role === "disease_concept" ? motif.disease_label : shortLabel(m?.label ?? m?.concept ?? "?", 60);

export function Sentence({ s, motif }: { s: Statement; motif: Motif }) {
  return (
    <span className="sentence">
      <b>{name(s.subject, motif)}</b> <u>{predicate(s.record.relation_type ?? "")}</u> <b>{name(s.object, motif)}</b>
      <small className="muted"> · {s.record.source}{s.bothWays ? " (stated in both directions)" : ""}{s.record.match && s.record.match !== "exact" ? ` · ${words(s.record.match)}` : ""}</small>
    </span>
  );
}

export function ReferenceSentence({ r, motif }: { r: Reference; motif: Motif }) {
  return (
    <span className="sentence">
      <b>{name(r.subject, motif)}</b> <u>{fhirName(r.path)}</u> <b>{name(r.object, motif)}</b>
      <small className="muted"> · FHIR <code>{r.path}</code> · {r.assertions.length} recorded reference{r.assertions.length === 1 ? "" : "s"}</small>
    </span>
  );
}

function times(m: Member) {
  const n = m.source_fact_ids?.length ?? 0;
  return n ? `recorded ${n}×` : "recorded";
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** how often each FHIR path is stated on the motif's edges of one kind */
function pathCounts(motif: Motif, keep: (rel: string) => boolean): [string, number][] {
  const out = new Map<string, number>();
  for (const e of motif.edges) {
    if (e.prov !== "asserted" || !keep(e.rel)) continue;
    for (const r of (e.records ?? []) as FhirRecord[]) if (r.source === "FHIR") out.set(r.path, (out.get(r.path) ?? 0) + r.assertions.length);
  }
  return [...out].sort((a, b) => b[1] - a[1]);
}

export function Reasoning({ motif, related, onPick }: {
  motif: Motif; related: Relation[]; onPick?: (memberId: string) => void;
}) {
  const toAnchor = statements(motif, related);
  const between = references(motif);
  const diagnoses = motif.members.filter((m) => m.role === "diagnosis");
  const attrs = motif.members.filter((m) => m.role === "attribute")
    .sort((a, b) => groupOf(a).localeCompare(groupOf(b)) || (a.label ?? "").localeCompare(b.label ?? ""));
  const codes = [...new Set(motif.disease_codes.map((c) => { const [s, v] = c.split("|"); return SYSTEM[s] ? `${SYSTEM[s]} ${v}` : ""; }).filter(Boolean))];
  const stays = (motif.source_stay_ids ?? []).filter(Boolean).length;
  const unsupported = related.filter((r) => !r.matched);
  const reasons = Object.entries(unsupported.reduce<Record<string, number>>((acc, r) => { acc[r.reason] = (acc[r.reason] ?? 0) + 1; return acc; }, {}))
    .sort((a, b) => b[1] - a[1]).slice(0, 3);
  const links = motif.disease_links ?? [];
  // what the record holds for this motif
  const meds = attrs.filter((a) => a.kind === "medication");
  const medRecords = meds.reduce((n, a) => n + (a.source_fact_ids?.length ?? 0), 0);
  const values = motif.members.filter((m) => m.role === "observation").flatMap((m) => m.values ?? []);
  const outside = values.filter((v) => v.bucket && v.bucket !== "within_reference_interval").length;
  const findings = attrs.filter((a) => a.kind === "measurement_phenotype");
  // how the graph is built
  const toPatient = pathCounts(motif, (rel) => rel.startsWith("has_"));
  const internal = motif.members.reduce((n, m) => n + (m.internal_references ?? []).reduce((k, r) => k + r.assertions.length, 0), 0);
  const structural = motif.edges.filter((e) => e.prov !== "asserted").length;
  const toDiagnosis = between.some((r) => [r.subject?.role, r.object?.role].includes("diagnosis"));
  return (
    <ol className="steps">
      <li>
        <span className="stage">Stage 1 · patient record</span>
        <h5>What the patient's record states</h5>
        <p><b>{[...new Set(diagnoses.map((d) => d.label))].join(" / ")}</b> is recorded {diagnoses.length}×
          {stays ? ` in ${plural(stays, "hospital stay")}` : ""}{codes.length ? ` (${codes.join(", ")})` : ""}.</p>
        <p className="muted">
          {meds.length > 0 && <>{plural(medRecords, "medication record")} ({plural(meds.length, "medication")}). </>}
          {values.length > 0 && <>{plural(values.length, "lab result")}, each marked low / normal / high against the lab's own range
            ({outside} outside it); the mark is a number only and never creates a finding. </>}
          Every record is read as the FHIR bundle states it, with its references to other resources.</p>
      </li>
      <li>
        <span className="stage">Stage 2 · concept resolution</span>
        <h5>What the records mean</h5>
        <p className="muted">The diagnosis is resolved to the concept <b>{motif.disease_label}</b>: {MAPPING[motif.disease_mapping] ?? words(motif.disease_mapping)}.
          This disease is the anchor; the motif is built around it.
          {meds.length > 0 && " Each medication record is resolved to its ingredients, and records with the same ingredients become one member."}
          {findings.length > 0 && " A lab finding is the data provider's own interpretation of a result, kept only when it agrees with the low / normal / high mark."}</p>
      </li>
      <li>
        <span className="stage">Stage 3 · identification</span>
        <h5>Why these records are members</h5>
        <p className="muted">A record joins the motif only when a biomedical knowledge source relates its concept to {motif.disease_label}.
          This decides membership; it is general knowledge about the two concepts, not a link recorded for this patient, so it is
          never drawn as a line.</p>
        <ul className="story">
          {attrs.map((a) => {
            const g = groupOf(a);
            const ss = toAnchor.get(a.member_id) ?? [];
            return (
              <li key={a.member_id}>
                <button onClick={() => onPick?.(a.member_id)} title="show it in the graph">
                  <i style={{ "--node": GROUPS[g].color } as React.CSSProperties} />
                  <span><b>{shortLabel(a.label ?? "", 90)}</b> <small className="muted">{GROUPS[g].label.toLowerCase()} · {times(a)}</small></span>
                  {ss.map((s) => (
                    <span key={s.record.relation_id} className="rel"><Sentence s={s} motif={motif} />
                      {why(s.record) && <span className="why">{shortLabel(why(s.record), 170)}</span>}</span>
                  ))}
                </button>
              </li>
            );
          })}
        </ul>
        <p className="muted">{unsupported.length
          ? <>{plural(unsupported.length, "other knowledge statement")} about this disease and the patient's records {unsupported.length === 1 ? "was" : "were"} checked
            and did not support membership{reasons.length > 0 && <>: {reasons.map(([r, n], i) => <Chip key={i} tone="neutral">{n} × {shortLabel(r, 60)}</Chip>)}</>}</>
          : "No other knowledge about this disease and the patient's records was found."}</p>
      </li>
      <li>
        <span className="stage">Stage 4 · construction</span>
        <h5>How the graph is drawn: only what the record links</h5>
        <p className="muted">The members above are joined by the references their FHIR resources state, nothing else: no shared
          encounter, date or code is a link, and nothing is inferred.</p>
        <ul className="plain claims">
          <li><b>{plural(toPatient.reduce((n, [, k]) => n + k, 0), "reference")}</b> to the patient (grey lines):{" "}
            {toPatient.map(([path, n]) => <Chip key={path} tone="neutral">{n} × {path}</Chip>)}</li>
          <li>{between.length
            ? <><b>{plural(between.length, "reference path")}</b> between two members (pink lines):</>
            : <>No reference between two members: they are linked only through the patient.</>}
            {between.length > 0 && (
              <ul className="plain between">
                {between.slice(0, 20).map((r, i) => (
                  <li key={i}>
                    <button className="link" onClick={() => r.subject && onPick?.(r.subject.member_id)} title="show it in the graph">
                      <ReferenceSentence r={r} motif={motif} />
                    </button>
                  </li>
                ))}
                {between.length > 20 && <li className="muted">first 20 of {between.length}</li>}
              </ul>
            )}</li>
          {internal > 0 && <li>{plural(internal, "reference")} within one member (e.g. an administration to its own order): kept as
            that member's provenance, not drawn.</li>}
          {!toDiagnosis && <li>No line joins the disease and a member: no resource in this record refers to the diagnosis (the record
            states no reason for a medication).</li>}
          {structural > 0 && <li>{plural(structural, "dotted line")}: SemGen's own steps (diagnosis → concept, result → mark → finding),
            not relationships the record states.</li>}
        </ul>
      </li>
      {links.length > 0 && (
        <li>
          <span className="stage">References</span>
          <h5>Other recorded diseases it refers to</h5>
          <ul className="plain">{links.map((l, i) => (
            <li key={i}><b>{l.direction.startsWith("disease") ? motif.disease_label : l.other_label}</b> <u>{predicate(l.relation_type)}</u>{" "}
              <b>{l.direction.startsWith("disease") ? l.other_label : motif.disease_label}</b> <small className="muted">· {l.source}</small></li>))}
          </ul>
          <p className="muted">References only (orange dashed boxes): the diseases are not merged and their records stay out of this motif.</p>
        </li>
      )}
      <li>
        <span className="stage">Limits</span>
        <h5>What this motif does not claim</h5>
        <ul className="plain claims">
          <li>Membership is general biomedical knowledge about the concepts, not a fact recorded for this patient.</li>
          <li>It does not say why a drug was given or what caused a finding.</li>
          <li>A research candidate, not a clinically validated finding.</li>
        </ul>
      </li>
    </ol>
  );
}

/** the line above a motif's graph: what it is, from which record, and what it holds */
export function MotifBanner({ motif }: { motif: Motif }) {
  const between = motif.edges.filter((e) => e.rel === "fhir_reference").length;
  const attrs = motif.members.filter((m) => m.role === "attribute");
  const by = attrs.reduce<Record<string, number>>((acc, a) => { const g = groupOf(a); acc[g] = (acc[g] ?? 0) + 1; return acc; }, {});
  const codes = [...new Set(motif.disease_codes.map((c) => { const [s, v] = c.split("|"); return SYSTEM[s] ? `${SYSTEM[s]} ${v}` : ""; }).filter(Boolean))];
  const dx = motif.members.filter((m) => m.role === "diagnosis").length;
  return (
    <div className="banner">
      <div>
        <span className="kicker">Motif of {motif.patient_id}</span>
        <h2>{motif.disease_label}</h2>
        <span className="muted">diagnosis recorded {dx}×{codes.length ? ` · ${codes.join(" · ")}` : ""} · {words(motif.disease_mapping)}</span>
      </div>
      <div className="counts">
        {Object.entries(by).sort().map(([g, n]) => (
          <span key={g} className="count"><i style={{ "--node": GROUPS[g as keyof typeof GROUPS].color } as React.CSSProperties} />
            <b>{n}</b> {GROUPS[g as keyof typeof GROUPS].label.toLowerCase()}</span>
        ))}
        {between > 0 && <span className="count"><i className="line between" /><b>{between}</b> recorded link{between === 1 ? "" : "s"} between members</span>}
        {(motif.disease_links?.length ?? 0) > 0 && <span className="count"><i className="line link" /><b>{motif.disease_links!.length}</b> referenced disease{motif.disease_links!.length === 1 ? "" : "s"}</span>}
      </div>
    </div>
  );
}
