// The recorded clinical context of a motif (or of a context-only disease pattern): what the record states in the
// encounters of its diagnoses. Membership of an encounter is not a clinical relationship; each event says which of
// the run's attribution classes it falls in, and only "supported" events are knowledge-supported members of a motif.
import { useMemo, useState } from "react";
import type { Attribution, ContextGroup, Motif, PatientContext, RecordedContext, Relation } from "../types";
import { Chip, words } from "./ui";

const TONE: Record<Attribution, [string, string, string]> = {
  motif_diagnosis: ["ok", "diagnosis of this motif", "a recorded diagnosis of the motif's own diseases"],
  supported: ["ok", "supported", "a knowledge-supported member of the motif (a qualifying relation names it)"],
  compatible: ["warn", "compatible, not attributed", "a contextual relation record names it: semantically compatible, attribution not confirmed"],
  unresolved: ["warn", "unresolved", "an unresolved relation record names it: the sources do not settle it"],
  encounter_membership: ["neutral", "recorded in encounter", "recorded in the same encounter only: no relationship to the disease is claimed"],
};
const ORDER: Attribution[] = ["motif_diagnosis", "supported", "compatible", "unresolved", "encounter_membership"];
type Kind = "diagnosis" | "procedure" | "medication" | "finding" | "observation";
const KINDS: [Kind, string][] = [["diagnosis", "Diagnoses"], ["procedure", "Procedures"], ["medication", "Medications"],
  ["finding", "Findings"], ["observation", "Measurements"]];
const day = (t: string | number | null | undefined) => (typeof t === "string" ? t.slice(0, 10) : "–");

function Badge({ a }: { a: Attribution }) {
  const [tone, text, title] = TONE[a];
  return <Chip tone={tone} title={title}>{text}</Chip>;
}

/** the attribution of each fact of the context, as the run defines it (same order of precedence) */
export function attributionOf(rc: RecordedContext, members: Motif["members"] | null, relations: Map<string, Relation>) {
  const own = new Set(rc.scopes.flatMap((s) => s.diagnosis_fact_ids));
  const supported = new Set((members ?? []).filter((x) => x.role === "attribute" || x.role === "observation")
    .flatMap((x) => x.source_fact_ids ?? []));
  const ids = (st: "contextual" | "unresolved") =>
    new Set((rc.context_relation_ids[st] ?? []).flatMap((i) => relations.get(i)?.attribute_fact_ids ?? []));
  const compatible = ids("contextual"), unresolved = ids("unresolved");
  return (fid: string): Attribution => own.has(fid) ? "motif_diagnosis" : supported.has(fid) ? "supported"
    : compatible.has(fid) ? "compatible" : unresolved.has(fid) ? "unresolved" : "encounter_membership";
}

function best(ids: string[], of: (fid: string) => Attribution): Attribution {
  const found = new Set(ids.map(of));
  return ORDER.find((a) => found.has(a)) ?? "encounter_membership";
}

export function ContextPanel({ rc, ctx, members, relations, title }: {
  rc: RecordedContext; ctx: PatientContext | null; members: Motif["members"] | null; relations: Map<string, Relation>; title: string;
}) {
  const [stay, setStay] = useState<string>("all");
  const [kind, setKind] = useState<Kind>("procedure");
  const of = useMemo(() => attributionOf(rc, members, relations), [rc, members, relations]);
  const order = useMemo(() => new Map((ctx?.stays ?? []).map((s, i) => [s.stay_id, i + 1])), [ctx]);
  const scope = useMemo(() => new Set(rc.scopes.filter((s) => stay === "all" || s.stay_id === stay).flatMap((s) => s.encounter_ids)), [rc, stay]);
  const stays = (ctx?.stays ?? []).filter((s) => rc.stay_ids.includes(s.stay_id) && (stay === "all" || s.stay_id === stay));
  const counts = Object.fromEntries(ORDER.map((a) => [a, Object.values(rc.events_by_attribution[a] ?? {}).reduce((n, v) => n + v, 0)]));
  const outside = Object.values(rc.supported_events_outside_scope).reduce((n, v) => n + v, 0);
  const groups = (pick: (s: PatientContext["stays"][number]) => ContextGroup[]) =>
    stays.flatMap((s) => pick(s).filter((g) => scope.has(g.encounter_id)).map((g) => ({ g, stay: s.stay_id })));

  return (
    <div className="record context">
      <div className="kicker">Recorded clinical context · {title}</div>
      <p className="note">What the record states in the encounters of the diagnoses ({rc.scopes.length} scope{rc.scopes.length === 1 ? "" : "s"}:
        each diagnosis encounter and the encounters below it). Being recorded in the same encounter is <b>not</b> a relationship to the disease;
        only events marked “supported” are knowledge-supported members of the motif.</p>
      <div className="kpis small">
        <div className="kpi"><b>{rc.stay_ids.length}</b><span>stays</span><small>{rc.diagnosis_occurrences_without_encounter.length} diagnoses without encounter</small></div>
        {ORDER.map((a) => <div className="kpi" key={a}><b>{counts[a].toLocaleString()}</b><span>{TONE[a][1]}</span><small>events</small></div>)}
        <div className="kpi"><b>{outside}</b><span>supported elsewhere</span><small>outside these encounters</small></div>
      </div>
      {!ctx && <p className="error">This run has no encounter_context.jsonl: only the counts above are available.</p>}
      {ctx && <>
        <div className="toolbar">
          <div className="segmented" role="group" aria-label="stay">
            <button className={stay === "all" ? "on" : ""} aria-pressed={stay === "all"} onClick={() => setStay("all")}>All stays</button>
            {rc.stay_ids.map((s) => {
              const st = ctx.stays.find((x) => x.stay_id === s);
              return <button key={s} className={stay === s ? "on" : ""} aria-pressed={stay === s} onClick={() => setStay(s)}>
                Stay #{order.get(s) ?? "?"} <small>{day(st?.start)}</small></button>;
            })}
          </div>
          <div className="segmented" role="group" aria-label="kind">
            {KINDS.map(([k, text]) => <button key={k} className={kind === k ? "on" : ""} aria-pressed={kind === k} onClick={() => setKind(k)}>
              {text} <small>{rc.events_by_kind[k] ?? 0}</small></button>)}
          </div>
        </div>
        <table className="grid">
          {kind === "diagnosis" || kind === "procedure" ? (
            <>
              <thead><tr><th>Date</th><th>Stay</th><th>Recorded as</th><th>{kind === "diagnosis" ? "Class · outcome" : "SNOMED CT"}</th><th>Attribution</th></tr></thead>
              <tbody>
                {stays.flatMap((s) => (kind === "diagnosis" ? s.diagnoses : s.procedures).filter((x) => scope.has(x.encounter_id)).map((x) => (
                  <tr key={x.fact_id}>
                    <td className="nowrap">{day(x.time ?? s.start)}</td><td>#{order.get(s.stay_id)}</td><td>{x.label}</td>
                    <td>{"condition_class" in x ? `${words(x.condition_class)} · ${words(x.outcome)}` : (x.snomed.join(", ") || "none")}</td>
                    <td><Badge a={of(x.fact_id)} /></td>
                  </tr>)))}
              </tbody>
            </>
          ) : (
            <>
              <thead><tr><th>{kind === "medication" ? "Medication" : kind === "finding" ? "HDS reading" : "Measurement"}</th><th>Stay</th>
                <th>Events</th><th>Period</th><th>{kind === "medication" ? "Ingredient set" : "Buckets"}</th><th>Attribution</th></tr></thead>
              <tbody>
                {groups((s) => kind === "medication" ? s.medications : kind === "finding" ? s.findings : s.observations).map(({ g, stay: sid }) => {
                  const ids = g.events.map((ev) => String(ev[0]));
                  const times = g.events.map((ev) => ev[1]).filter(Boolean).sort();
                  return (
                    <tr key={`${g.encounter_id}|${g.key}`}>
                      <td>{g.label}{kind === "observation" && g.min !== null && g.min !== undefined &&
                        <small className="muted"> · {g.min === g.max ? g.min : `${g.min}–${g.max}`} {(g.units ?? []).join(", ")}</small>}</td>
                      <td>#{order.get(sid)}</td><td className="num">{ids.length}</td>
                      <td className="nowrap">{day(times[0])}{times.length > 1 && day(times[0]) !== day(times[times.length - 1]) ? ` → ${day(times[times.length - 1])}` : ""}</td>
                      <td>{kind === "medication" ? (g.ingredient_set ? "resolved" : "not resolved")
                        : Object.entries(g.buckets ?? {}).map(([b, n]) => <Chip key={b}>{n} {words(b)}</Chip>)}</td>
                      <td><Badge a={best(ids, of)} /></td>
                    </tr>);
                })}
              </tbody>
            </>
          )}
        </table>
        {rc.derived_statement_ids.length > 0 && <p className="note">{rc.derived_statement_ids.length} derived statements of these stays (see the patient map).</p>}
      </>}
    </div>
  );
}
