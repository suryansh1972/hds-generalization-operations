// What is behind a node, an edge or the whole motif: recorded events and values, the matched knowledge relationships
// with their native predicate, direction, source and knowledge ids, and the unsupported matches kept for coverage.
// Everything comes from the run files.
import type { GEdge, GNode } from "../graph/build";
import { GROUPS, groupOf, predicate, shortLabel } from "../graph/build";
import type { Coding, DiseaseLink, Derived, EdgeRecord, Member, Motif, Relation } from "../types";
import { Reasoning, Sentence, statements, why } from "./Reasoning";
import { Chip, Facts, Section, words } from "./ui";

const day = (t: string | null | undefined) => (t ? t.slice(0, 10) : "no time");

export function RelationCard({ r }: { r: Relation }) {
  return (
    <li className="relation">
      <div>
        <Chip tone={r.matched ? "ok" : "neutral"}>{r.matched ? "matched" : "unsupported"}</Chip>
        <b>{words(r.relation_type)}</b> <span className="muted">· {r.source} · {r.direction.replace(/_/g, " ")}{r.match !== "exact" && ` · ${words(r.match)}`}</span>
      </div>
      {r.reason && <div className="reason">{r.reason}</div>}
      {r.source_ids?.length > 0 && <div className="muted">{r.source_ids.slice(0, 4).join(" · ")}</div>}
      {r.evidence.slice(0, 3).map((e, i) => <div key={i} className="evidence">{e}</div>)}
    </li>
  );
}

/** one relation behind a knowledge edge: the source's own statement, its ids and the mapping that connected the patient's concept */
function EdgeRecordCard({ r }: { r: EdgeRecord }) {
  return (
    <li className="relation">
      <div>{r.relation_type && <span className="pred">{predicate(r.relation_type)}</span>} <b>{r.source}</b> <span className="muted">· {r.direction.replace(/_/g, " ")}{r.match !== "exact" && ` · ${words(r.match)}`}
        {r.ingredient ? ` · ingredient ${r.ingredient}` : ""}</span></div>
      {r.reciprocal_of && <div className="muted">the source's inverse row of the same statement (not a second fact)</div>}
      <div className="muted">{r.source_ids.join(" · ")}</div>
      {(r.frequency?.length ?? 0) > 0 && <div className="muted">frequency as stated: {r.frequency!.join(", ")}</div>}
      {r.evidence.slice(0, 3).map((e, i) => <div key={i} className="evidence">{e}</div>)}
      {(r.mapping_evidence?.length ?? 0) > 0 && <div className="muted">mapping: {r.mapping_evidence!.slice(0, 4).join(" · ")}</div>}
      <div className="muted">{r.occurrence_fact_ids.length} recorded occurrence{r.occurrence_fact_ids.length === 1 ? "" : "s"}</div>
    </li>
  );
}

/** values over time against the laboratory's reference interval, one chart per test and unit */
export function ValueChart({ label, values }: { label: string; values: any[] }) {
  const pts = values.filter((v) => typeof v.value === "number").sort((a, b) => String(a.time).localeCompare(String(b.time)));
  if (!pts.length) return null;
  const W = 300, H = 90, P = 6;
  const bounds = pts.flatMap((v) => [v.value, v.range_low, v.range_high]).filter((n) => typeof n === "number") as number[];
  const lo = Math.min(...bounds), hi = Math.max(...bounds), span = hi - lo || 1;
  const x = (i: number) => (pts.length === 1 ? W / 2 : P + (i * (W - 2 * P)) / (pts.length - 1));
  const y = (v: number) => H - P - ((v - lo) / span) * (H - 2 * P);
  const range = pts.find((v) => v.range_low != null || v.range_high != null);
  return (
    <figure className="chart">
      <figcaption>
        <b>{label}</b> <span className="muted">{pts.length} value{pts.length > 1 ? "s" : ""}{pts[0].unit ? "" : " · unitless"}
          {range && ` · reference ${range.range_low ?? "…"}–${range.range_high ?? "…"}`}</span>
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${label} over time`}>
        {range && <rect className="band" x={0} width={W} y={y(range.range_high ?? hi)}
                        height={Math.max(1, y(range.range_low ?? lo) - y(range.range_high ?? hi))} />}
        {pts.length > 1 && <polyline points={pts.map((v, i) => `${x(i)},${y(v.value)}`).join(" ")} />}
        {pts.map((v, i) => (
          <circle key={i} cx={x(i)} cy={y(v.value)} r={pts.length > 80 ? 1.6 : 2.8}
                  className={v.bucket && v.bucket !== "within_reference_interval" ? "out" : ""}>
            <title>{`${v.value} ${v.unit ?? ""} · ${v.time ?? "no time"} · ${words(v.bucket ?? "not bucketed")}`}</title>
          </circle>
        ))}
      </svg>
      <div className="axis muted"><span>{day(pts[0].time)}</span><span>{day(pts[pts.length - 1].time)}</span></div>
    </figure>
  );
}

function valuesByTest(members: Member[]) {
  const by = new Map<string, any[]>();
  for (const m of members) {
    for (const v of m.values ?? []) {
      const k = `${m.label}${v.unit ? ` (${v.unit})` : ""}`;
      (by.get(k) ?? by.set(k, []).get(k)!).push(v);
    }
  }
  return [...by.entries()];
}

function MedicationDetail({ m }: { m: Member }) {
  const events = m.values ?? [];
  const kinds = events.reduce<Record<string, number>>((acc, v) => {
    const k = String(v.resource_type).replace("Medication", "").toLowerCase();
    acc[k] = (acc[k] ?? 0) + 1;
    return acc;
  }, {});
  return (
    <>
      <Section title="Ingredients" count={m.components?.length} open>
        <ul className="plain">
          {(m.components ?? []).map((c) => (
            <li key={c.code}>
              <b>{c.label ?? c.code}</b>
              <div className="muted">SNOMED {c.code}{c.kg_drug && ` · KG ${c.kg_drug_label ?? c.kg_drug}`} · {words(c.mapping)}
                {c.base_code && ` · base: ${c.base_label ?? c.base_code}`}</div>
            </li>
          ))}
        </ul>
      </Section>
      <Section title="Recorded products" count={m.products?.length}>
        <ul className="plain">
          {(m.products ?? []).map((p, i) => (
            <li key={i}>{p.text ?? p.codes.map((c: string) => c.split("|")[1]).join(", ")}
              <div className="muted">{p.events} event{p.events > 1 ? "s" : ""}</div></li>
          ))}
        </ul>
      </Section>
      <Section title="Events" count={events.length}>
        <div className="muted">{Object.entries(kinds).map(([k, n]) => `${n} ${k}`).join(" · ")}</div>
        <table>
          <thead><tr><th>date</th><th>event</th><th>dose</th><th>route</th></tr></thead>
          <tbody>
            {events.slice(0, 100).map((v) => (
              <tr key={v.fact_id} title={v.dose_text ?? ""}>
                <td>{day(v.time)}</td><td>{String(v.resource_type).replace("Medication", "")}</td>
                <td>{v.dose != null ? `${v.dose} ${v.dose_unit ?? ""}` : "–"}</td><td>{v.route ?? "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {events.length > 100 && <div className="muted">first 100 of {events.length}</div>}
      </Section>
    </>
  );
}

const SYSTEM: Record<string, string> = {
  "http://snomed.info/sct": "SNOMED CT", "http://hl7.org/fhir/sid/icd-9-cm": "ICD-9-CM", "http://hl7.org/fhir/sid/icd-10-cm": "ICD-10-CM",
  "http://loinc.org": "LOINC", "http://www.nlm.nih.gov/research/umls/rxnorm": "RxNorm", "http://hl7.org/fhir/sid/ndc": "NDC",
  "http://purl.obolibrary.org/obo/hp.owl": "HPO", "http://www.cms.gov/Medicare/Coding/ICD10": "ICD-10-PCS",
};
const systemName = (s: string) => SYSTEM[s] ?? s.split("/").pop() ?? s;

/** the record's own codes first, then what HDS added and how far it may be used */
export function Codings({ codings }: { codings: Coding[] }) {
  const rows = [...codings].sort((a, b) => Number(a.source !== "record") - Number(b.source !== "record") || a.system.localeCompare(b.system));
  const tone = (c: Coding) => (c.source === "record" || c.eligibility === "reasoning" ? "ok" : c.eligibility === "excluded" ? "bad" : "warn");
  return (
    <Section title="Codes (record and HDS)" count={rows.length} open={rows.length <= 8}>
      <ul className="plain">{rows.slice(0, 40).map((c) => (
        <li key={`${c.system}|${c.code}|${c.source}|${c.relation}`} title={[c.rule, ...(c.verification ?? [])].filter(Boolean).join(" · ")}>
          <b>{systemName(c.system)} {c.code}</b>{" "}
          <Chip tone={tone(c)}>{c.source === "record" ? "record" : words(c.relation)}</Chip>
          <div className="muted">{c.source === "record" ? c.display ?? "" : `${words(c.source)} · ${words(c.eligibility)}`}</div>
        </li>))}</ul>
      {rows.length > 40 && <div className="muted">first 40 of {rows.length}</div>}
    </Section>
  );
}

/** what the coded build's derived statements say about this member, and whether the record shows it */
export function Longitudinal({ rows, title = "Over time (derived)" }: { rows: Derived[]; title?: string }) {
  return (
    <Section title={title} count={rows.length} open={rows.length <= 6}>
      <ul className="plain">{rows.slice(0, 40).map((d) => (
        <li key={d.derived_id}>
          <b>{d.kind}</b> <Chip tone={d.status === "verified" ? "ok" : d.status === "conflicting" ? "bad" : "warn"}>{words(d.status)}</Chip>
          <div className="muted">{d.concept}{d.first_time ? ` · ${day(d.first_time)} to ${day(d.last_time)}` : ""} · {d.reason}</div>
          {d.dose_changes.map((c, i) => <div key={i} className="evidence">{c.from} → {c.to} {c.unit} ({day(c.from_time)} → {day(c.to_time)})</div>)}
        </li>))}</ul>
      {rows.length > 40 && <div className="muted">first 40 of {rows.length}</div>}
    </Section>
  );
}

function ReferenceDetail({ link, anchor }: { link: DiseaseLink; anchor: string }) {
  const forward = link.direction.startsWith("disease");
  return (
    <div>
      <div className="kicker"><i style={{ background: GROUPS.related_disease.color }} />Referenced recorded disease · not a member</div>
      <h3>{link.other_label}</h3>
      <p className="note">Also recorded for this patient ({link.other_diagnosis_fact_ids.length} diagnosis record
        {link.other_diagnosis_fact_ids.length === 1 ? "" : "s"}). {link.source} states:</p>
      <p className="info"><b>{forward ? anchor : link.other_label}</b> {predicate(link.relation_type)} <b>{forward ? link.other_label : anchor}</b></p>
      <p className="note">A reference only: the two diseases are never merged and this disease's records are not members of the motif.</p>
      <Facts rows={[["Source ids", link.source_ids.join(" · ")], ["Knowledge-graph node", link.other_kg_id ?? undefined]]} />
      {link.evidence.slice(0, 2).map((e, i) => <div key={i} className="evidence">{e}</div>)}
    </div>
  );
}

function NodeDetail({ node, motif, relations }: { node: GNode; motif: Motif; relations: Map<string, Relation> }) {
  if (node.link) return <ReferenceDetail link={node.link} anchor={motif.disease_label} />;
  const m = node.members[0];
  const rels = [...new Set(node.members.flatMap((x) => x.supporting ?? []))]
    .map((i) => relations.get(i)).filter(Boolean) as Relation[];
  const results = node.group === "results" || node.group === "measurement";
  const ids = new Set(node.members.map((x) => x.member_id));
  const peers = statements(motif).between.flat().filter((s) => ids.has(s.subject?.member_id ?? "") || ids.has(s.object?.member_id ?? ""));
  const measured = node.group === "measurement"
    ? motif.edges.filter((e) => e.rel === "interpreted_as" && node.members.some((x) => x.member_id === e.target))
        .map((e) => motif.members.find((x) => x.member_id === e.source)!).filter(Boolean)
    : node.members;
  return (
    <div>
      <div className="kicker"><i style={{ background: GROUPS[node.group].color }} />{GROUPS[node.group].label}</div>
      <h3>{node.label}</h3>
      {node.group === "diagnosis" && node.members.length > 1 && <p className="note">Recorded {node.members.length} times (every record is kept).</p>}
      <p className="note">
        {node.group === "measurement"
          ? "The data provider's interpretation of this lab result, checked against its low / normal / high mark. SemGen does not create findings; it only checks and links them."
          : m?.prov === "derived" ? "Derived from the patient's record." : m?.role === "disease_concept"
          ? "The concept of the patient's recorded diagnosis." : "Recorded for this patient."}
      </p>
      {m && node.group !== "results" && (
        <Facts rows={[
          ["Concept", m.concept?.startsWith("ing:") ? m.concept.slice(4).replace(/\+/g, " + ") : m.concept],
          ["Mapping", words(m.mapping_status)],
          ["Source records", m.source_fact_ids?.length || undefined],
          ["When", m.temporal && Object.entries(m.temporal).map(([k, n]) => `${n} ${words(k)}`).join(", ")],
          ["Codes", !m.codings?.length && m.codes?.length ? m.codes.slice(0, 6).map((c) => c.split("/").pop()).join(", ") : undefined],
        ]} />
      )}
      {(m?.codings?.length ?? 0) > 0 && node.group !== "results" && <Codings codings={m.codings!} />}
      {(m?.longitudinal?.length ?? 0) > 0 && <Longitudinal rows={m.longitudinal!} />}
      {node.group === "medication" && m && <MedicationDetail m={m} />}
      {results && (
        <Section title="Measured values" count={measured.length} open>
          {valuesByTest(measured).map(([label, values]) => <ValueChart key={label} label={label} values={values} />)}
        </Section>
      )}
      {rels.length > 0 && (
        <Section title="Why it is in the motif" count={rels.length} open>
          <ul className="plain">{rels.slice(0, 25).map((r) => <RelationCard key={r.relation_id} r={r} />)}</ul>
        </Section>
      )}
      {peers.length > 0 && (
        <Section title="Related to other members" count={peers.length} open>
          <ul className="plain">{peers.slice(0, 25).map((s) => (
            <li key={s.record.relation_id} className="relation"><Sentence s={s} motif={motif} />
              {why(s.record) && <div className="evidence">{why(s.record)}</div>}</li>))}</ul>
          <p className="note">Knowledge about the two concepts: a connection within the motif, not an event recorded for the patient.</p>
        </Section>
      )}
    </div>
  );
}

export function MotifSummary({ motif, related, relations, onPick }: {
  motif: Motif; related: Relation[]; relations: Map<string, Relation>; onPick?: (memberId: string) => void;
}) {
  const links = motif.disease_links ?? [];
  const unsupported = related.filter((r) => !r.matched);
  const count = (role: string) => motif.members.filter((x) => x.role === role).length;
  return (
    <div>
      <div className="kicker">Motif</div>
      <h3>{motif.disease_label}</h3>
      <p className="note">Recorded for {motif.patient_id}; knowledge statements tie it to {count("attribute")} of the
        patient's own recorded concept{count("attribute") === 1 ? "" : "s"}. Read the steps top to bottom; click a line to find it in the graph.</p>
      <Section title="How this motif was built" open>
        <Reasoning motif={motif} related={related} onPick={onPick} />
      </Section>
      <Facts rows={[
        ["Mapping", words(motif.disease_mapping)],
        ["Concept", motif.disease_key.replace(/^(KG|UMLS|CODE):/, "$1 ")],
        ["Diagnosis records", count("diagnosis")],
        ["Patient attributes", count("attribute")],
        ["Relations", motif.relation_types.map(words).join(", ")],
      ]} />
      <p className="hint">Click a node or an arrow to see its evidence. Drag to move, scroll to zoom.</p>
      <Section title="Other recorded diseases referenced (never merged)" count={links.length}>
        <ul className="plain">{links.map((l, i) => (
          <li key={i}><b>{l.other_label}</b> <Chip tone="neutral">{words(l.relation_type.replace(/^SNOMED_/, ""))}</Chip>
            <div className="muted">{l.direction.replace(/_/g, " ")} · {l.source} · {l.source_ids.join(" · ")}</div>
            {l.evidence.slice(0, 1).map((e, j) => <div key={j} className="evidence">{e}</div>)}
          </li>))}
        </ul>
      </Section>
      <Section title="Knowledge that did not support a match" count={unsupported.length}>
        <ul className="plain">{unsupported.slice(0, 40).map((r) => <RelationCard key={r.relation_id} r={r} />)}</ul>
        {unsupported.length > 40 && <div className="muted">first 40 of {unsupported.length}</div>}
      </Section>
    </div>
  );
}

export function Inspector({ node, edge, motif, relations, related, onPick, onBack }: {
  node: GNode | null; edge: GEdge | null; motif: Motif; relations: Map<string, Relation>; related: Relation[];
  onPick?: (memberId: string) => void; onBack?: () => void;
}) {
  const back = (node || edge) && onBack ? <button className="link back" onClick={onBack}>← motif summary</button> : null;
  return <>{back}<InspectorBody node={node} edge={edge} motif={motif} relations={relations} related={related} onPick={onPick} /></>;
}

function InspectorBody({ node, edge, motif, relations, related, onPick }: {
  node: GNode | null; edge: GEdge | null; motif: Motif; relations: Map<string, Relation>; related: Relation[];
  onPick?: (memberId: string) => void;
}) {
  if (node) return <NodeDetail node={node} motif={motif} relations={relations} />;
  if (edge) {
    const rels = [...new Set(edge.relationIds)].map((i) => relations.get(i)).filter(Boolean) as Relation[];
    const records = motif.edges.filter((e) => (e.relation_ids ?? []).some((i) => edge.relationIds.includes(i))).flatMap((e) => e.records ?? []);
    const seen = new Set<string>();
    const unique = records.filter((r) => !seen.has(r.relation_id) && seen.add(r.relation_id));
    const said = statements(motif).between.concat([...statements(motif).toAnchor.values()]).flat()
      .filter((s) => edge.relationIds.includes(s.record.relation_id));
    return (
      <div>
        <div className="kicker">{edge.kind === "support" ? "Knowledge relationship · ties a member to the disease"
          : edge.kind === "between" ? "Knowledge relationship between two members · a connection, not membership"
          : edge.kind === "link" ? "Disease reference (not a merge)" : "Record link"}</div>
        {edge.ends ? <h3>{shortLabel(edge.ends[0], 80)} <span className="pred">{edge.label}</span> {shortLabel(edge.ends[1], 80)}</h3> : <h3>{edge.label}</h3>}
        {said.length > 0 && (
          <ul className="plain said">{said.map((s) => <li key={s.record.relation_id}><Sentence s={s} motif={motif} />
            {edge.kind === "support" && <small className="muted"> · {s.membership ? "why it is in the motif" : "also known, not why it is here"}</small>}</li>)}</ul>
        )}
        {unique.some((r) => r.relation_type === "SYNERGISTIC_INTERACTION") &&
          <p className="note">OptimusKG names DrugBank's drug–drug interaction rows <code>SYNERGISTIC_INTERACTION</code>; DrugBank's own sentence (below) says what the interaction is. It is a known risk of taking both, not an event recorded for this patient.</p>}
        {unique.length > 0 ? <ul className="plain">{unique.slice(0, 25).map((r) => <EdgeRecordCard key={r.relation_id} r={r} />)}</ul>
          : rels.length ? <ul className="plain">{rels.slice(0, 25).map((r) => <RelationCard key={r.relation_id} r={r} />)}</ul> : null}
        {!rels.length && !unique.length && <p className="note">A structural link of the record.</p>}
        {(rels.length > 0 || unique.length > 0) && <p className="note">A knowledge relationship between two recorded concepts, as the source states it: a general biomedical relationship, not a statement about this patient.</p>}
      </div>
    );
  }
  return <MotifSummary motif={motif} related={related} relations={relations} onPick={onPick} />;
}
