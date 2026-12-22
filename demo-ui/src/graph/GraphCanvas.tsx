// SVG graph with pan, zoom, drag, hover highlighting and selection. No graph library.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { GROUPS, shortLabel, type GEdge, type GNode, type Graph } from "./build";
import { layered, radial, type Layout, type Point } from "./layout";

const RADIUS: Record<string, number> = { patient: 17, disease: 15, related_disease: 13, diagnosis: 9, medication: 10, measurement: 10,
  phenotype: 10, procedure: 10, results: 8 };
interface Transform { x: number; y: number; k: number }

export function GraphCanvas({ graph, layout, selected, query, showEdgeLabels, labelKnowledge = true, onSelect, onOpen }: {
  graph: Graph;
  layout: Layout;
  selected: string | null;
  query: string;
  showEdgeLabels: boolean;
  labelKnowledge?: boolean;       // always name the knowledge arrows (a motif); off on the busy patient map
  onSelect: (node: GNode | null, edge: GEdge | null) => void;
  onOpen?: (node: GNode) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 900, h: 640 });
  const [t, setT] = useState<Transform>({ x: 450, y: 320, k: 1 });
  const [moved, setMoved] = useState<Map<string, Point>>(new Map());
  const [hover, setHover] = useState<string | null>(null);
  const drag = useRef<{ id: string | null; x: number; y: number; dist: number } | null>(null);

  const base = useMemo(() => (layout === "radial" ? radial(graph) : layered(graph)), [graph, layout]);
  const at = useCallback((id: string) => moved.get(id) ?? base.get(id) ?? { x: 0, y: 0 }, [moved, base]);

  const fit = useCallback(() => {
    const pts = [...base.values()];
    if (!pts.length) return;
    const xs = pts.map((p) => p.x), ys = pts.map((p) => p.y);
    const pad = layout === "radial" ? 170 : 130;
    const minX = Math.min(...xs) - pad, maxX = Math.max(...xs) + pad + (layout === "layered" ? 280 : 0);
    const minY = Math.min(...ys) - pad / 2, maxY = Math.max(...ys) + pad / 2;
    const k = Math.min(1.6, size.w / (maxX - minX), size.h / (maxY - minY));
    setT({ k, x: size.w / 2 - (k * (minX + maxX)) / 2, y: size.h / 2 - (k * (minY + maxY)) / 2 });
  }, [base, size, layout]);

  useEffect(() => {
    const el = box.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth || 900, h: el.clientHeight || 640 }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  useEffect(() => { setMoved(new Map()); fit(); }, [fit]);

  const zoom = useCallback((factor: number, cx: number, cy: number) => setT((v) => {
    const k = Math.min(4, Math.max(0.05, v.k * factor));
    return { k, x: cx - ((cx - v.x) * k) / v.k, y: cy - ((cy - v.y) * k) / v.k };
  }), []);

  useEffect(() => {                                   // a non-passive listener, so the page does not scroll
    const el = box.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      zoom(Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top);
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, [zoom]);

  const near = useMemo(() => {
    const focus = hover ?? selected;
    if (!focus) return null;
    const set = new Set([focus]);
    for (const e of graph.edges) {
      if (e.source === focus) set.add(e.target);
      if (e.target === focus) set.add(e.source);
      if (e.id === focus) { set.add(e.source); set.add(e.target); }
    }
    return set;
  }, [hover, selected, graph]);
  const found = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? new Set(graph.nodes.filter((n) => n.label.toLowerCase().includes(q)).map((n) => n.id)) : null;
  }, [query, graph]);

  const down = (e: React.PointerEvent, id: string | null) => {
    e.stopPropagation();
    drag.current = { id, x: e.clientX, y: e.clientY, dist: 0 };
  };
  const move = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y;
    d.x = e.clientX; d.y = e.clientY; d.dist += Math.abs(dx) + Math.abs(dy);
    if (d.id) {
      const p = at(d.id);
      setMoved((m) => new Map(m).set(d.id!, { ...p, x: p.x + dx / t.k, y: p.y + dy / t.k }));
    } else setT((v) => ({ ...v, x: v.x + dx, y: v.y + dy }));
  };
  const up = () => {
    const d = drag.current;
    drag.current = null;
    if (d && d.dist < 4 && d.id === null) onSelect(null, null);
  };

  // when the whole motif is fitted into a small canvas, text and nodes keep a readable size on screen
  const inv = Math.min(2.2, Math.max(1, 1 / t.k));
  const dim = (id: string) => (near ? !near.has(id) : found ? !found.has(id) : false);
  const detailed = t.k > 0.42 || graph.nodes.length < 40;
  // statements between members are named on the graph only while there are few of them (else on hover / selection)
  const nameBetween = graph.edges.filter((e) => e.kind === "between").length <= 2;

  return (
    <div className="canvas" ref={box} onPointerDown={(e) => down(e, null)} onPointerMove={move} onPointerUp={up}
         onPointerLeave={() => { drag.current = null; }}>
      <svg width="100%" height="100%" role="img" aria-label="graph">
        <defs>
          <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M0,0 L10,5 L0,10 z" className="arrowhead" />
          </marker>
        </defs>
        <g transform={`translate(${t.x},${t.y}) scale(${t.k})`}>
          {graph.edges.map((e) => {
            const a = at(e.source), b = at(e.target);
            const lit = near ? near.has(e.source) && near.has(e.target) : false;
            const faded = near ? !lit : found ? !(found.has(e.source) || found.has(e.target)) : false;
            const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
            // the name sits near the attribute end, where the arrows have spread apart
            const t = e.kind === "support" ? (b.x >= a.x ? 0.74 : 0.26) : 0.5, u = 1 - t;
            const tag = layout === "layered"
              ? { x: u ** 3 * a.x + 3 * u * u * t * mid.x + 3 * u * t * t * mid.x + t ** 3 * b.x, y: u ** 3 * a.y + 3 * u * u * t * a.y + 3 * u * t * t * b.y + t ** 3 * b.y }
              : { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t };
            // two members sit in one column: their statement is an arc to the right, past the labels; wider spans arc further
            const arc = e.kind === "between" && layout === "layered" ? Math.min(400, 290 + 0.3 * Math.abs(b.y - a.y)) : 0;
            const path = arc
              ? `M${a.x},${a.y} C${Math.max(a.x, b.x) + arc},${a.y} ${Math.max(a.x, b.x) + arc},${b.y} ${b.x},${b.y}`
              : layout === "layered"
              ? `M${a.x},${a.y} C${mid.x},${a.y} ${mid.x},${b.y} ${b.x},${b.y}`
              : `M${a.x},${a.y} L${b.x},${b.y}`;
            if (arc) Object.assign(tag, { x: Math.max(a.x, b.x) + 0.75 * arc, y: mid.y + 4 });
            return (
              <g key={e.id} className={`edge ${e.kind}${lit ? " lit" : ""}${faded ? " faded" : ""}`}>
                <path d={path} markerEnd={e.directed ? "url(#arrow)" : undefined} vectorEffect="non-scaling-stroke" />
                {e.also && <path d={path} className="also" transform={`translate(0 ${4 * inv})`} vectorEffect="non-scaling-stroke" />}
                <path d={path} className="hit" onPointerDown={(ev) => ev.stopPropagation()}
                      onClick={() => onSelect(null, e)}><title>{e.label}</title></path>
                {(showEdgeLabels || (labelKnowledge && (e.kind === "support" || e.kind === "link" || (e.kind === "between" && nameBetween))) || selected === e.id || (lit && hover !== null)) && !faded && detailed && (
                  <text x={tag.x} y={tag.y - 5 * inv} textAnchor="middle" style={{ fontSize: `${10.5 * inv}px` }}>{shortLabel(e.label, 40)}</text>
                )}
                {e.also && !faded && detailed && (
                  <text className="also" x={tag.x} y={tag.y + 13 * inv} textAnchor="middle" style={{ fontSize: `${10 * inv}px` }}>+ {shortLabel(e.also.join(", "), 36)}</text>
                )}
              </g>
            );
          })}
          {graph.nodes.map((n) => {
            const p = at(n.id), r = (RADIUS[n.group] ?? 8) * Math.min(inv, 1.6);
            const hub = (n.group === "disease" || n.group === "related_disease") && n.ring === 0 || n.group === "patient";
            const rotate = layout === "radial" && !hub && p.angle !== undefined;
            const left = p.angle !== undefined && Math.cos(p.angle) < 0;
            const deg = rotate ? (p.angle! * 180) / Math.PI + (left ? 180 : 0) : 0;
            const under = layout === "layered" && ["patient", "diagnosis", "disease", "related_disease"].includes(n.group);
            const anchor = (hub && layout === "radial") || under ? "middle" : left ? "end" : "start";
            const dx = anchor === "middle" ? 0 : left ? -(r + 6) : r + 6;
            return (
              <g key={n.id} transform={`translate(${p.x},${p.y})`} tabIndex={0} role="button" aria-label={n.label}
                 className={`node${selected === n.id ? " selected" : ""}${dim(n.id) ? " faded" : ""}`}
                 style={{ "--node": GROUPS[n.group].color } as React.CSSProperties}
                 onPointerDown={(e) => down(e, n.id)}
                 onClick={(e) => { e.stopPropagation(); onSelect(n, null); }}
                 onDoubleClick={() => onOpen?.(n)}
                 onKeyDown={(e) => { if (e.key === "Enter") onSelect(n, null); }}
                 onPointerEnter={() => setHover(n.id)} onPointerLeave={() => setHover(null)}>
                {n.group === "disease" || n.group === "related_disease" ? <rect x={-r} y={-r} width={2 * r} height={2 * r} rx={5} />
                  : n.group === "diagnosis" ? <path d={`M0,${-r} L${r},0 L0,${r} L${-r},0 Z`} />
                  : <circle r={r} />}
                {n.badge && <text className="badge" y={3 * inv} textAnchor="middle" style={{ fontSize: `${9 * inv}px` }}>{n.badge}</text>}
                {(detailed || hub || n.ring < 2 || hover === n.id || selected === n.id) && (
                  <text className="label" transform={rotate ? `rotate(${deg})` : undefined} x={dx}
                        y={under && n.group === "diagnosis" ? -r - 7 * inv : anchor === "middle" ? r + 14 * inv : 4 * inv} textAnchor={anchor} style={{ fontSize: `${12 * inv}px` }}>
                    {shortLabel(n.label, n.group === "results" ? 52 : under ? 26 : 34)}
                  </text>
                )}
                <title>{n.label}</title>
              </g>
            );
          })}
        </g>
      </svg>
      <div className="zoom" onPointerDown={(e) => e.stopPropagation()}>
        <button onClick={() => zoom(1.3, size.w / 2, size.h / 2)} aria-label="zoom in">+</button>
        <button onClick={() => zoom(1 / 1.3, size.w / 2, size.h / 2)} aria-label="zoom out">−</button>
        <button onClick={() => { setMoved(new Map()); fit(); }}>Fit</button>
      </div>
    </div>
  );
}
