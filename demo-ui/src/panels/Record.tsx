// The patient's original record, as the coded build states it, before any motif is built. Nothing here is derived,
// mapped or bucketed; the only addition is a badge on each diagnosis saying what the pipeline made of it.
import { useMemo, useState } from "react";
import type { Candidate, Motif, PatientRecord, RecordCode, RecordEvent, RecordItem, RecordReferences } from "../types";
import { Chip, Section, words } from "./ui";

const SYSTEMS: [RegExp, string][] = [
  [/icd-9-cm$/, "ICD-9-CM"], [/icd-10/i, "ICD-10"], [/snomed/i, "SNOMED CT"], [/rxnorm/i, "RxNorm"], [/loinc/i, "LOINC"],
  [/ndc$/, "NDC"], [/mimic-diagnosis-icd9$/, "MIMIC dx"], [/mimic-procedure-icd9$/, "MIMIC proc"],
];
export const systemName = (s: string) =>
  SYSTEMS.find(([re]) => re.test(s))?.[1] ?? s.replace(/^.*\//, "").replace(/^mimic-/, "MIMIC ").replace(/-/g, " ");

const day = (t: string | null | undefined) => (t ? t.slice(0, 10) : "–");
const span = (a: string | null, b: string | null) => (a && b && day(a) !== day(b) ? `${day(a)} → ${day(b)}` : day(a ?? b));
const days = (a: string | null, b: string | null) =>
  a && b ? Math.max(0, Math.round((Date.parse(b) - Date.parse(a)) / 86_400_000)) : null;

function Codes({ codes }: { codes: RecordCode[] }) {
  return (
    <span className="codes">
      {codes.slice(0, 6).map((c, i) => <code key={i} title={c.display ?? c.system}>{systemName(c.system)} {c.code}</code>)}
      {codes.length > 6 && <code>+{codes.length - 6}</code>}
    </span>
  );
}

/** what the pipeline made of one recorded diagnosis */
export interface DiagnosisUse { status: "matched" | "unmatched"; reason: string; motifIds: string[] }

function Badge({ use, onOpen }: { use?: DiagnosisUse; onOpen: (id: string) => void }) {
  if (!use) return null;
  if (use.motifIds.length) {
    return <button className="link" onClick={() => onOpen(use.motifIds[0])} title="open the motif this diagnosis belongs to">in motif →</button>;
  }
  return <Chip tone="neutral" title={use.reason}>no motif</Chip>;
}

function Events({ rows, stayOrder, uses, onOpen, limit = 80 }: {
  rows: RecordEvent[]; stayOrder: Map<string, number>; uses?: Map<string, DiagnosisUse>; onOpen: (id: string) => void; limit?: number;
}) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, limit);
  return (
    <>
      <table className="grid">
        <thead><tr><th>Date</th><th>Stay</th><th>Recorded as</th><th>Codes</th>{uses && <th />}</tr></thead>
        <tbody>
          {shown.map((r) => (
            <tr key={r.fact_id}>
              <td className="nowrap">{day(r.time)}</td>
              <td className="nowrap">{r.stay_id && stayOrder.has(r.stay_id) ? `#${stayOrder.get(r.stay_id)}` : "–"}</td>
              <td>{r.label}{r.status && <small className="muted"> · {r.status}</small>}</td>
              <td><Codes codes={r.codes} /></td>
              {uses && <td><Badge use={uses.get(r.fact_id)} onOpen={onOpen} /></td>}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > limit && <button onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${rows.length}`}</button>}
    </>
  );
}

function Items({ rows, kind, limit = 60 }: { rows: RecordItem[]; kind: "medication" | "observation"; limit?: number }) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, limit);
  return (
    <>
      <table className="grid">
        <thead>
          <tr><th>{kind === "medication" ? "Medication" : "Measurement"}</th><th>Events</th><th>Period</th>
            <th>{kind === "medication" ? "Dose · route" : "Values"}</th><th>Codes</th></tr>
        </thead>
        <tbody>
          {shown.map((r, i) => (
            <tr key={`${r.label}${i}`}>
              <td>{r.label}{r.category.length > 0 && <small className="muted"> · {r.category.join(", ")}</small>}</td>
              <td className="num">{r.events}</td>
              <td className="nowrap">{span(r.first_time, r.last_time)}</td>
              <td>{kind === "medication" ? [(r.doses ?? []).join(", "), (r.routes ?? []).join(", ")].filter(Boolean).join(" · ") || "–" : values(r)}</td>
              <td><Codes codes={r.codes} /></td>
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > limit && <button onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${rows.length}`}</button>}
    </>
  );
}

function values(r: RecordItem) {
  const unit = (r.units ?? []).filter(Boolean).join(", ");
  const texts = Object.entries(r.text_values ?? {}).map(([t, n]) => (n > 1 ? `${t} ×${n}` : t)).join(", ");
  const range = r.min === null || r.min === undefined ? "" : r.min === r.max ? `${r.min} ${unit}` : `${r.min} – ${r.max} ${unit}`;
  const ref = (r.recorded_ranges ?? [])[0];
  return (
    <>
      {[range.trim(), texts].filter(Boolean).join(" · ") || "–"}
      {r.last_value && r.events > 1 && <small className="muted"> · last {r.last_value}</small>}
      {ref && (ref.low !== null || ref.high !== null) && <small className="muted"> · recorded range {ref.low ?? "…"}–{ref.high ?? "…"} {ref.unit ?? ""}</small>}
    </>
  );
}

const match = (q: string, ...parts: (string | undefined)[]) => !q || parts.some((p) => p?.toLowerCase().includes(q));

/** the record's FHIR references as written: every element path, and the references from one clinical record to another */
function References({ refs, query }: { refs: RecordReferences; query: string }) {
  const total = refs.by_path.reduce((n, r) => n + r.count, 0);
  const between = refs.between_records.filter((r) => match(query, r.path, r.source, r.target));
  const linked = refs.between_records.reduce((n, r) => n + r.count, 0);
  const [all, setAll] = useState(false);
  const shown = all ? between : between.slice(0, 40);
  return (
    <Section title="References in the record (FHIR)" count={total} open>
      <p className="note">Every reference the patient's FHIR resources state, as written: the element of the referring resource
        and the type of resource it points to. Nothing is inferred; a shared stay or time is not a reference. These are the only
        relationships a motif's graph draws.</p>
      <table className="grid">
        <thead><tr><th>Element</th><th>Points to</th><th className="num">References</th></tr></thead>
        <tbody>{refs.by_path.map((r) => (
          <tr key={r.path + r.target_type}><td><code>{r.path}</code></td><td>{r.target_type}</td><td className="num">{r.count.toLocaleString()}</td></tr>))}
        </tbody>
      </table>
      <h4 className="sub">From one clinical record to another <small className="muted">({linked.toLocaleString()} references)</small></h4>
      {between.length ? (
        <>
          <table className="grid">
            <thead><tr><th>Record</th><th>Element</th><th>Refers to</th><th className="num">×</th></tr></thead>
            <tbody>{shown.map((r, i) => (
              <tr key={i}>
                <td>{r.source} <small className="muted">{r.source_type}</small></td><td><code>{r.path.split(".").pop()}</code></td>
                <td>{r.target} <small className="muted">{r.target_type}</small></td><td className="num">{r.count}</td>
              </tr>))}
            </tbody>
          </table>
          {between.length > 40 && <button className="link" onClick={() => setAll(!all)}>{all ? "show fewer" : `show all ${between.length}`}</button>}
        </>
      ) : <p className="muted">{refs.between_records.length ? "None matches the search." : "No clinical record refers to another (every reference points to the patient, a stay or a specimen)."}</p>}
      <p className="note">No resource in this record refers to a diagnosis: the record states no reason for a medication or a test.</p>
      {refs.unresolved.length > 0 && (
        <>
          <h4 className="sub">Not in the bundle <small className="muted">({refs.unresolved.length})</small></h4>
          <ul className="plain">{refs.unresolved.slice(0, 30).map((u, i) => <li key={i}><code>{u.resource}</code> · {u.field}: {u.detail}</li>)}</ul>
        </>
      )}
    </Section>
  );
}

export function RecordPanel({ record, candidates, motifs, onOpenMotif }: {
  record: PatientRecord; candidates: Candidate[]; motifs: Motif[]; onOpenMotif: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const q = query.trim().toLowerCase();

  const uses = useMemo(() => {
    const m = new Map<string, DiagnosisUse>();
    for (const c of candidates) for (const id of c.diagnosis_fact_ids) m.set(id, { status: c.status, reason: c.coverage_reason, motifIds: [] });
    for (const mo of motifs) for (const id of mo.diagnosis_fact_ids ?? []) {
      const u = m.get(id) ?? { status: "matched" as const, reason: "", motifIds: [] };
      u.motifIds.push(mo.motif_id); u.status = "matched"; m.set(id, u);
    }
    return m;
  }, [candidates, motifs]);

  const stayOrder = useMemo(() => new Map(record.stays.map((s, i) => [s.stay_id, i + 1])), [record]);
  const conditions = record.conditions.filter((r) => match(q, r.label, ...r.codes.map((c) => c.code)));
  const procedures = record.procedures.filter((r) => match(q, r.label, ...r.codes.map((c) => c.code)));
  const medications = record.medications.filter((r) => match(q, r.label, ...r.codes.map((c) => c.code)));
  const observations = record.observations.filter((r) => match(q, r.label, ...r.codes.map((c) => c.code), ...r.category));
  const inMotif = record.conditions.filter((c) => uses.get(c.fact_id)?.motifIds.length).length;

  return (
    <div className="record">
      <div className="record-head">
        <div>
          <div className="kicker">Original record · before any motif</div>
          <h3>{record.patient_id}</h3>
          <p className="note">As the coded build states it (record layer only, the record's own codes). Dates are MIMIC's shifted dates. Nothing here is
            derived, mapped or interpreted; the pipeline reads this record to build the motifs.</p>
        </div>
        <input type="search" placeholder="Find in record" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="find in record" />
      </div>

      <div className="kpis small">
        <div className="kpi"><b>{record.gender ?? "–"}</b><span>sex</span><small>born {record.birth_date ?? "–"} (shifted)</small></div>
        <div className="kpi"><b>{record.stays.length}</b><span>stays</span><small>{record.stays.reduce((n, s) => n + s.encounters, 0)} encounters</small></div>
        <div className="kpi"><b>{record.conditions.length}</b><span>diagnoses</span><small>{inMotif} in a motif</small></div>
        <div className="kpi"><b>{record.procedures.length}</b><span>procedures</span><small>&nbsp;</small></div>
        <div className="kpi"><b>{record.counts.medication ?? 0}</b><span>medication events</span><small>{record.medications.length} drugs</small></div>
        <div className="kpi"><b>{(record.counts.observation ?? 0).toLocaleString()}</b><span>measurements</span><small>{record.observations.length} kinds</small></div>
        {record.references && <div className="kpi"><b>{record.references.by_path.reduce((n, r) => n + r.count, 0).toLocaleString()}</b><span>FHIR references</span>
          <small>{record.references.between_records.reduce((n, r) => n + r.count, 0).toLocaleString()} record → record</small></div>}
      </div>

      <Section title="Stays" count={record.stays.length} open>
        <table className="grid">
          <thead><tr><th>#</th><th>Class</th><th>Period</th><th>Length</th><th>Recorded in this stay</th></tr></thead>
          <tbody>
            {record.stays.map((s, i) => (
              <tr key={s.stay_id}>
                <td>{i + 1}</td><td>{s.class ?? "–"}</td><td className="nowrap">{span(s.start, s.end)}</td>
                <td className="nowrap">{days(s.start, s.end) ?? "–"} d</td>
                <td>{Object.entries(s.facts).map(([k, n]) => <Chip key={k}>{n} {words(k)}</Chip>)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {record.no_stay_facts > 0 && <p className="note">{record.no_stay_facts} recorded facts name no stay.</p>}
      </Section>

      {record.references && <References refs={record.references} query={q} />}

      <Section title="Diagnoses" count={conditions.length} open>
        <p className="note">Each diagnosis with the codes the record gives it. The badge says what the pipeline made of it: part of a motif,
          linked only through external knowledge, or isolated.</p>
        <Events rows={conditions} stayOrder={stayOrder} uses={uses} onOpen={onOpenMotif} />
      </Section>

      <Section title="Procedures" count={procedures.length}>
        <Events rows={procedures} stayOrder={stayOrder} onOpen={onOpenMotif} />
      </Section>

      <Section title="Medications" count={medications.length}>
        <p className="note">All events of one drug grouped ({record.counts.medication ?? 0} events). A drug the record names only by class is listed under its class.</p>
        <Items rows={medications} kind="medication" />
      </Section>

      <Section title="Measurements" count={observations.length}>
        <p className="note">All events of one measurement grouped ({(record.counts.observation ?? 0).toLocaleString()} events): count, period, value range and
          the reference range the record itself states.</p>
        <Items rows={observations} kind="observation" />
      </Section>

      {record.hds_derived_findings > 0 && (
        <p className="note">The coded build also holds {record.hds_derived_findings} readings HDS added (derived findings). They are not part of the original
          record and are not listed here.</p>
      )}
    </div>
  );
}
