import { describe, expect, it } from "vitest";
import { buildRun, sectionsFromFiles } from "./data";
import { motifGraph, motifTitle, patientGraph, type Options } from "./graph/build";
import { layered, radial } from "./graph/layout";
import { dependencyRelation, files, motif, reduced, relation } from "./test/fixture";
import type { Motif, ReducedMotif, Relation } from "./types";

const rels = new Map([relation, dependencyRelation].map((r) => [r.relation_id, r as unknown as Relation]));
const opts = (o: Partial<Options> = {}): Options => ({ view: "enriched", results: "grouped", patientLinks: false, hidden: new Set(), ...o });
const draw = (o: Partial<Options> = {}) => motifGraph(motif as unknown as Motif, reduced as unknown as ReducedMotif, rels, opts(o));
const labels = (g: ReturnType<typeof draw>) => g.nodes.map((n) => n.label);

describe("loading", () => {
  it("builds a run from the CLI files and from a single API result", () => {
    const run = buildRun(sectionsFromFiles(files));
    expect(run.motifs.get("SYN-1")).toHaveLength(1);
    expect(run.candidates.get("SYN-1")![0].disease_label).toBe("Unsupported disease");
    const api = sectionsFromFiles([{ name: "result.json", text: JSON.stringify({ motifs: [motif], relations: [relation] }) }]);
    expect(buildRun(api).relations.get("r1")?.relation_type).toBe("INDICATION_broader_parent");
    expect(() => buildRun({})).toThrow(/motifs/);
  });
});

describe("motif graph", () => {
  it("shows knowledge rows only as links between recorded concepts, and marks what the reduced view removes", () => {
    const core = draw({ view: "core" }), full = draw();
    expect(labels(core).sort()).toEqual(labels(full).sort());                   // knowledge never adds a node
    expect(core.edges.some((e) => e.kind === "context")).toBe(false);
    expect(full.edges.some((e) => e.kind === "context")).toBe(true);
    expect(full.nodes.find((n) => n.label === "Low platelets")?.removed).toBe("entailed_by_the_recorded_disease_definition");
    const red = draw({ view: "reduced" });
    expect(labels(red)).not.toContain("Low platelets");
    expect(red.edges.some((e) => e.kind === "derived" || e.kind === "record")).toBe(true);
  });

  it("groups the observations of one finding without losing any, or shows each", () => {
    const grouped = draw().nodes.filter((n) => n.group === "results");
    expect(grouped).toHaveLength(1);
    expect(grouped[0].members).toHaveLength(2);
    expect(grouped[0].label).toContain("2 results, 2 out of range");
    expect(draw({ results: "all" }).nodes.filter((n) => n.group === "results")).toHaveLength(2);
    expect(draw({ results: "hidden" }).nodes.filter((n) => n.group === "results")).toHaveLength(0);
  });

  it("labels broader support as such and hides patient record links unless asked", () => {
    expect(draw().edges.find((e) => e.relationIds.includes("r1"))?.kind).toBe("broader");
    expect(draw().edges.some((e) => e.label.includes("has medication record"))).toBe(false);
    expect(draw({ patientLinks: true }).edges.some((e) => e.label.includes("has medication record"))).toBe(true);
  });

  it("never draws an edge to a hidden or missing node", () => {
    const g = draw({ hidden: new Set(["medication"]) });
    const ids = new Set(g.nodes.map((n) => n.id));
    expect(g.edges.every((e) => ids.has(e.source) && ids.has(e.target))).toBe(true);
  });

  it("lays out every node, deterministically", () => {
    for (const layout of [radial, layered]) {
      const g = draw();
      expect(layout(g).size).toBe(g.nodes.length);
      expect([...layout(g)]).toEqual([...layout(g)]);
    }
  });

  it("draws the patient map with shared attributes", () => {
    const second = { ...motif, motif_id: "mo2", disease_key: "KG:D3", disease_label: "Other disease", diseases: [], dependencies: [] } as unknown as Motif;
    const g = patientGraph("SYN-1", [motif as unknown as Motif, second], rels);
    expect(g.nodes.filter((n) => n.group === "disease")).toHaveLength(2);
    const meds = g.nodes.filter((n) => n.group === "medication");
    expect(meds).toHaveLength(2);                                                // one node per recorded medication
    expect(meds.every((n) => n.members.length === 2)).toBe(true);               // shared by both motifs
  });

  it("shows the related disease of a group and the dependency as a directed edge towards its cause", () => {
    const g = draw();
    expect(g.nodes.find((n) => n.label === "Related disease")?.group).toBe("related_disease");
    const dep = g.edges.find((e) => e.relationIds.includes("r2"))!;
    const ids = Object.fromEntries(g.nodes.map((n) => [n.id, n.label]));
    expect([ids[dep.source], ids[dep.target], dep.directed, dep.label]).toEqual(["Related disease", "Synthetic disease", true, "due to · different admissions"]);
    const map = patientGraph("SYN-1", [motif as unknown as Motif], rels);
    expect(map.nodes.map((n) => [n.label, n.group])).toContainEqual(["Related disease", "related_disease"]);
    expect(map.edges.find((e) => e.directed)?.label).toBe("due to · different admissions");
    expect(motifTitle(motif as unknown as Motif)).toBe("Synthetic disease + Related disease");
  });

  it("draws an association without a direction and marks links across admissions", () => {
    const g = draw();
    expect(g.edges.find((e) => e.relationIds.includes("r2"))).toMatchObject({ directed: true });
    expect(g.edges.find((e) => e.relationIds.includes("r2"))!.label).toContain("different admissions");
    const assoc = {
      ...motif, dependencies: [{ ...motif.dependencies[0], relation_type: "SNOMED_associated_with", category: "association", directed: false }],
      edges: motif.edges.map((e) => (e.rel === "SNOMED_due_to" ? { ...e, rel: "SNOMED_associated_with" } : e)),
    } as unknown as Motif;
    const h = motifGraph(assoc, reduced as unknown as ReducedMotif, rels, opts());
    expect(h.edges.find((e) => e.relationIds.includes("r2"))).toMatchObject({ directed: false });
    const map = patientGraph("SYN-1", [assoc], rels);
    expect(map.edges.find((e) => e.id.endsWith("|dep"))).toMatchObject({ directed: false });
  });

  it("separates redundancy from contextual relevance and draws a possible link without merging", () => {
    const g = draw();
    expect(g.nodes.find((n) => n.label === "Low platelets")).toMatchObject({ removedKind: "semantic_redundancy" });
    const other = { ...motif, motif_id: "mo7", disease_key: "KG:D7", disease_label: "Other episode disease", diseases: [],
      dependencies: [], possible_links: [] } as unknown as Motif;
    const map = patientGraph("SYN-1", [motif as unknown as Motif, other], rels);
    const link = map.edges.find((e) => e.kind === "possible")!;
    expect(link.label).toContain("different stays");
    expect(map.nodes.filter((n) => n.group === "disease")).toHaveLength(2);       // both motifs stay separate nodes
  });

  it("draws a knowledge row between two recorded members with its rows and exposure", () => {
    const g = draw();
    const link = g.edges.find((e) => e.label === "interaction")!;
    const ends = [link.source, link.target].map((id) => g.nodes.find((n) => n.id === id)!.label).sort();
    expect(ends).toEqual(["Interactdrug", "Synthdrug"]);                         // both recorded for the patient
    expect(link.rows?.[0].detail[0]).toBe("synthetic interaction text");
  });
});
