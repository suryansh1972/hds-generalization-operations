import { describe, expect, it } from "vitest";
import { buildRun, sectionsFromFiles } from "./data";
import { motifGraph, motifTitle, patientGraph, type Options } from "./graph/build";
import { layered, radial } from "./graph/layout";
import { dueToRelation, files, motif, relation, unsupportedRelation } from "./test/fixture";
import { statements } from "./panels/Reasoning";
import type { Motif } from "./types";

const m = motif as unknown as Motif;
const opts = (o: Partial<Options> = {}): Options => ({ results: "grouped", patientLinks: false, hidden: new Set(), ...o });
const draw = (o: Partial<Options> = {}) => motifGraph(m, opts(o));

describe("loading", () => {
  it("builds a run from the CLI files and from a single API result", () => {
    const run = buildRun(sectionsFromFiles(files));
    expect(run.motifs.get("SYN-1")).toHaveLength(1);
    expect(run.candidates.get("SYN-1")!.map((c) => c.status)).toEqual(["matched", "unmatched"]);
    expect(run.relations.get("r5")?.matched).toBe(false);
    const api = sectionsFromFiles([{ name: "result.json", text: JSON.stringify({ motifs: [motif], relations: [relation, unsupportedRelation, dueToRelation] }) }]);
    expect(buildRun(api).relations.get("r1")?.relation_type).toBe("INDICATION");
    expect(() => buildRun({})).toThrow(/motifs/);
  });
});

describe("motif graph", () => {
  it("draws the matched knowledge relationship as a support link with its native predicate", () => {
    const link = draw().edges.find((e) => e.relationIds.includes("r1"))!;
    expect(link.kind).toBe("support");
    expect(link.label).toBe("indication");
    expect(link.directed).toBe(true);
    expect(link.ends).toEqual(["Synthdrug", "Synthetic disease"]);
  });

  it("draws one edge per vertex pair holding every statement, directed only when they all read the same way", () => {
    const rec = (relation_id: string, relation_type: string, subject: string, object: string) =>
      ({ relation_id, relation_type, subject, object, direction: "", match: "exact", source: "S", source_ids: [], evidence: [], occurrence_fact_ids: [] });
    const one = (records: object[]) => ({ ...motif, edges: [...motif.edges.filter((e) => !e.relation_ids?.includes("r1")),
      { source: "d", target: "med", rel: "knowledge_relation", prov: "context", relation_ids: records.map((r: any) => r.relation_id),
        relation_types: [...new Set(records.map((r: any) => r.relation_type))].sort(), records }] }) as unknown as Motif;
    const same = motifGraph(one([rec("a", "INDICATION", "med", "d"), rec("b", "MEDRT_may_treat", "med", "d")]), opts());
    const both = same.edges.filter((e) => e.kind === "support" && e.relationIds.includes("a"));
    expect(both).toHaveLength(1);
    expect(both[0]).toMatchObject({ source: "med", target: "d", directed: true, label: "indication, may treat" });
    const mixed = motifGraph(one([rec("a", "INDICATION", "med", "d"), rec("c", "MEDRT_may_be_treated_by", "d", "med")]), opts());
    const pair = mixed.edges.filter((e) => e.kind === "support" && e.relationIds.includes("a"));
    expect(pair).toHaveLength(1);
    expect(pair[0]).toMatchObject({ directed: false, label: "indication, may be treated by" });
  });

  it("draws a statement between two members as a member link that can be hidden, and folds a source's inverse row", () => {
    const rec = (relation_id: string, relation_type: string, subject: string, object: string, reciprocal_of: string | null = null) =>
      ({ relation_id, relation_type, subject, object, reciprocal_of, direction: "medication->measurement_phenotype", match: "exact",
        source: "UMLS", source_ids: [], evidence: [], occurrence_fact_ids: [] });
    const records = [rec("x", "MEDRT_may_treat", "med", "lab", "y"), rec("y", "MEDRT_may_be_treated_by", "lab", "med", "x")];
    const linked = { ...motif, edges: [...motif.edges, { source: "lab", target: "med", rel: "knowledge_relation", prov: "context",
      relation_ids: ["x", "y"], relation_types: ["MEDRT_may_be_treated_by", "MEDRT_may_treat"], records }] } as unknown as Motif;
    const between = motifGraph(linked, opts()).edges.filter((e) => e.kind === "between");
    expect(between).toHaveLength(1);
    expect(motifGraph(linked, opts({ memberLinks: false })).edges.some((e) => e.kind === "between")).toBe(false);
    expect(motifGraph(linked, opts()).nodes.map((n) => n.id).sort()).toEqual(draw().nodes.map((n) => n.id).sort());   // no vertex added
    const said = statements(linked).between;
    expect(said).toHaveLength(1);
    expect(said[0]).toHaveLength(1);                                                     // one fact, stated both ways
    expect(said[0][0]).toMatchObject({ bothWays: true, subject: { member_id: "med" }, object: { member_id: "lab" } });
  });

  it("names what decided membership on a member-disease edge and lists inferred statements apart", () => {
    const rec = (relation_id: string, relation_type: string) =>
      ({ relation_id, relation_type, subject: "d", object: "lab", direction: "disease->measurement", match: "exact", source: "SNOMED CT",
         source_ids: [], evidence: [], occurrence_fact_ids: [] });
    const lab = motif.edges.find((e: any) => e.relation_ids?.includes("r4"))!;
    const withIsA = { ...motif, edges: [...motif.edges.filter((e) => e !== lab),
      { ...lab, relation_ids: ["r4", "x"], relation_types: ["SNOMED_interprets", "SNOMED_is_a"],
        records: [rec("r4", "SNOMED_interprets"), rec("x", "SNOMED_is_a")] }] } as unknown as Motif;
    const e = motifGraph(withIsA, opts()).edges.find((g) => g.relationIds.includes("x"))!;
    expect(e).toMatchObject({ kind: "support", label: "interprets", also: ["is a"] });
    expect(motifGraph(withIsA, opts({ memberLinks: false })).edges.find((g) => g.relationIds.includes("x"))!.also).toBeUndefined();
  });

  it("draws a referenced disease beside the motif as a reference, never a member, and one node per repeated diagnosis", () => {
    const g = draw();
    const ref = g.nodes.find((n) => n.label === "Related disease")!;
    expect(ref).toMatchObject({ group: "related_disease", members: [] });
    expect(ref.link?.relation_type).toBe("SNOMED_due_to");
    expect(g.edges.find((e) => e.kind === "link")).toMatchObject({ label: "due to", directed: true });
    const twice = { ...motif, members: [...motif.members, { ...motif.members[1], member_id: "dx2" }],
      edges: [...motif.edges, { source: "p", target: "dx2", rel: "has_diagnosis", prov: "context", relation_ids: [] }] } as unknown as Motif;
    const dx = motifGraph(twice, opts()).nodes.filter((n) => n.group === "diagnosis");
    expect(dx).toHaveLength(1);
    expect(dx[0]).toMatchObject({ badge: "2" });
    expect(dx[0].members).toHaveLength(2);
  });

  it("groups the observations of one finding without losing any, or shows each", () => {
    const grouped = draw().nodes.filter((n) => n.group === "results");
    expect(grouped).toHaveLength(1);
    expect(grouped[0].members).toHaveLength(2);
    expect(grouped[0].label).toContain("2 results, 2 out of range");
    expect(draw({ results: "all" }).nodes.filter((n) => n.group === "results")).toHaveLength(2);
    expect(draw({ results: "hidden" }).nodes.filter((n) => n.group === "results")).toHaveLength(0);
  });

  it("hides patient record links unless asked", () => {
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
});

describe("patient map", () => {
  it("shows a disease reference as a directed link, never a merge, and shares attributes between motifs", () => {
    const second = { ...motif, motif_id: "mo2", disease_key: "KG:D3", disease_label: "Other disease", disease_links: [] } as unknown as Motif;
    const g = patientGraph("SYN-1", [m, second]);
    expect(g.nodes.filter((n) => n.group === "disease")).toHaveLength(2);
    const related = g.nodes.find((n) => n.label === "Related disease")!;
    expect(related.group).toBe("related_disease");                              // referenced, not a motif of its own
    const link = g.edges.find((e) => e.kind === "link")!;
    expect(link).toMatchObject({ directed: true, label: "due to" });
    expect(g.nodes.find((n) => n.id === link.target)).toBe(related);
    const meds = g.nodes.filter((n) => n.group === "medication");
    expect(meds).toHaveLength(1);
    expect(meds[0].members).toHaveLength(2);                                      // shared by both motifs
    expect(motifTitle(m)).toBe("Synthetic disease");
  });
});
