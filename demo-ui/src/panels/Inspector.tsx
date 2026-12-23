// What is behind a node, an edge or the whole motif: recorded events and values, the matched knowledge relationships
// with their native predicate, direction, source and knowledge ids, and the unsupported matches kept for coverage.
// Everything comes from the run files.
import type { GEdge, GNode } from "../graph/build";
import { GROUPS, groupOf, predicate, shortLabel } from "../graph/build";
import type { Coding, DiseaseLink, Derived, FhirRecord, Member, Motif, Relation } from "../types";
import { Reasoning, ReferenceSentence, references } from "./Reasoning";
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

/** one FHIR reference path on a recorded edge or within a member: the referring resource's element and every assertion */
function FhirCard({ r, motif }: { r: FhirRecord; motif: Motif }) {
  const label = (id?: string) => (id ? motif.members.find((m) => m.member_id === id) : undefined);
  const s = label(r.subject), o = label(r.object);
  return (
    <li className="relation">
      <div><code>{r.path}</code>{s && o && <span className="muted"> · {shortLabel(s.label ?? s.role, 40)} → {shortLabel(o.label ?? o.role, 40)}</span>}</div>
      <div className="muted">{r.assertions.length} recorded reference{r.assertions.length === 1 ? "" : "s"}:
        {" "}{r.assertions.slice(0, 4).map(([a, b]) => `${a} → ${b}`).join(" · ")}{r.assertions.length > 4 ? " …" : ""}</div>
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
  const peers = references(motif).filter((r) => ids.has(r.subject?.member_id ?? "") || ids.has(r.object?.member_id ?? ""));
  const internal = node.members.flatMap((x) => x.internal_references ?? []);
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
        <Section title="Recorded links to other members" count={peers.length} open>
          <ul className="plain">{peers.slice(0, 25).map((r, i) => (
            <li key={i} className="relation"><ReferenceSentence r={r} motif={motif} /></li>))}</ul>
          <p className="note">FHIR references the patient's own resources state between the two records.</p>
        </Section>
      )}
      {internal.length > 0 && (
        <Section title="Recorded links within this member" count={internal.reduce((n, r) => n + r.assertions.length, 0)}>
          <ul className="plain">{internal.map((r, i) => <FhirCard key={i} r={r} motif={motif} />)}</ul>
          <p className="note">References between the resources this member gathers (an administration and its order of the same
            medication): provenance of the member, not a link to another one.</p>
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
      <p className="note">Recorded for {motif.patient_id}; knowledge statements make {count("attribute")} of the
        patient's own recorded concept{count("attribute") === 1 ? "" : "s"} members. The graph shows only what the record links.
        Read the steps top to bottom; click a line to find it in the graph.</p>
      <Section title="How this motif was built" open>
        <Reasoning motif={motif} related={related} onPick={onPick} />
      </Section>
      <Facts rows={[
        ["Mapping", words(motif.disease_mapping)],
        ["Concept", motif.disease_key.replace(/^(KG|UMLS|CODE):/, "$1 ")],
        ["Diagnosis records", count("diagnosis")],
        ["Patient attributes", count("attribute")],
        ["Membership evidence", motif.relation_types.map(words).join(", ")],
        ["Recorded links between members", motif.edges.filter((e) => e.rel === "fhir_reference").length],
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
    const records = edge.records ?? [];
    return (
      <div>
        <div className="kicker">{edge.kind === "between" ? "Recorded FHIR reference between two members"
          : edge.kind === "record" ? "Recorded FHIR reference to the patient"
          : edge.kind === "derived" ? "SemGen structural link (not a recorded relationship)"
          : edge.kind === "member" ? "Member of this disease's motif"
          : "Disease reference (not a merge)"}</div>
        {edge.ends ? <h3>{shortLabel(edge.ends[0], 80)} <span className="pred">{edge.label}</span> {shortLabel(edge.ends[1], 80)}</h3> : <h3>{edge.label}</h3>}
        {records.length > 0 && <ul className="plain">{records.slice(0, 25).map((r, i) => <FhirCard key={i} r={r} motif={motif} />)}</ul>}
        {(edge.kind === "between" || edge.kind === "record") &&
          <p className="note">As the patient's resources state it: the referring resource's element, never inferred from shared codes, encounters or times.</p>}
        {edge.kind === "derived" && <p className="note">Concept resolution, normative bucketing or the provider's interpretation of a value: how SemGen represents the record, not a link the record states.</p>}
        {rels.length > 0 && (
          <Section title="Why it is in the motif" count={rels.length} open>
            <ul className="plain">{rels.slice(0, 25).map((r) => <RelationCard key={r.relation_id} r={r} />)}</ul>
            <p className="note">General biomedical knowledge about the two concepts: why the record is a member, not a link recorded for the patient.</p>
          </Section>
        )}
      </div>
    );
  }
  return <MotifSummary motif={motif} related={related} relations={relations} onPick={onPick} />;
}
