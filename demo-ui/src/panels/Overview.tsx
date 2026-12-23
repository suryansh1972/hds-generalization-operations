import { GROUPS, groupOf } from "../graph/build";
import type { Motif, Run } from "../types";
import { words } from "./ui";

/** good first motifs to open: several kinds of matched attribute, small enough to read, one per patient */
export function featuredMotifs(run: Run, n = 8): Motif[] {
  const all = [...run.motifs.values()].flat();
  const score = (m: Motif) => {
    const attrs = m.members.filter((x) => x.role === "attribute");
    const kinds = new Set(attrs.map((a) => a.kind)).size;
    const ids = new Set(attrs.map((a) => a.member_id));
    const between = m.edges.filter((e) => e.rel === "fhir_reference" && ids.has(e.source) && ids.has(e.target)).length;
    return attrs.length > 10 ? -1 : kinds * 10 + Math.min(attrs.length, 6) + ((m.disease_links?.length ?? 0) > 0 ? 1 : 0) + Math.min(between, 4) * 2;
  };
  const ranked = all.map((m) => ({ m, s: score(m) })).filter((x) => x.s > 0)
    .sort((a, b) => b.s - a.s || a.m.motif_id.localeCompare(b.m.motif_id));
  const seen = new Set<string>(), out: Motif[] = [];
  for (const { m } of ranked) {
    if (seen.has(m.patient_id)) continue;
    seen.add(m.patient_id); out.push(m);
    if (out.length === n) break;
  }
  return out;
}

export function AttributeKinds({ motif }: { motif: Motif }) {
  const attrs = motif.members.filter((x) => x.role === "attribute");
  const by = attrs.reduce<Record<string, number>>((acc, a) => { const g = groupOf(a); acc[g] = (acc[g] ?? 0) + 1; return acc; }, {});
  return (
    <span className="kinds" title={Object.entries(by).map(([g, k]) => `${k} ${GROUPS[g as keyof typeof GROUPS].label.toLowerCase()}`).join(", ")}>
      {Object.keys(by).sort().map((g) => <i key={g} style={{ "--node": GROUPS[g as keyof typeof GROUPS].color } as React.CSSProperties} />)}
    </span>
  );
}

function Bars({ title, data }: { title: string; data: Record<string, number> }) {
  const rows = Object.entries(data ?? {}).sort((a, b) => b[1] - a[1]);
  const max = Math.max(1, ...rows.map(([, n]) => n));
  if (!rows.length) return null;
  return (
    <section className="card">
      <h4>{title}</h4>
      {rows.map(([k, n]) => (
        <div key={k} className="bar"><span>{words(k)}</span><i><b style={{ width: `${(100 * n) / max}%` }} /></i><em>{n.toLocaleString()}</em></div>
      ))}
    </section>
  );
}

export function Overview({ run, onOpen, onOpenMotif }: {
  run: Run; onOpen: (patient: string) => void; onOpenMotif: (patient: string, motif: string) => void;
}) {
  const r = run.report;
  const kpis: [string, number | undefined, string][] = [
    ["motifs", r.motifs, "matched recorded diseases"],
    ["unmatched anchors", r.unmatched_anchors, "recorded diseases with no motif"],
    ["patients with motifs", r.patients_with_motifs, `of ${r.patients ?? run.patients.length}`],
    ["matched relations", r.matched_relation_records, "eligible knowledge relationships"],
    ["unsupported matches", r.unmatched_relation_records, "kept with their reason"],
    ["disease links", r.disease_links, "references, never merged"],
    ["unrecorded KG nodes", r.unrecorded_kg_nodes_in_motifs, "in motifs"],
  ];
  const busiest = [...run.patients].sort((a, b) => b.motifs - a.motifs);
  const featured = featuredMotifs(run);
  return (
    <div className="overview">
      <h2>Run overview</h2>
      <p className="note">Research candidates built from the patient's recorded concepts; knowledge decides which belong together; the lines are what the record itself links. Not clinically validated.</p>
      <div className="hero">
        <h4>One motif = one recorded disease + the patient's own records that knowledge ties to it</h4>
        <ol>
          <li>Pick a motif below (or a patient on the left).</li>
          <li>The graph shows the patient's records in the motif: diagnosis records and their disease, matched drugs, lab findings, symptoms, procedures and the measured values.</li>
          <li>Every line is a reference the patient's own FHIR record states (each record refers to the patient; pink lines: one record refers to another, e.g. an administration to its order), or a dotted SemGen link (concept, bucket, interpretation). Click a line for its FHIR path.</li>
          <li>Why a record belongs to the disease is general knowledge (e.g. <i>indication</i>, <i>may treat</i>, <i>interprets</i>): explained in the panel, never drawn as a line.</li>
          <li>Open <b>How this motif was built</b> on the right: the steps from recorded diagnosis to every member, in plain sentences, with what the motif does not claim.</li>
          <li>Orange dashed boxes are other recorded diseases the anchor is related to: references, never merged.</li>
          <li>Lab values are marked low / normal / high against the lab's own range. A lab finding (e.g. <i>platelet count below reference range</i>) appears only when the data provider interpreted the result and that interpretation agrees with the mark. SemGen never turns a value into a finding or a diagnosis.</li>
        </ol>
      </div>
      {featured.length > 0 && (
        <section className="card">
          <h4>Start here: example motifs</h4>
          <div className="featured">
            {featured.map((m) => {
              const attrs = m.members.filter((x) => x.role === "attribute");
              return (
                <button key={m.motif_id} onClick={() => onOpenMotif(m.patient_id, m.motif_id)}>
                  <b>{m.disease_label}</b>
                  <small><AttributeKinds motif={m} /> {attrs.length} matched attribute{attrs.length === 1 ? "" : "s"} · {m.patient_id}</small>
                  <small>{attrs.slice(0, 3).map((a) => a.label).join(", ")}{attrs.length > 3 ? "…" : ""}</small>
                </button>
              );
            })}
          </div>
        </section>
      )}
      <div className="kpis">
        {kpis.map(([label, n, sub]) => (
          <div key={label} className="kpi"><b>{n?.toLocaleString() ?? "–"}</b><span>{label}</span><small>{sub}</small></div>
        ))}
      </div>
      <div className="cards">
        <Bars title="Matched relations by type" data={r.matched_relations_by_type} />
        <Bars title="Patient attributes in motifs" data={r.grounded_attributes_by_kind} />
        <Bars title="Anchors without a motif, by coverage reason" data={r.unmatched_anchors_by_coverage_reason} />
        <Bars title="Unsupported matches, by reason" data={r.unmatched_relations_by_reason} />
        <Bars title="Disease links by type" data={r.disease_links_by_relation_type} />
        <section className="card">
          <h4>Patients with most motifs</h4>
          <div className="tiles">
            {busiest.slice(0, 24).map((p) => (
              <button key={p.patient_id} onClick={() => onOpen(p.patient_id)}>{p.patient_id}<span>{p.motifs}</span></button>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}
