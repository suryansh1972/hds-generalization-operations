// What is behind a node, an edge or the whole motif: recorded events and values, supporting relations, external
// provenance, attribute-removal decisions. Everything comes from the run files.
import type { GEdge, GNode } from "../graph/build";
import { GROUPS } from "../graph/build";
import type { Coding, Derived, Member, Motif, ReducedMotif, Relation } from "../types";
import { Chip, Facts, Section, words } from "./ui";

const day = (t: string | null | undefined) => (t ? t.slice(0, 10) : "no time");

function Retention({ m, motif }: { m: Member; motif: Motif }) {
  if (m.role !== "attribute" && m.role !== "context_concept") return null;
  const stand = m.merged_into ? motif.members.find((x) => x.member_id === m.merged_into) : undefined;
  const tone = m.attribute_retained === false ? "bad" : m.attribute_retained === null ? "warn" : "ok";
  const relevance = m.retention_kind === "contextual_relevance";
  const text = m.attribute_retained === false ? (relevance ? "excluded: not relevant" : "removed: redundant")
    : m.attribute_retained === null ? "pending" : "retained";
  return (
    <div className="retention">
      <Chip tone={tone}>{text}</Chip>
      <span>{words(m.retention_reason)}</span>
      {m.attribute_retained === false && <div className="muted">{relevance
        ? "Contextual relevance: still in the full motif and the reference knowledge; no stand-in is needed."
        : "Semantic redundancy: a retained member stands for it."}</div>}
      {stand && <div className="muted">its evidence moves to <b>{stand.label}</b></div>}
    </div>
  );
}

export function RelationCard({ r }: { r: Relation }) {
  const tone = r.status === "qualifying" ? (r.evidence_class === "broader_external" ? "warn" : "ok")
    : r.status === "rejected" ? "bad" : "neutral";
  return (
    <li className="relation">
      <div>
        <Chip tone={tone}>{r.status === "qualifying" && r.evidence_class === "broader_external" ? "broader support" : r.status}</Chip>
        <b>{words(r.relation_type)}</b> <span className="muted">· {r.source}{r.match !== "exact" && ` · ${words(r.match)}`}</span>
      </div>
      {r.reason && <div className="reason">{r.reason}</div>}
      {r.evidence.slice(0, 3).map((e, i) => <div key={i} className="evidence">{e}</div>)}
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

function NodeDetail({ node, motif, relations, onOpenMotif }: {
  node: GNode; motif: Motif; relations: Map<string, Relation>; onOpenMotif?: (id: string) => void;
}) {
  const m = node.members[0];
  const rels = [...new Set(node.members.flatMap((x) => x.supporting ?? []))]
    .map((i) => relations.get(i)).filter(Boolean) as Relation[];
  const results = node.group === "results" || node.group === "measurement";
  const measured = node.group === "measurement"
    ? motif.edges.filter((e) => e.rel === "interpreted_as" && node.members.some((x) => x.member_id === e.target))
        .map((e) => motif.members.find((x) => x.member_id === e.source)!).filter(Boolean)
    : node.members;
  const info = m?.information;
  return (
    <div>
      <div className="kicker"><i style={{ background: GROUPS[node.group].color }} />{GROUPS[node.group].label}</div>
      <h3>{node.label}</h3>
      <p className={node.external ? "note external" : "note"}>
        {node.external ? "External knowledge. Not a finding of this patient." :
          m?.prov === "derived" ? "Derived from the patient's record." : m?.prov === "context" ? "Terminology / knowledge." : "Recorded for this patient."}
      </p>
      {m && <Retention m={m} motif={motif} />}
      {m && node.group !== "results" && (
        <Facts rows={[
          ["Concept", m.concept?.startsWith("ing:") ? m.concept.slice(4).replace(/\+/g, " + ") : m.concept],
          ["Mapping", words(m.mapping_status)],
          ["Source records", m.source_fact_ids?.length || undefined],
          ["When", m.temporal && Object.entries(m.temporal).map(([k, n]) => `${n} ${words(k)}`).join(", ")],
          ["Codes", !m.codings?.length && m.codes?.length ? m.codes.slice(0, 6).map((c) => c.split("/").pop()).join(", ") : undefined],
        ]} />
      )}
      {info?.status === "stated" && (
        <p className="info">P(finding | disease) {info.probability.join("–")} · self-information {info.bits.join("–")} bits</p>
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
      {m?.role === "disease_concept" && m.disease_role && (
        <p className="note">{m.disease_role === "anchor" ? "Anchor disease of this motif." : "Related disease: recorded for this patient and grouped through a SNOMED CT dependency."}</p>
      )}
      {m?.context?.basis?.length > 0 && (
        <p className="note">Why it is in the enriched motif: {m.context.basis.map((b: string) => words(b)).join(", ")}
          {m.context.connected_members > 1 ? ` (${m.context.connected_members} clinical members connect to it)` : ""}.</p>
      )}
      {(m?.context?.held_by_motifs ?? []).filter((id: string) => id !== motif.motif_id).length > 0 && (
        <p className="note">Also a member of other motifs of this patient (independent, not merged):{" "}
          {(m.context.held_by_motifs as string[]).filter((id) => id !== motif.motif_id)
            .map((id) => <button key={id} className="link" onClick={() => onOpenMotif?.(id)}>open motif</button>)}</p>
      )}
      {m?.context?.recorded_for_patient?.length > 0 && (
        <p className="note">Also recorded for this patient: {m.context.recorded_for_patient.join(", ")}. The knowledge row below is still external knowledge.</p>
      )}
      {m?.context?.kg_edges && (
        <Section title="Knowledge-graph rows" count={m.context.kg_edges.length} open>
          <ul className="plain">
            {m.context.kg_edges.slice(0, 20).map((e: any, i: number) => (
              <li key={i}>
                <b>{e.label} {words(e.relation).toLowerCase()}</b>{e.class && <> <Chip>{words(e.class)}</Chip></>}
                {e.seed_type && <div className="muted">from the {e.seed_type} seed</div>}
                {e.exposure && <div className="muted">recorded exposure: <Chip tone={e.exposure.overlap === "overlap" ? "warn" : "neutral"}>{words(e.exposure.overlap)}</Chip> {words(e.exposure.basis)}</div>}
                <div className="muted">{e.from} → {e.to}{e.sources?.length ? ` · ${e.sources.join(", ")}` : ""}
                  {e.applicability ? ` · ${words(e.applicability)}` : ""}{e.frequency?.length ? ` · frequency ${e.frequency.join(", ")}` : ""}</div>
                {e.references?.length > 0 && <div className="evidence">{e.references.slice(0, 4).join(", ")}</div>}
              </li>
            ))}
          </ul>
        </Section>
      )}
      {(m?.transferred_evidence?.length ?? 0) > 0 && (
        <Section title="Taken over from removed members" count={m.transferred_evidence!.length}>
          <ul className="plain">{m.transferred_evidence!.map((x) => (
            <li key={x.member_id}>{x.label}<div className="muted">{words(x.reason)}</div></li>))}</ul>
        </Section>
      )}
    </div>
  );
}

export function MotifSummary({ motif, reduced, related, onOpenMotif }: {
  motif: Motif; reduced?: ReducedMotif; related: Relation[]; onOpenMotif?: (id: string) => void;
}) {
  const gone = motif.members.filter((x) => x.attribute_retained === false);
  const removed = gone.filter((x) => x.retention_kind !== "contextual_relevance");
  const excluded = gone.filter((x) => x.retention_kind === "contextual_relevance");
  const pending = motif.members.filter((x) => x.attribute_retained === null && (x.role === "attribute" || x.role === "context_concept"));
  const links = motif.possible_links ?? [];
  const reference = Object.entries(motif.reference_context ?? {});
  const other = related.filter((r) => r.status !== "qualifying");
  const count = (role: string) => motif.members.filter((x) => x.role === role).length;
  return (
    <div>
      <div className="kicker">Motif</div>
      <h3>{motif.disease_label}</h3>
      {(motif.diseases?.length ?? 0) > 1 && (
        <Section title="Disease group" count={motif.diseases!.length} open>
          <ul className="plain">
            {motif.diseases!.map((d) => (
              <li key={d.key}><Chip tone={d.role === "anchor" ? "ok" : "warn"}>{d.role}</Chip> <b>{d.label}</b>
                <div className="muted">{d.diagnosis_fact_ids.length} diagnosis record{d.diagnosis_fact_ids.length > 1 ? "s" : ""} · {words(d.mapping)}
                  {d.stay_ids?.length ? ` · ${d.stay_ids.length} admission${d.stay_ids.length > 1 ? "s" : ""}` : ""}
                  {d.first_recorded ? ` · ${d.first_recorded.slice(0, 10)}${d.last_recorded && d.last_recorded !== d.first_recorded ? ` to ${d.last_recorded.slice(0, 10)}` : ""}` : ""}</div></li>
            ))}
            {(motif.dependencies ?? []).map((d, i) => {
              const name = (k: string) => motif.diseases!.find((x) => x.key === k)?.label ?? k;
              const how = d.category === "subtype" ? "a subtype of" : d.category === "equivalence" ? "the same concept as"
                : d.category === "association" ? "associated with" : d.category === "temporal" ? "recorded after (SNOMED: after)"
                : "due to";
              const when = d.temporal?.relation === "different_stays" ? " · recorded in different admissions: related, not one episode"
                : d.temporal?.relation === "same_stay" ? " · recorded in a common admission" : "";
              return <li key={i} className="muted">{name(d.dependent)} is {how} {name(d.cause)} (SNOMED CT, concept-level, {d.category}{when})</li>;
            })}
          </ul>
        </Section>
      )}
      <Facts rows={[
        ["Mapping", words(motif.disease_mapping)],
        ["Concept", motif.disease_key.replace(/^(KG|UMLS|CODE):/, "$1 ")],
        ["Diagnosis records", count("diagnosis")],
        ["Diseases in the motif", motif.diseases?.length],
        ["Patient attributes", count("attribute")],
        ["Context nodes", count("context_concept")],
        ["Reduced view", `${(reduced?.members.length ?? motif.reduced_member_ids.length)} of ${motif.members.length} members`],
        ["Relations", motif.relation_types.map(words).join(", ")],
      ]} />
      <p className="hint">Click a node or a link to see its evidence. Drag to move, scroll to zoom.</p>
      <Section title="Removed as redundant (stand-in kept)" count={removed.length} open={removed.length > 0 && removed.length < 8}>
        <ul className="plain">{removed.map((x) => (
          <li key={x.member_id}>{x.label}<div className="muted">{words(x.retention_reason)}
            {x.merged_into && ` → ${motif.members.find((y) => y.member_id === x.merged_into)?.label ?? ""}`}</div></li>))}</ul>
      </Section>
      <Section title="Excluded as not relevant (stays in the full motif)" count={excluded.length}>
        <ul className="plain">{excluded.slice(0, 60).map((x) => (
          <li key={x.member_id}>{x.label}<div className="muted">{words(x.retention_reason)}</div></li>))}</ul>
      </Section>
      <Section title="Pending retention decisions" count={pending.length}>
        <ul className="plain">{pending.slice(0, 60).map((x) => (
          <li key={x.member_id}>{x.label}<div className="muted">{words(x.retention_reason)}</div></li>))}</ul>
      </Section>
      <Section title="Possible links to other recorded diseases (not merged)" count={links.length} open={links.length > 0}>
        <ul className="plain">{links.map((l, i) => (
          <li key={i}><b>{l.other_label}</b> <Chip tone="warn">{words(l.relation_type.replace("SNOMED_", ""))}</Chip>
            <div className="muted">{l.reason}</div>
            {l.other_motif_ids.map((id) => <button key={id} className="link" onClick={() => onOpenMotif?.(id)}>open its motif</button>)}</li>))}
        </ul>
      </Section>
      <Section title="Reference knowledge (not in the graph)" count={reference.reduce((n, [, v]) => n + v.length, 0)}>
        {reference.map(([category, rows]) => (
          <Section key={category} title={words(category)} count={rows.length}>
            <div className="muted">{[...new Set(rows.map((r) => words(r.reason)))].join(" · ")}</div>
            <p className="names">{rows.slice(0, 80).map((r) => r.label).join(", ")}{rows.length > 80 && " …"}</p>
          </Section>
        ))}
      </Section>
      <Section title="Evidence that did not qualify" count={other.length}>
        <ul className="plain">{other.slice(0, 40).map((r) => <RelationCard key={r.relation_id} r={r} />)}</ul>
        {other.length > 40 && <div className="muted">first 40 of {other.length}</div>}
      </Section>
    </div>
  );
}

export function Inspector({ node, edge, motif, reduced, relations, related, onOpenMotif }: {
  node: GNode | null; edge: GEdge | null; motif: Motif; reduced?: ReducedMotif; relations: Map<string, Relation>; related: Relation[];
  onOpenMotif?: (id: string) => void;
}) {
  if (node) return <NodeDetail node={node} motif={motif} relations={relations} onOpenMotif={onOpenMotif} />;
  if (edge) {
    const rels = [...new Set(edge.relationIds)].map((i) => relations.get(i)).filter(Boolean) as Relation[];
    return (
      <div>
        <div className="kicker">Link</div>
        <h3>{edge.label}</h3>
        {rels.length ? <ul className="plain">{rels.slice(0, 25).map((r) => <RelationCard key={r.relation_id} r={r} />)}</ul> : null}
        {(edge.rows?.length ?? 0) > 0 && (
          <Section title="Knowledge-graph rows" count={edge.rows!.length} open={!rels.length}>
            <ul className="plain">{edge.rows!.slice(0, 20).map((e: any, i: number) => (
              <li key={i}><b>{words(e.class)}</b> <span className="muted">{e.label} {words(e.relation).toLowerCase()} · seed: {e.seed_type}</span>
                <div className="muted">{e.from} → {e.to}{e.sources?.length ? ` · ${e.sources.join(", ")}` : ""}</div>
                {e.exposure && <div className="muted">recorded exposure: <Chip tone={e.exposure.overlap === "overlap" ? "warn" : "neutral"}>{words(e.exposure.overlap)}</Chip> {words(e.exposure.basis)}
                  {" "}· administrations {e.exposure.administrations?.join(" / ")}. A supported interaction, not an observed event.</div>}
                {e.detail?.length > 0 && <div className="evidence">{e.detail.slice(0, 2).join(" ")}</div>}</li>))}
            </ul>
          </Section>
        )}
        {!rels.length && !(edge.rows?.length) && <p className="note">{edge.kind === "context" ? "A knowledge-graph row. It says nothing about this patient." : "A structural link of the record."}</p>}
      </div>
    );
  }
  return <MotifSummary motif={motif} reduced={reduced} related={related} onOpenMotif={onOpenMotif} />;
}
