// Two deterministic layouts (no physics, the same input always draws the same picture).
import type { GNode, Graph, Group } from "./build";

export interface Point { x: number; y: number; angle?: number }
export type Layout = "radial" | "layered";

const ORDER: Group[] = ["patient", "diagnosis", "disease", "related_disease", "medication", "measurement", "phenotype",
  "procedure", "results"];

const byGroup = (a: GNode, b: GNode) => ORDER.indexOf(a.group) - ORDER.indexOf(b.group) || a.label.localeCompare(b.label);
const TAU = Math.PI * 2;

/** a dependent disease is placed right after its cause, so the arrow between them stays short and visible */
function beside(g: Graph, sorted: GNode[]): GNode[] {
  const ids = new Set(sorted.map((n) => n.id));
  const dependents = new Map<string, GNode[]>();
  const placedAfter = new Set<string>();
  for (const e of g.edges) {
    if (!e.directed || !ids.has(e.source) || !ids.has(e.target)) continue;
    const node = sorted.find((n) => n.id === e.source)!;
    (dependents.get(e.target) ?? dependents.set(e.target, []).get(e.target)!).push(node);
    placedAfter.add(e.source);
  }
  const out: GNode[] = [];
  const put = (n: GNode) => { out.push(n); for (const d of dependents.get(n.id) ?? []) put(d); };
  for (const n of sorted) if (!placedAfter.has(n.id)) put(n);
  return out.length === sorted.length ? out : sorted;
}

export function radial(g: Graph): Map<string, Point> {
  const pos = new Map<string, Point>();
  const center = g.nodes.filter((n) => n.ring === 0);
  center.forEach((n, i) => pos.set(n.id, { x: (i - (center.length - 1) / 2) * 200, y: 0 }));
  const inner = beside(g, g.nodes.filter((n) => n.ring === 1).sort(byGroup));
  const r1 = Math.max(220, (inner.length * 66) / TAU);
  inner.forEach((n, i) => {
    const angle = Math.PI + (TAU * i) / Math.max(inner.length, 1);   // starts on the left: the record side
    pos.set(n.id, { x: r1 * Math.cos(angle), y: r1 * Math.sin(angle), angle });
  });
  // outer nodes follow the inner node they hang on, so links stay short and do not cross the centre
  const anchor = (n: GNode) => {
    for (const e of g.edges) {
      const other = e.source === n.id ? e.target : e.target === n.id ? e.source : null;
      const p = other ? pos.get(other) : undefined;
      if (p?.angle !== undefined) return p.angle;
    }
    return TAU * 2;                                                   // hangs on the disease itself: after the rest
  };
  const outer = g.nodes.filter((n) => n.ring === 2).map((n) => ({ n, a: anchor(n) }))
    .sort((p, q) => p.a - q.a || byGroup(p.n, q.n));
  const r2 = Math.max(r1 + 230, (outer.length * 24) / TAU);
  const start = outer.length && outer[0].a < TAU * 2 ? outer[0].a : Math.PI;
  outer.forEach(({ n }, i) => {
    const angle = start + (TAU * i) / Math.max(outer.length, 1);
    pos.set(n.id, { x: r2 * Math.cos(angle), y: r2 * Math.sin(angle), angle });
  });
  return pos;
}

export function layered(g: Graph): Map<string, Point> {
  const isMap = g.nodes.some((n) => n.id === "patient" && n.ring === 0);
  const pos = new Map<string, Point>();
  if (!isMap) {
    // a motif reads left to right: patient → diagnosis records → disease (references below it) → matched attributes → values
    const column = (n: GNode) => n.group === "patient" ? 0 : n.group === "diagnosis" ? 1 : n.group === "disease" ? 2
      : n.group === "related_disease" ? 5 : n.ring === 2 ? 4 : 3;
    const x = [0, 210, 440, 760, 1160];
    const gap = [64, 64, 64, 64, 52];
    const cols: GNode[][] = [[], [], [], [], [], []];
    for (const n of g.nodes) cols[column(n)].push(n);
    const neighbours = (n: GNode) => g.edges.filter((e) => e.source === n.id || e.target === n.id).map((e) => (e.source === n.id ? e.target : e.source));
    cols.forEach((col, c) => {
      if (c === 5) return;
      col.sort(byGroup);
      if (c === 4) {                     // values sit beside the finding they were read as, so their links do not cross
        const y = (n: GNode) => Math.min(...neighbours(n).map((id) => pos.get(id)?.y ?? Infinity));
        col.sort((a, b) => y(a) - y(b) || byGroup(a, b));
      }
      const per = c === 4 ? 24 : 30;
      col.forEach((n, i) => {
        const sub = Math.floor(i / per), row = i % per, rows = Math.min(per, col.length - sub * per);
        pos.set(n.id, { x: x[c] + sub * 250, y: (row - (rows - 1) / 2) * gap[c] });
      });
    });
    const d = cols[2].length ? pos.get(cols[2][0].id)! : { x: x[2], y: 0 };
    const below = Math.max(...[...pos.values()].map((p) => p.y), 0);
    cols[5].sort(byGroup).forEach((n, i) => pos.set(n.id, { x: d.x - 60 + (i % 3) * 120, y: Math.max(below, 60) + 90 + Math.floor(i / 3) * 70 }));
    return pos;
  }
  const column = (n: GNode) => [0, 2, 3][n.ring];
  const x = [0, 190, 400, 650];
  const cols: GNode[][] = [[], [], [], [], []];
  for (const n of g.nodes) cols[column(n)].push(n);
  cols.forEach((col, c) => {
    col.sort(byGroup);
    const per = c === 3 ? 22 : 40;
    col.forEach((n, i) => {
      const sub = Math.floor(i / per), row = i % per, rows = Math.min(per, col.length - sub * per);
      pos.set(n.id, { x: x[c] + sub * 215, y: (row - (rows - 1) / 2) * 38 });
    });
  });
  return pos;
}
