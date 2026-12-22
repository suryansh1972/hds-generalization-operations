// How one motif was built, step by step, read only from the run: the recorded diagnosis and its concept, every member
// with the knowledge statement that ties it to the disease, the statements between members, the references to other
// recorded diseases, and what the motif does not claim. Nothing here is computed beyond grouping what the run wrote.
import { GROUPS, groupOf, predicate, shortLabel } from "../graph/build";
import type { EdgeRecord, Member, Motif, Relation } from "../types";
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
  record: EdgeRecord;
  subject: Member | undefined;
  object: Member | undefined;
  bothWays: boolean;              // the source states it twice (its inverse row): one fact, not two
  membership: boolean;            // it is why the member is in the motif (in the member's ``supporting``); else projected
}

/** the knowledge statements of a motif, one per fact (a source's inverse row folded into the statement it mirrors) */
export function statements(motif: Motif): { toAnchor: Map<string, Statement[]>; between: Statement[][] } {
  const byId = new Map(motif.members.map((m) => [m.member_id, m]));
  const anchor = motif.members.find((m) => m.role === "disease_concept");
  const supporting = new Set(motif.members.flatMap((m) => m.supporting ?? []));
  const toAnchor = new Map<string, Statement[]>(), between: Statement[][] = [];
  for (const e of motif.edges) {
    const records = e.records ?? [];
    if (!records.length) continue;
    const ids = new Set(records.map((r) => r.relation_id));
    const out: Statement[] = [];
    const folded = new Set<string>();
    for (const r of records) {
      if (folded.has(r.relation_id)) continue;
      const mirror = r.reciprocal_of && ids.has(r.reciprocal_of) ? r.reciprocal_of : null;
      if (mirror) folded.add(mirror);
      const forward = r.direction.startsWith("disease");
      const [s, o] = r.subject && r.object ? [r.subject, r.object]
        : forward ? [anchor?.member_id ?? e.source, e.source === anchor?.member_id ? e.target : e.source]
          : [e.source === anchor?.member_id ? e.target : e.source, anchor?.member_id ?? e.target];
      out.push({ record: { ...r, relation_type: r.relation_type ?? e.rel }, subject: byId.get(s), object: byId.get(o), bothWays: !!mirror,
        membership: supporting.has(r.relation_id) });
    }
    const ends = [byId.get(e.source), byId.get(e.target)];
    if (ends.some((m) => m?.role === "disease_concept")) {
      const attr = ends.find((m) => m?.role === "attribute");
      if (attr) toAnchor.set(attr.member_id, [...(toAnchor.get(attr.member_id) ?? []), ...out]);
    } else between.push(out);
  }
  return { toAnchor, between };
}

/** the part of a source's evidence that says why it counts, kept as the source wrote it */
export function why(r: EdgeRecord): string {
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

function times(m: Member) {
  const n = m.source_fact_ids?.length ?? 0;
  return n ? `recorded ${n}×` : "recorded";
}

export function Reasoning({ motif, related, onPick }: {
  motif: Motif; related: Relation[]; onPick?: (memberId: string) => void;
}) {
  const { toAnchor, between } = statements(motif);
  const diagnoses = motif.members.filter((m) => m.role === "diagnosis");
  const attrs = motif.members.filter((m) => m.role === "attribute")
    .sort((a, b) => groupOf(a).localeCompare(groupOf(b)) || (a.label ?? "").localeCompare(b.label ?? ""));
  const codes = [...new Set(motif.disease_codes.map((c) => { const [s, v] = c.split("|"); return SYSTEM[s] ? `${SYSTEM[s]} ${v}` : ""; }).filter(Boolean))];
  const stays = (motif.source_stay_ids ?? []).filter(Boolean).length;
  const unsupported = related.filter((r) => !r.matched);
  const reasons = Object.entries(unsupported.reduce<Record<string, number>>((acc, r) => { acc[r.reason] = (acc[r.reason] ?? 0) + 1; return acc; }, {}))
    .sort((a, b) => b[1] - a[1]).slice(0, 3);
  const links = motif.disease_links ?? [];
  return (
    <ol className="steps">
      <li>
        <h5>The patient's recorded diagnosis</h5>
        <p><b>{[...new Set(diagnoses.map((d) => d.label))].join(" / ")}</b> is recorded {diagnoses.length}×
          {stays ? ` in ${stays} hospital stay${stays === 1 ? "" : "s"}` : ""}{codes.length ? ` (${codes.join(", ")})` : ""}.</p>
        <p className="muted">It is resolved to the concept <b>{motif.disease_label}</b>: {MAPPING[motif.disease_mapping] ?? words(motif.disease_mapping)}.
          This disease is the anchor; the motif is built around it.</p>
      </li>
      <li>
        <h5>Why these are in the motif</h5>
        <p className="muted">Each of the patient's own records below is tied to {motif.disease_label} by a knowledge statement about the two
          concepts. Nothing the patient has no record of is added. A line marked <i>also known</i> is further knowledge about the same
          two concepts: it did not decide membership.</p>
        <ul className="story">
          {attrs.map((a) => {
            const g = groupOf(a);
            const ss = toAnchor.get(a.member_id) ?? [];
            return (
              <li key={a.member_id}>
                <button onClick={() => onPick?.(a.member_id)} title="show it in the graph">
                  <i style={{ "--node": GROUPS[g].color } as React.CSSProperties} />
                  <span><b>{shortLabel(a.label ?? "", 90)}</b> <small className="muted">{GROUPS[g].label.toLowerCase()} · {times(a)}</small></span>
                  {ss.filter((s) => s.membership).map((s) => (
                    <span key={s.record.relation_id} className="rel"><Sentence s={s} motif={motif} />
                      {why(s.record) && <span className="why">{shortLabel(why(s.record), 170)}</span>}</span>
                  ))}
                  {ss.filter((s) => !s.membership).map((s) => (
                    <span key={s.record.relation_id} className="rel also"><small className="muted">also known, not why it is here: </small>
                      <Sentence s={s} motif={motif} /></span>
                  ))}
                </button>
              </li>
            );
          })}
        </ul>
      </li>
      <li>
        <h5>How the members relate to each other</h5>
        {between.length ? (
          <>
            <p className="muted">Direct knowledge statements between two records already in the motif (pink dashed arcs). They add
              connections, never members.</p>
            <ul className="plain between">
              {between.slice(0, 20).map((ss, i) => (
                <li key={i}>
                  <button className="link" onClick={() => ss[0].subject && onPick?.(ss[0].subject.member_id)} title="show it in the graph">
                    {ss.map((s) => <div key={s.record.relation_id}><Sentence s={s} motif={motif} />
                      {why(s.record) && <div className="why">{shortLabel(why(s.record), 170)}</div>}</div>)}
                  </button>
                </li>
              ))}
            </ul>
            {between.length > 20 && <p className="muted">first 20 of {between.length}</p>}
          </>
        ) : <p className="muted">No knowledge source states a direct relationship between two members of this motif.</p>}
      </li>
      {links.length > 0 && (
        <li>
          <h5>Other recorded diseases it refers to</h5>
          <ul className="plain">{links.map((l, i) => (
            <li key={i}><b>{l.direction.startsWith("disease") ? motif.disease_label : l.other_label}</b> <u>{predicate(l.relation_type)}</u>{" "}
              <b>{l.direction.startsWith("disease") ? l.other_label : motif.disease_label}</b> <small className="muted">· {l.source}</small></li>))}
          </ul>
          <p className="muted">References only (orange dashed boxes): the diseases are not merged and their records stay out of this motif.</p>
        </li>
      )}
      <li>
        <h5>What this motif does not claim</h5>
        <ul className="plain claims">
          <li>Every statement is general biomedical knowledge about the concepts, not a fact recorded for this patient.</li>
          <li>It does not say why a drug was given, what caused a finding, or that an interaction happened.</li>
          <li>{unsupported.length
            ? <>{unsupported.length} other knowledge statement{unsupported.length === 1 ? " was" : "s were"} checked and did not support a match
              {reasons.length > 0 && <>: {reasons.map(([r, n], i) => <Chip key={i} tone="neutral">{n} × {shortLabel(r, 60)}</Chip>)}</>}</>
            : "No other knowledge about this disease and the patient's records was found."}</li>
        </ul>
      </li>
    </ol>
  );
}

/** the line above a motif's graph: what it is, from which record, and what it holds */
export function MotifBanner({ motif }: { motif: Motif }) {
  const { between, toAnchor } = statements(motif);
  const inferred = [...toAnchor.values()].flat().filter((s) => !s.membership).length;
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
        {between.length > 0 && <span className="count"><i className="line between" /><b>{between.length}</b> inferred between members</span>}
        {inferred > 0 && <span className="count"><i className="line also" /><b>{inferred}</b> inferred with the disease</span>}
        {(motif.disease_links?.length ?? 0) > 0 && <span className="count"><i className="line link" /><b>{motif.disease_links!.length}</b> referenced disease{motif.disease_links!.length === 1 ? "" : "s"}</span>}
      </div>
    </div>
  );
}
