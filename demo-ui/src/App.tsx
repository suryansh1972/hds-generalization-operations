// Semgen motif explorer: patients on the left, the graph in the middle, the evidence on the right. It shows what one
// pipeline run wrote and adds nothing to it.
import { useEffect, useMemo, useRef, useState } from "react";
import { construct, getReady } from "./api";
import { buildRun, key, loadBundled, sectionsFromFiles } from "./data";
import { GROUPS, motifGraph, motifTitle, patientGraph, type GEdge, type GNode, type Group } from "./graph/build";
import { GraphCanvas } from "./graph/GraphCanvas";
import type { Layout } from "./graph/layout";
import { Inspector, Longitudinal, RelationCard } from "./panels/Inspector";
import { AttributeKinds, Overview } from "./panels/Overview";
import { MotifBanner } from "./panels/Reasoning";
import { RecordPanel } from "./panels/Record";
import { Chip } from "./panels/ui";
import type { Candidate, Motif, Run } from "./types";

type Mode = "record" | "motif" | "map";

/** #patient/motif/mode: a link to what is on screen */
const readHash = () => {
  const [patient, motif, mode] = window.location.hash.slice(1).split("/").map(decodeURIComponent);
  return { patient: patient || null, motif: motif || null,
    mode: (mode === "map" || mode === "record" ? mode : "motif") as Mode };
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

function Candidates({ run, candidates }: { run: Run; candidates: Candidate[] }) {
  const byReason = new Map<string, Candidate[]>();
  for (const c of candidates) (byReason.get(c.coverage_reason) ?? byReason.set(c.coverage_reason, []).get(c.coverage_reason)!).push(c);
  return (
    <div>
      <p className="note pad">Recorded diseases with no motif: none of the patient's other records is tied to them by an eligible
        knowledge relationship. Nothing is forced into a motif.</p>
      {[...byReason.entries()].sort((a, b) => b[1].length - a[1].length).map(([reason, cs]) => (
        <details key={reason} className="section" open={byReason.size === 1}>
          <summary>{reason || "no reason recorded"}<span className="count">{cs.length}</span></summary>
          <ul className="list">
            {cs.map((c) => {
              const rels = (run.byDisease.get(key(c.patient_id, c.disease_key)) ?? []).filter((r) => !r.matched);
              return (
                <li key={c.disease_key}>
                  <details>
                    <summary>
                      <span className="name">{c.disease_label ?? c.disease_key}</span>
                      <span className="meta">{c.diagnosis_fact_ids.length} record{c.diagnosis_fact_ids.length > 1 ? "s" : ""}
                        {rels.length > 0 && ` · ${rels.length} unsupported`}</span>
                    </summary>
                    <ul className="plain">
                      {rels.slice(0, 8).map((r) => <RelationCard key={r.relation_id} r={r} />)}
                      {!rels.length && <li className="muted">{c.coverage_reason}</li>}
                    </ul>
                  </details>
                </li>
              );
            })}
          </ul>
        </details>
      ))}
    </div>
  );
}

export default function App() {
  const [run, setRun] = useState<Run | null>(null);
  const [loading, setLoading] = useState("looking for a run in public/run");
  const [patient, setPatient] = useState<string | null>(() => readHash().patient);
  const [motifId, setMotifId] = useState<string | null>(() => readHash().motif);
  const [modeState, setMode] = useState<Mode>(() => readHash().mode);
  const [layout, setLayout] = useState<Layout>("layered");
  const [results, setResults] = useState<"grouped" | "all" | "hidden">("grouped");
  const [patientLinks, setPatientLinks] = useState(false);
  const [memberLinks, setMemberLinks] = useState(true);
  const [edgeLabels, setEdgeLabels] = useState(false);
  const [hidden, setHidden] = useState<Set<Group>>(new Set());
  const [node, setNode] = useState<GNode | null>(null);
  const [edge, setEdge] = useState<GEdge | null>(null);
  const [query, setQuery] = useState("");
  const [find, setFind] = useState("");
  const [filter, setFilter] = useState<"all" | "with" | "without">("with");
  const [tab, setTab] = useState<"motifs" | "other">("motifs");

  useEffect(() => {
    let live = true;
    loadBundled((name) => live && setLoading(`loading ${name}`))
      .then((r) => { if (live) { setRun(r); setLoading(""); } })
      .catch(() => live && setLoading(""));
    return () => { live = false; };
  }, []);

  useEffect(() => {      // a pasted or edited #patient/motif link opens that view
    const go = () => { const h = readHash(); setPatient(h.patient); setMotifId(h.motif); setMode(h.mode); setNode(null); setEdge(null); };
    window.addEventListener("hashchange", go);
    return () => window.removeEventListener("hashchange", go);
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
  const others = allCandidates.filter((c) => c.status !== "matched")
    .sort((a, b) => a.coverage_reason.localeCompare(b.coverage_reason) || a.disease_label?.localeCompare(b.disease_label));

  const graph = useMemo(() => {
    if (!run || !patient || mode === "record") return null;
    if (mode === "map") {
      const g = patientGraph(patient, motifs);
      const nodes = g.nodes.filter((n) => !hidden.has(n.group));
      const ids = new Set(nodes.map((n) => n.id));
      return { nodes, edges: g.edges.filter((e) => ids.has(e.source) && ids.has(e.target)) };
    }
    return motif ? motifGraph(motif, { results, patientLinks, hidden, memberLinks }) : null;
  }, [run, patient, mode, motif, results, patientLinks, hidden, motifs, memberLinks]);

  useEffect(() => {      // keep the chosen patient and motif in view in their lists
    document.querySelector("nav button.on, .motifs button.on")?.scrollIntoView?.({ block: "nearest" });
    document.querySelector(".motifs button.on")?.scrollIntoView?.({ block: "nearest" });
  }, [patient, motifId, tab, run]);

  const clear = () => { setNode(null); setEdge(null); };
  // a patient opens on the original record when the run has one: what was recorded comes before what was built from it
  const openPatient = (id: string | null) => {
    setPatient(id); setMotifId(null); setTab("motifs"); setFind(""); clear();
    if (id) { setMode("motif"); setLayout("layered"); }
  };
  const openMotif = (id: string) => { setMotifId(id); setMode("motif"); setLayout("layered"); clear(); };
  const openMotifOf = (p: string, id: string) => { openPatient(p); setMotifId(id); };
  const pick = (memberId: string) => {
    const n = graph?.nodes.find((x) => x.members.some((m) => m.member_id === memberId));
    if (n) { setNode(n); setEdge(null); }
  };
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

          {!patient ? <main className="scroll"><Overview run={run} onOpen={openPatient} onOpenMotif={openMotifOf} /></main> : (
            <>
              <section className="motifs">
                <Segmented label="lists" value={tab} onChange={setTab}
                           options={[["motifs", `Motifs (${motifs.length})`], ["other", `Without a motif (${others.length})`]]} />
                {tab === "motifs" ? (
                  <ul className="list">
                    {motifs.map((m) => {
                      const attributes = m.members.filter((x) => x.role === "attribute");
                      return (
                        <li key={m.motif_id}>
                          <button className={mode === "motif" && m.motif_id === motif?.motif_id ? "on" : ""} onClick={() => openMotif(m.motif_id)}>
                            <span className="name" title={motifTitle(m)}>{motifTitle(m)}</span>
                            <span className="meta">
                              <AttributeKinds motif={m} />
                              {(m.disease_links?.length ?? 0) > 0 && <Chip title="references to other recorded diseases (never merged)">{m.disease_links!.length} linked</Chip>}
                              {attributes.length} attribute{attributes.length > 1 ? "s" : ""}
                            </span>
                          </button>
                        </li>
                      );
                    })}
                    {!motifs.length && <li className="muted pad">No motif. See “Without a motif” for why.</li>}
                  </ul>
                ) : <Candidates run={run} candidates={others} />}
              </section>

              <main>
                <div className="toolbar">
                  <Segmented label="graph" value={mode} onChange={(m) => { setMode(m); setLayout(m === "map" ? "radial" : "layered"); clear(); }}
                             options={[...(record ? [["record", "Original record"] as [Mode, string]] : []), ["motif", "Motif"], ["map", "Patient map"]]} />
                  {(mode === "map" || mode === "motif") && <Segmented label="layout" value={layout} onChange={setLayout} options={[["radial", "Radial"], ["layered", "Layered"]]} />}
                  {mode === "motif" && (
                    <label>results <select value={results} aria-label="observation results"
                                           onChange={(e) => { setResults(e.target.value as typeof results); clear(); }}>
                      <option value="grouped">grouped</option><option value="all">each one</option><option value="hidden">hidden</option>
                    </select></label>
                  )}
                  {graph && <label><input type="checkbox" checked={edgeLabels} onChange={(e) => setEdgeLabels(e.target.checked)} /> link names</label>}
                  {mode === "motif" && graph && <label title="inferred knowledge statements: between two members, and about a member and the disease beyond what decided membership"><input type="checkbox" checked={memberLinks} onChange={(e) => setMemberLinks(e.target.checked)} /> inferred links</label>}
                  {mode === "motif" && graph && <label><input type="checkbox" checked={patientLinks} onChange={(e) => setPatientLinks(e.target.checked)} /> record links</label>}
                  {graph && <input type="search" placeholder="Find in graph" value={find} onChange={(e) => setFind(e.target.value)} aria-label="find in graph" />}
                </div>
                {mode === "motif" && motif && <MotifBanner motif={motif} />}
                {mode === "record" && record ? (
                  <div className="scroll"><RecordPanel key={record.patient_id} record={record} candidates={allCandidates} motifs={motifs}
                                                       onOpenMotif={openMotif} /></div>
                ) : graph && graph.nodes.length > (mode === "map" ? 1 : 0) ? (
                  <GraphCanvas graph={graph} layout={layout} query={find} showEdgeLabels={edgeLabels} labelKnowledge={mode === "motif"}
                               selected={node?.id ?? edge?.id ?? null}
                               onSelect={(n, e) => { setNode(n); setEdge(e); }}
                               onOpen={(n) => { if (n.id.startsWith("motif|")) openMotif(n.id.slice(6)); }} />
                ) : <p className="muted center">Nothing to draw: this patient has no motif.</p>}
                {graph && <div className="legend">
                  {legend.map((g) => (
                    <button key={g} className={hidden.has(g) ? "off" : ""} aria-pressed={!hidden.has(g)} onClick={() => toggle(g)}>
                      <i style={{ "--node": GROUPS[g].color } as React.CSSProperties} />{GROUPS[g].label}
                    </button>
                  ))}
                  <span className="grow" />
                  <span><i className="line support" />ties a member to the disease</span>
                  {mode === "motif" && <span><i className="line between" />inferred: relates two members</span>}
                  {mode === "motif" && <span><i className="line also" />inferred: also known with the disease (not membership)</span>}
                  <span><i className="line link" />reference to another recorded disease (never merged)</span>
                </div>}
              </main>

              <aside>
                {mode === "record" ? (
                  <div>
                    <div className="kicker">From record to motifs</div>
                    <h3>{patient}</h3>
                    <p className="note">The left list is what the pipeline built from the record above: one motif for each recorded disease with a matched attribute.
                      “in motif →” on a diagnosis opens the motif it belongs to. A diagnosis without a motif has no eligible knowledge relationship to a recorded attribute (see “Without a motif”).</p>
                    <ul className="list">
                      {motifs.map((m) => (
                        <li key={m.motif_id}><button onClick={() => openMotif(m.motif_id)}><span className="name">{motifTitle(m)}</span></button></li>
                      ))}
                      {!motifs.length && <li className="muted">No motif for this patient.</li>}
                    </ul>
                  </div>
                ) : mode === "motif" && motif ? (
                  <Inspector node={node} edge={edge} motif={motif} relations={run.relations} onPick={pick} onBack={clear}
                             related={run.byDisease.get(key(patient, motif.disease_key)) ?? []} />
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
                    <p className="note">Every recorded disease with a motif, the references between them (never merged),
                      and the recorded attributes matched to them. An attribute with a number is shared by that many motifs.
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
