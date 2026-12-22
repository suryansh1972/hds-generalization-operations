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
