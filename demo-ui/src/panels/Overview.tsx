import type { Run } from "../types";
import { words } from "./ui";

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

export function Overview({ run, onOpen }: { run: Run; onOpen: (patient: string) => void }) {
  const r = run.report;
  const kpis: [string, number | undefined, string][] = [
    ["motifs", r.motifs, "qualified disease groups"],
    ["multi-disease motifs", r.multi_disease_motifs, "linked by SNOMED CT dependencies"],
    ["patients with motifs", r.patients_with_motifs, `of ${r.patients ?? run.patients.length}`],
    ["contextual only", r.candidates_by_status?.contextual_only, "candidates, not motifs"],
    ["isolated", r.candidates_by_status?.isolated, "no typed relation"],
    ["context nodes", r.context_concepts, "external knowledge shown"],
  ];
  const busiest = [...run.patients].sort((a, b) => b.motifs - a.motifs);
  return (
    <div className="overview">
      <h2>Run overview</h2>
      <p className="note">Research candidates supported by external knowledge and terminology. Not clinically validated.</p>
      <div className="kpis">
        {kpis.map(([label, n, sub]) => (
          <div key={label} className="kpi"><b>{n?.toLocaleString() ?? "–"}</b><span>{label}</span><small>{sub}</small></div>
        ))}
      </div>
      <div className="cards">
        <Bars title="Motifs by relation type" data={r.motifs_by_relation_type} />
        <Bars title="Disease grouping relations" data={r.grouping_dependencies_by_relation_type} />
        <Bars title="Knowledge rows by seed" data={r.knowledge_rows_by_seed_type} />
        <Bars title="Active interactions by recorded exposure" data={r.active_interaction_rows_by_exposure} />
        <Bars title="Disease grouping by category" data={r.grouping_links_by_category} />
        <Bars title="How motifs are supported" data={r.motifs_by_support_breadth} />
        <Bars title="Patient attributes in motifs" data={r.grounded_attributes_by_kind} />
        <Bars title="Context nodes by category" data={r.context_category_memberships} />
        <Bars title="Removed in reduced views" data={r.removed_by_reason} />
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
