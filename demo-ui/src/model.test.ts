import { describe, expect, it } from "vitest";
import { buildRun, sectionsFromFiles } from "./data";
import { motifGraph, motifTitle, patientGraph, type Options } from "./graph/build";
import { layered, radial } from "./graph/layout";
import { dueToRelation, files, medrtRelation, motif, relation, unsupportedRelation } from "./test/fixture";
import { references, statements } from "./panels/Reasoning";
import type { Motif, Relation } from "./types";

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
  it("never draws knowledge as an edge: membership is explained from supporting, not drawn", () => {
    const g = draw({ patientLinks: true });
    const med = g.nodes.find((n) => n.id === "med")!, d = g.nodes.find((n) => n.group === "disease")!;
    expect(g.edges.some((e) => new Set([e.source, e.target]).has(med.id) && new Set([e.source, e.target]).has(d.id))).toBe(false);
    const legacy = { ...motif, edges: [...motif.edges, { source: "med", target: "d", rel: "knowledge_relation", prov: "context",
      relation_ids: ["r1"], records: [{ relation_id: "r1", relation_type: "INDICATION" }] }] } as unknown as Motif;
    expect(motifGraph(legacy, opts({ patientLinks: true })).edges).toEqual(g.edges);     // an older run's knowledge edge: not drawn
    const why = statements(m, [relation, medrtRelation] as unknown as Relation[]);
    expect(why.get("med")!.map((s) => [s.record.relation_type, s.subject?.member_id, s.object?.member_id])).toEqual([["INDICATION", "med", "d"]]);
    expect(why.get("med2")!.map((s) => s.record.relation_id)).toEqual(["r6"]);
  });

  it("draws a recorded FHIR reference between two members with its path and direction, and keeps its records", () => {
    const between = draw().edges.filter((e) => e.kind === "between");
    expect(between).toHaveLength(1);
    expect(between[0]).toMatchObject({ source: "med", target: "med2", directed: true, label: "request",
                                       paths: ["MedicationAdministration.request"] });
    expect(between[0].records![0].assertions).toEqual([["MedicationAdministration/a1", "MedicationRequest/q1"]]);
    expect(references(m).map((r) => [r.path, r.subject?.member_id, r.object?.member_id])).toEqual([
      ["MedicationAdministration.request", "med", "med2"]]);
  });

  it("keeps several paths between two members on one edge, undirected when they read both ways", () => {
    const two = { ...motif, edges: motif.edges.map((e: any) => e.rel !== "fhir_reference" ? e : { ...e, records: [...e.records,
      { source: "FHIR", path: "MedicationRequest.basedOn", subject: "med2", object: "med", assertions: [["MedicationRequest/q1", "MedicationAdministration/a1"]] }] }) } as unknown as Motif;
    const between = motifGraph(two, opts()).edges.filter((e) => e.kind === "between");
    expect(between).toHaveLength(1);
    expect(between[0]).toMatchObject({ directed: false, label: "request, based on" });
  });

  it("draws patient links as recorded references and SemGen's own links as structural", () => {
    const g = draw({ patientLinks: true });
    expect(g.edges.find((e) => e.label === "has medication record" && e.target === "med")).toMatchObject({
      kind: "record", paths: ["MedicationAdministration.subject"] });
    expect(g.edges.filter((e) => e.label === "interpreted as").every((e) => e.kind === "derived")).toBe(true);
    expect(g.edges.find((e) => e.label === "resolves to")?.kind).toBe("derived");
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
    expect(meds).toHaveLength(2);
    expect(meds.every((n) => n.members.length === 2)).toBe(true);                 // shared by both motifs
    expect(g.edges.filter((e) => e.kind === "member").every((e) => e.label === "in motif")).toBe(true);   // no predicate drawn
    expect(motifTitle(m)).toBe("Synthetic disease");
  });
});
