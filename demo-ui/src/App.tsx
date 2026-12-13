// Semgen motif explorer: patients on the left, the graph in the middle, the evidence on the right. It shows what one
// pipeline run wrote and adds nothing to it.
import { useEffect, useMemo, useRef, useState } from "react";
import { construct, getReady } from "./api";
import { buildRun, key, loadBundled, sectionsFromFiles } from "./data";
import { GROUPS, motifGraph, motifTitle, patientGraph, type GEdge, type GNode, type Group, type View } from "./graph/build";
import { GraphCanvas } from "./graph/GraphCanvas";
import type { Layout } from "./graph/layout";
import { ContextPanel } from "./panels/Context";
import { Inspector, Longitudinal, RelationCard } from "./panels/Inspector";
import { Overview } from "./panels/Overview";
import { RecordPanel } from "./panels/Record";
import { breadth, Chip, words } from "./panels/ui";
import type { Candidate, ContextPattern, Motif, Run } from "./types";

type Mode = "record" | "motif" | "map" | "pattern";
type MotifView = View | "context";        // "context": the recorded encounter context, not a graph

/** #patient/motif/mode: a link to what is on screen */
const readHash = () => {
  const [patient, motif, mode] = window.location.hash.slice(1).split("/").map(decodeURIComponent);
  return { patient: patient || null, motif: motif || null,
    mode: (mode === "map" || mode === "record" || mode === "pattern" ? mode : "motif") as Mode };
};

function Segmented<T extends string>({ label, value, options, onChange }: {
  label: string; value: T; options: [T, string][]; onChange: (v: T) => void;
}) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map(([v, text]) => (
        <button key={v} className={v === value ? "on" : ""} aria-pressed={v === value} onClick={() => onChange(v)}>{text}</button>
      ))}
    </div>
  );
}

function Loader({ onRun, note }: { onRun: (r: Run) => void; note: string }) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [ids, setIds] = useState("");
  const input = useRef<HTMLInputElement>(null);

  const open = async (list: FileList | null) => {
    if (!list?.length) return;
    setError(""); setBusy("reading files");
    try {
      const files = await Promise.all([...list].filter((f) => /\.jsonl?$/.test(f.name))
        .map(async (f) => ({ name: f.name, text: await f.text() })));
      onRun(buildRun(sectionsFromFiles(files)));
    } catch (e) { setError((e as Error).message); }
    setBusy("");
  };
  const run = async () => {
    setError(""); setBusy("asking semgen serve");
    try {
      const ready = await getReady();
      if (ready.status !== "ready") throw new Error(`server ${ready.status}${ready.error ? `: ${ready.error}` : ""}`);
      const patients = ids.split(/[\s,]+/).filter(Boolean);
      onRun(buildRun(await construct(patients.length ? patients : null, (s) => setBusy(`pipeline ${s}`))));
    } catch (e) { setError((e as Error).message); }
    setBusy("");
  };

  return (
    <div className="loader">
      <h2>Open a run</h2>
      <p className="note">{note}</p>
      <div className="choices">
        <section className="card">
          <h4>From files</h4>
          <p>Select the files of a <code>semgen construct</code> output folder (at least <code>motifs.jsonl</code>), or an API result JSON.</p>
          <input ref={input} type="file" multiple accept=".json,.jsonl" aria-label="run files" onChange={(e) => open(e.target.files)} />
        </section>
        <section className="card">
          <h4>Run the pipeline</h4>
          <p>Needs <code>semgen serve</code> on this machine. Leave empty for every patient.</p>
          <input type="text" placeholder="MIMIC-00069, MIMIC-00081" value={ids} onChange={(e) => setIds(e.target.value)} aria-label="patient ids" />
          <button className="primary" onClick={run} disabled={!!busy}>Run</button>
        </section>
      </div>
      {busy && <p className="busy">{busy}…</p>}
      {error && <p className="error">{error}</p>}
    </div>
  );
}

const recordedEvents = (rc: Motif["recorded_context"]) =>
  Object.values(rc?.events_by_kind ?? {}).reduce((n, v) => n + v, 0);

function Patterns({ patterns, open, current }: { patterns: ContextPattern[]; open: (id: string) => void; current: string | null }) {
  const diseases = patterns.filter((p) => p.category === "context_only_disease_pattern");
  const records = patterns.filter((p) => p.category === "unresolved_clinical_record");
  return (
    <>
      <p className="note pad">Recorded diseases that no supported motif holds: their diagnoses and encounter context, and why knowledge-supported
        qualification was unavailable. Not motifs.</p>
      <ul className="list">
        {diseases.map((p) => (
          <li key={p.pattern_id}>
            <button className={p.pattern_id === current ? "on" : ""} onClick={() => open(p.pattern_id)}>
              <span className="name">{p.disease_label}</span>
              <span className="meta"><Chip>{words(p.qualification_unavailable?.candidate_status)}</Chip>
                {recordedEvents(p.recorded_context)} recorded</span>
            </button>
          </li>
        ))}
        {!diseases.length && <li className="muted pad">Every recorded disease is in a supported motif.</li>}
      </ul>
      {records.length > 0 && (
        <details className="section">
          <summary>Unresolved clinical records<span className="count">{records.length}</span></summary>
          <ul className="plain">
            {records.map((p) => (
              <li key={p.pattern_id}><b>{p.label}</b> <small className="muted">· {p.occurrences?.length} record{p.occurrences?.length === 1 ? "" : "s"}
                · {p.reason}{p.in_recorded_context_of?.length ? ` · in the context of ${p.in_recorded_context_of.length}` : ""}</small></li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

function Candidates({ run, candidates }: { run: Run; candidates: Candidate[] }) {
  return (
    <ul className="list">
      {candidates.map((c) => {
        const rels = run.byDisease.get(key(c.patient_id, c.disease_key)) ?? [];
        return (
          <li key={c.disease_key}>
            <details>
              <summary>
                <span className="name">{c.disease_label ?? c.disease_key}</span>
                <span className="meta"><Chip tone={c.status === "contextual_only" ? "warn" : "neutral"}>{words(c.status)}</Chip>
                  {c.diagnosis_fact_ids.length} record{c.diagnosis_fact_ids.length > 1 ? "s" : ""}</span>
              </summary>
              <ul className="plain">
                {rels.slice(0, 8).map((r) => <RelationCard key={r.relation_id} r={r} />)}
                {!rels.length && <li className="muted">No typed relation to anything recorded for this patient.</li>}
              </ul>
            </details>
          </li>
        );
      })}
    </ul>
  );
}

export default function App() {
  const [run, setRun] = useState<Run | null>(null);
  const [loading, setLoading] = useState("looking for a run in public/run");
  const [patient, setPatient] = useState<string | null>(() => readHash().patient);
  const [motifId, setMotifId] = useState<string | null>(() => readHash().motif);
  const [modeState, setMode] = useState<Mode>(() => readHash().mode);
  const [view, setView] = useState<MotifView>("enriched");
  const [layout, setLayout] = useState<Layout>("radial");
  const [results, setResults] = useState<"grouped" | "all" | "hidden">("grouped");
  const [patientLinks, setPatientLinks] = useState(false);
  const [edgeLabels, setEdgeLabels] = useState(false);
  const [hidden, setHidden] = useState<Set<Group>>(new Set());
  const [node, setNode] = useState<GNode | null>(null);
  const [edge, setEdge] = useState<GEdge | null>(null);
  const [query, setQuery] = useState("");
  const [find, setFind] = useState("");
  const [filter, setFilter] = useState<"all" | "with" | "without">("with");
  const [tab, setTab] = useState<"motifs" | "patterns" | "other">("motifs");

  useEffect(() => {
    let live = true;
    loadBundled((name) => live && setLoading(`loading ${name}`))
      .then((r) => { if (live) { setRun(r); setLoading(""); } })
      .catch(() => live && setLoading(""));
    return () => { live = false; };
  }, []);

  useEffect(() => {
    const hash = patient ? `#${[patient, motifId ?? "", modeState].map(encodeURIComponent).join("/")}` : " ";
    window.history.replaceState(null, "", patient ? hash : window.location.pathname);
  }, [patient, motifId, modeState]);

  const motifs: Motif[] = [...((patient && run?.motifs.get(patient)) || [])]
    .sort((a, b) => a.disease_label.localeCompare(b.disease_label));
  const record = (patient && run?.records.get(patient)) || null;
  const mode: Mode = modeState === "record" && !record ? "motif" : modeState;   // a run without the record file opens on the motif
  const allCandidates = (patient && run?.candidates.get(patient)) || [];
  const motif = motifs.find((m) => m.motif_id === motifId) ?? motifs[0];
  const patterns = (patient && run?.patterns.get(patient)) || [];
  const pattern = mode === "pattern" ? patterns.find((p) => p.pattern_id === motifId) ?? null : null;
  const patternCount = patterns.filter((p) => p.category === "context_only_disease_pattern").length;
  const others = ((patient && run?.candidates.get(patient)) || []).filter((c) => c.status !== "qualified")
    .sort((a, b) => a.status.localeCompare(b.status) || a.disease_label?.localeCompare(b.disease_label));

  const graph = useMemo(() => {
    if (!run || !patient || mode === "record" || mode === "pattern" || (mode === "motif" && view === "context")) return null;
    if (mode === "map") {
      const g = patientGraph(patient, motifs, run.relations);
      const nodes = g.nodes.filter((n) => !hidden.has(n.group));
      const ids = new Set(nodes.map((n) => n.id));
      return { nodes, edges: g.edges.filter((e) => ids.has(e.source) && ids.has(e.target)) };
    }
    return motif && view !== "context"
      ? motifGraph(motif, run.reduced.get(motif.motif_id), run.relations, { view, results, patientLinks, hidden }) : null;
  }, [run, patient, mode, motif, view, results, patientLinks, hidden, motifs]);

  useEffect(() => {      // keep the chosen patient and motif in view in their lists
    document.querySelector("nav button.on, .motifs button.on")?.scrollIntoView?.({ block: "nearest" });
    document.querySelector(".motifs button.on")?.scrollIntoView?.({ block: "nearest" });
  }, [patient, motifId, tab, run]);

  const clear = () => { setNode(null); setEdge(null); };
  // a patient opens on the original record when the run has one: what was recorded comes before what was built from it
  const openPatient = (id: string | null) => {
    setPatient(id); setMotifId(null); setTab("motifs"); setFind(""); clear();
    if (id && run?.records.has(id)) setMode("record");
  };
  const openMotif = (id: string) => { setMotifId(id); setMode("motif"); clear(); };
  const openPattern = (id: string) => { setMotifId(id); setMode("pattern"); clear(); };
  const toggle = (g: Group) => setHidden((h) => { const n = new Set(h); n.has(g) ? n.delete(g) : n.add(g); return n; });
  // legend: every group the current graph can show (hidden ones stay listed, so they can be turned back on)
  const legend = useMemo(() => {
    const present = new Set<Group>([...(graph?.nodes.map((n) => n.group) ?? []), ...hidden]);
    return (Object.keys(GROUPS) as Group[]).filter((g) => present.has(g) && g !== "patient" && g !== "disease");
  }, [graph, hidden]);

  const patients = (run?.patients ?? []).filter((p) =>
    p.patient_id.toLowerCase().includes(query.toLowerCase()) && (filter === "all" || (filter === "with") === p.motifs > 0));

  return (
    <div className="app">
      <header>
        <button className="brand" onClick={() => openPatient(null)}><span className="logo" />semgen <small>motif explorer</small></button>
        {run && <span className="muted">{run.report.motifs} motifs · {run.report.patients_with_motifs} patients · policy {run.header.policy_version}</span>}
        <span className="grow" />
        <span className="muted">research candidates — not clinically validated</span>
        {run && <button onClick={() => { setRun(null); openPatient(null); }}>Open another run</button>}
      </header>

      {!run ? (
        loading ? <p className="busy center">{loading}…</p>
          : <Loader onRun={setRun} note="No run found in demo-ui/public/run. Open one here." />
      ) : (
        <div className={`layout ${patient ? "" : "wide"}`}>
          <nav>
            <input type="search" placeholder="Search patients" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="search patients" />
            <Segmented label="patient filter" value={filter} onChange={setFilter}
                       options={[["with", "With motifs"], ["without", "Without"], ["all", "All"]]} />
            <ul className="list patients">
              {patients.map((p) => (
                <li key={p.patient_id}>
                  <button className={p.patient_id === patient ? "on" : ""} onClick={() => openPatient(p.patient_id)}>
                    <span className="name">{p.patient_id}</span>
                    <span className="meta" title="motifs / recorded diseases">{p.motifs}<small> / {p.candidates || "?"}</small></span>
                  </button>
                </li>
              ))}
            </ul>
          </nav>

          {!patient ? <main className="scroll"><Overview run={run} onOpen={openPatient} /></main> : (
            <>
              <section className="motifs">
                <Segmented label="lists" value={tab} onChange={setTab}
                           options={[["motifs", `Motifs (${motifs.length})`], ["patterns", `Context only (${patternCount})`],
                                     ["other", `Not qualified (${others.length})`]]} />
                {tab === "motifs" ? (
                  <ul className="list">
                    {motifs.map((m) => {
                      const b = breadth(m, run.relations);
                      const attributes = m.members.filter((x) => x.role === "attribute");
                      return (
                        <li key={m.motif_id}>
                          <button className={mode === "motif" && m.motif_id === motif?.motif_id ? "on" : ""} onClick={() => openMotif(m.motif_id)}>
                            <span className="name" title={motifTitle(m)}>{motifTitle(m)}</span>
                            <span className="meta">
                              {(m.diseases?.length ?? 1) > 1 && <Chip tone="warn" title="a group of recorded diseases linked by SNOMED CT dependencies">{m.diseases!.length} diseases</Chip>}
                              <Chip tone={b === "exact" ? "ok" : "warn"} title="how the qualifying support was stated">{b}</Chip>
                              {attributes.length} attribute{attributes.length > 1 ? "s" : ""}
                              {m.recorded_context && <small title="events recorded in the diagnoses' encounters (not supported attributes)"> · {recordedEvents(m.recorded_context)} recorded</small>}
                            </span>
                          </button>
                        </li>
                      );
                    })}
                    {!motifs.length && <li className="muted pad">No qualified motif. See “Not qualified” for why.</li>}
                  </ul>
                ) : tab === "patterns" ? <Patterns patterns={patterns} open={openPattern} current={pattern?.pattern_id ?? null} />
                  : <Candidates run={run} candidates={others} />}
              </section>

              <main>
                <div className="toolbar">
                  <Segmented label="graph" value={mode === "pattern" ? "motif" : mode} onChange={(m) => { setMode(m); clear(); }}
                             options={[...(record ? [["record", "Original record"] as [Mode, string]] : []), ["motif", "Motif"], ["map", "Patient map"]]} />
                  {mode === "motif" && (
                    <Segmented label="view" value={view} onChange={(v) => { setView(v); clear(); }}
                               options={[["core", "Supported core"], ["context", "Recorded context"], ["enriched", "External knowledge"], ["reduced", "Reduced"]]} />
                  )}
                  {(mode === "map" || (mode === "motif" && view !== "context")) && <Segmented label="layout" value={layout} onChange={setLayout} options={[["radial", "Radial"], ["layered", "Layered"]]} />}
                  {mode === "motif" && view !== "context" && (
                    <label>results <select value={results} aria-label="observation results"
                                           onChange={(e) => { setResults(e.target.value as typeof results); clear(); }}>
                      <option value="grouped">grouped</option><option value="all">each one</option><option value="hidden">hidden</option>
                    </select></label>
                  )}
                  {graph && <label><input type="checkbox" checked={edgeLabels} onChange={(e) => setEdgeLabels(e.target.checked)} /> link names</label>}
                  {mode === "motif" && graph && <label><input type="checkbox" checked={patientLinks} onChange={(e) => setPatientLinks(e.target.checked)} /> record links</label>}
                  {graph && <input type="search" placeholder="Find in graph" value={find} onChange={(e) => setFind(e.target.value)} aria-label="find in graph" />}
                </div>
                {mode === "pattern" && pattern?.recorded_context ? (
                  <div className="scroll"><ContextPanel key={pattern.pattern_id} rc={pattern.recorded_context} ctx={run.context(patient)} members={null}
                                                        relations={run.relations} title={`${pattern.disease_label} (context-only pattern)`} /></div>
                ) : mode === "motif" && view === "context" && motif?.recorded_context ? (
                  <div className="scroll"><ContextPanel key={motif.motif_id} rc={motif.recorded_context} ctx={run.context(patient)} members={motif.members}
                                                        relations={run.relations} title={motifTitle(motif)} /></div>
                ) : mode === "record" && record ? (
                  <div className="scroll"><RecordPanel key={record.patient_id} record={record} candidates={allCandidates} motifs={motifs}
                                                       onOpenMotif={openMotif} /></div>
                ) : graph && graph.nodes.length > (mode === "map" ? 1 : 0) ? (
                  <GraphCanvas graph={graph} layout={layout} query={find} showEdgeLabels={edgeLabels}
                               selected={node?.id ?? edge?.id ?? null}
                               onSelect={(n, e) => { setNode(n); setEdge(e); }}
                               onOpen={(n) => { if (n.id.startsWith("motif|")) openMotif(n.id.slice(6)); }} />
                ) : <p className="muted center">Nothing to draw: this patient has no qualified motif.</p>}
                {graph && <div className="legend">
                  {legend.map((g) => (
                    <button key={g} className={hidden.has(g) ? "off" : ""} aria-pressed={!hidden.has(g)} onClick={() => toggle(g)}>
                      <i className={g.startsWith("ctx_") ? "ring" : ""} style={{ "--node": GROUPS[g].color } as React.CSSProperties} />{GROUPS[g].label}
                    </button>
                  ))}
                  <span className="grow" />
                  {mode === "motif" && view !== "core" && <span><i className="ring recorded" />also recorded for this patient</span>}
                  {mode === "motif" && graph?.nodes.some((n) => n.pending) && <span><i className="dot pending" />pending decision (kept, not accepted)</span>}
                  <span><i className="line support" />support / dependency</span>
                  <span><i className="line broader" />parent-disease support</span>
                  <span><i className="line context" />external knowledge</span>
                  {view !== "reduced" && mode === "motif" && <span><i className="dot removed" />redundant: removed in reduced</span>}
                  {view !== "reduced" && mode === "motif" && <span><i className="dot excluded" />not relevant: excluded in reduced</span>}
                  {mode === "map" && <span><i className="line possible" />possible link (episode not established)</span>}
                </div>}
              </main>

              <aside>
                {mode === "pattern" && pattern ? (
                  <div>
                    <div className="kicker">Context-only disease pattern · not a motif</div>
                    <h3>{pattern.disease_label}</h3>
                    <p className="note">{pattern.qualification_unavailable?.summary}.</p>
                    <ul className="plain">
                      <li>status: {words(pattern.qualification_unavailable?.candidate_status)}</li>
                      <li>knowledge-graph identity: {pattern.qualification_unavailable?.kg_identity ?? "none accepted"} ({words(pattern.disease_mapping)})</li>
                      <li>{pattern.diagnosis_occurrences?.length} diagnosis record{pattern.diagnosis_occurrences?.length === 1 ? "" : "s"}</li>
                      {Object.entries(pattern.qualification_unavailable?.non_qualifying_by_reason ?? {}).map(([r, n]) => <li key={r} className="muted">{n} × {r}</li>)}
                    </ul>
                  </div>
                ) : mode === "record" ? (
                  <div>
                    <div className="kicker">From record to motifs</div>
                    <h3>{patient}</h3>
                    <p className="note">The left list is what the pipeline built from the record above: one motif for each qualified group of recorded diseases.
                      “in motif →” on a diagnosis opens the motif it belongs to. A diagnosis without a motif is contextual only or isolated (see “Not qualified”).</p>
                    <ul className="list">
                      {motifs.map((m) => (
                        <li key={m.motif_id}><button onClick={() => openMotif(m.motif_id)}><span className="name">{motifTitle(m)}</span></button></li>
                      ))}
                      {!motifs.length && <li className="muted">No qualified motif for this patient.</li>}
                    </ul>
                  </div>
                ) : mode === "motif" && motif ? (
                  <Inspector node={node} edge={edge} motif={motif} reduced={run.reduced.get(motif.motif_id)} relations={run.relations}
                             related={run.byDisease.get(key(patient, motif.disease_key)) ?? []}
                             onOpenMotif={openMotif} />
                ) : node && node.id.startsWith("motif|") ? (
                  <div><h3>{node.label}</h3><button className="primary" onClick={() => openMotif(node.id.slice(6))}>Open this motif</button></div>
                ) : node ? (
                  <div>
                    <div className="kicker">{GROUPS[node.group].label}</div>
                    <h3>{node.label}</h3>
                    <p className="note">In {node.members.length} motif{node.members.length === 1 ? "" : "s"} of this patient:</p>
                    <ul className="list">{motifs.filter((m) => m.members.some((x) => node.members.some((y) => y.member_id === x.member_id)))
                      .map((m) => <li key={m.motif_id}><button onClick={() => openMotif(m.motif_id)}><span className="name">{motifTitle(m)}</span></button></li>)}</ul>
                  </div>
                ) : (
                  <div>
                    <div className="kicker">Patient map</div>
                    <h3>{patient}</h3>
                    <p className="note">Every qualified disease group: the anchor disease, the diseases recorded as due to / after it (arrows point to the cause),
                      and the recorded attributes that support them. An attribute with a number is shared by that many motifs.
                      Double-click a disease to open its motif.</p>
                    <Longitudinal title="Derived statements without full support"
                                  rows={(run.derived.get(patient) ?? []).filter((d) => d.status !== "verified")} />
                  </div>
                )}
              </aside>
            </>
          )}
        </div>
      )}
    </div>
  );
}
