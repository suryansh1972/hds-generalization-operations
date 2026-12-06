import type { ReactNode } from "react";

export const words = (s: string | null | undefined) => (s ?? "").replace(/_/g, " ");

export function Chip({ tone = "neutral", title, children }: { tone?: string; title?: string; children: ReactNode }) {
  return <span className={`chip ${tone}`} title={title}>{children}</span>;
}

export function Section({ title, count, open, children }: { title: string; count?: number; open?: boolean; children: ReactNode }) {
  return (
    <details className="section" open={open}>
      <summary>{title}{count !== undefined && <span className="count">{count}</span>}</summary>
      <div className="body">{children}</div>
    </details>
  );
}

export function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="facts">
      {rows.filter(([, v]) => v !== undefined && v !== null && v !== "").map(([k, v]) => (
        <div key={k}><dt>{k}</dt><dd>{v}</dd></div>
      ))}
    </dl>
  );
}

/** whether a motif's qualifying support is exact, broader (parent disease) or both */
export function breadth(m: { members: { role: string; supporting?: string[] }[] }, relations: Map<string, { evidence_class: string }>) {
  const used = m.members.filter((x) => x.role === "attribute").flatMap((x) => x.supporting ?? [])
    .map((i) => relations.get(i)).filter(Boolean) as { evidence_class: string }[];
  const broad = used.filter((r) => r.evidence_class === "broader_external").length;
  return !used.length || !broad ? "exact" : broad === used.length ? "parent only" : "exact + parent";
}
