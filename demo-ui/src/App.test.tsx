// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { files, filesWithRecord } from "./test/fixture";

const serve = (present: boolean, set = files) => vi.stubGlobal("fetch", async (url: string) => {
  const file = present ? set.find((f) => url === `/run/${f.name}`) : undefined;
  return { ok: true, text: async () => file?.text ?? "<!doctype html>" } as Response;
});

afterEach(() => { cleanup(); vi.unstubAllGlobals(); window.history.replaceState(null, "", "/"); });

const openPatient = async () => {
  const nav = await screen.findByRole("navigation");
  fireEvent.click(within(nav).getByRole("button", { name: /^SYN-1/ }));
};

describe("app", () => {
  beforeEach(() => serve(true));

  it("loads the bundled run, opens a patient, draws the motif and explains a node and a link", async () => {
    render(<App />);
    await openPatient();
    expect(screen.getByRole("img", { name: "graph" })).toBeTruthy();
    expect(screen.getAllByText("Related disease").length).toBeGreaterThan(0);          // a disease reference, never a merge
    fireEvent.click(screen.getByRole("button", { name: "Synthdrug" }));
    expect(screen.getByText("matched")).toBeTruthy();
    expect(screen.getByText("SNOMED CT 1")).toBeTruthy();                             // HDS code, apart from the record's
    expect(screen.getByText("RxNorm 111")).toBeTruthy();
    expect(screen.getByText("dose raised")).toBeTruthy();
    expect(screen.getByText(/5 → 10 mg/)).toBeTruthy();
    expect(screen.getByText("synthetic evidence")).toBeTruthy();
    expect(screen.getByText("Synthdrug 5 mg")).toBeTruthy();
  });

  it("lists the anchors without a motif with their coverage reason and the unsupported matches", async () => {
    render(<App />);
    await openPatient();
    expect(screen.getByText(/Knowledge that did not support a match/)).toBeTruthy();
    expect(screen.getByText("the sources conflict on the relation")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Without a motif \(1\)/ }));
    expect(screen.getByText("Unsupported disease")).toBeTruthy();
    expect(screen.getAllByText(/no recorded attribute is related to it/).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Patient map" }));
    expect(screen.getByText("Derived statements without full support")).toBeTruthy();
  });

  it("explains the motif in plain statements and opens a statement's node", async () => {
    render(<App />);
    await openPatient();
    expect(screen.getByText("Why these records are members")).toBeTruthy();
    expect(screen.getByText("How the graph is drawn: only what the record links")).toBeTruthy();
    fireEvent.click(screen.getAllByTitle("show it in the graph").find((b) => b.textContent?.includes("Synthdrug"))!);
    expect(screen.getByText("Synthdrug 5 mg")).toBeTruthy();                       // the node's detail
    fireEvent.click(screen.getByRole("button", { name: "← motif summary" }));
    expect(screen.getByText("Why these records are members")).toBeTruthy();
  });

  it("opens example motifs from the overview", async () => {
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /Synthetic disease/ }));
    expect(screen.getByRole("img", { name: "graph" })).toBeTruthy();
  });

  it("shows the original record, before any motif, and links its diagnoses to the motif", async () => {
    serve(true, filesWithRecord);
    render(<App />);
    await openPatient();
    fireEvent.click(screen.getByRole("button", { name: "Original record" }));
    expect(screen.getByText("Original record · before any motif")).toBeTruthy();
    expect(screen.queryByRole("img", { name: "graph" })).toBeNull();
    expect(screen.getByText("Related disease")).toBeTruthy();                      // a recorded diagnosis, as stated
    expect(screen.getByText("Unsupported disease")).toBeTruthy();
    expect(screen.getAllByText("no motif").length).toBeGreaterThan(0);              // what the pipeline made of it
    expect(screen.getByText("5 mg, 10 mg · PO")).toBeTruthy();                      // grouped medication events
    expect(screen.getByText(/recorded range 150–400 K\/uL/)).toBeTruthy();
    expect(screen.getByText(/4 readings HDS added/)).toBeTruthy();                  // counted, not mixed into the record
    expect(screen.getByText("References in the record (FHIR)")).toBeTruthy();     // the record's own references, as written
    expect(screen.getByText("Synthdrug hydrochloride")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("find in record"), { target: { value: "platelet" } });
    expect(screen.queryByText("Related disease")).toBeNull();
    fireEvent.change(screen.getByLabelText("find in record"), { target: { value: "" } });
    fireEvent.click(screen.getAllByRole("button", { name: "in motif →" })[0]);
    expect(screen.getByRole("img", { name: "graph" })).toBeTruthy();                // the motif the diagnosis belongs to
    fireEvent.click(screen.getByRole("button", { name: "Original record" }));
    expect(screen.getByText("Original record · before any motif")).toBeTruthy();
  });

  it("asks for a run when none is bundled", async () => {
    serve(false);
    render(<App />);
    expect(await screen.findByText("Open a run")).toBeTruthy();
  });
});
