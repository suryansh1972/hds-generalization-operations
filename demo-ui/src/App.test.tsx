// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { files, filesWithContext, filesWithRecord } from "./test/fixture";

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

  it("loads the bundled run, opens a patient, draws the motif and explains a node", async () => {
    render(<App />);
    await openPatient();
    expect(screen.getByRole("img", { name: "graph" })).toBeTruthy();
    expect(screen.getByText("parent only")).toBeTruthy();
    expect(screen.getAllByText("Other episode disease").length).toBeGreaterThan(0);   // the possible link, not merged
    fireEvent.click(screen.getByRole("button", { name: "Synthdrug" }));
    expect(screen.getByText("broader support")).toBeTruthy();
    expect(screen.getByText("SNOMED CT 1")).toBeTruthy();                         // HDS code, apart from the record's
    expect(screen.getByText("RxNorm 111")).toBeTruthy();
    expect(screen.getByText("dose raised")).toBeTruthy();
    expect(screen.getByText(/5 → 10 mg/)).toBeTruthy();
    expect(screen.getByText("synthetic evidence")).toBeTruthy();
    expect(screen.getAllByText("Synthetic disease + Related disease").length).toBeGreaterThan(0);
    expect(screen.getByText("2 diseases")).toBeTruthy();
    expect(screen.getByText("Synthdrug 5 mg")).toBeTruthy();
  });

  it("switches views, lists reference knowledge and the diseases that did not qualify", async () => {
    render(<App />);
    await openPatient();
    const graph = () => within(screen.getByRole("img", { name: "graph" }));
    expect(graph().getByRole("button", { name: "Interactdrug" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Recorded concepts" }));
    expect(graph().getByRole("button", { name: "Interactdrug" })).toBeTruthy();     // the same recorded nodes
    expect(screen.getByText("Exploratory disease (999)")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Not qualified \(1\)/ }));
    expect(screen.getByText("Unsupported disease")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Patient map" }));
    expect(screen.getByText("Derived statements without full support")).toBeTruthy();
    expect(graph().getByRole("button", { name: "Synthetic disease" })).toBeTruthy();
    expect(graph().getByRole("button", { name: "Related disease" })).toBeTruthy();
  });

  it("shows a member's relationships to concepts recorded outside the motif, never as nodes", async () => {
    render(<App />);
    await openPatient();
    const graph = () => within(screen.getByRole("img", { name: "graph" }));
    expect(graph().queryByRole("button", { name: "Other episode disease" })).toBeNull();
    fireEvent.click(graph().getByRole("button", { name: "Synthdrug" }));
    expect(screen.getByText(/Related concepts recorded outside this motif/)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "open its motif" })).toHaveLength(1);
  });

  it("opens a patient on the original record, before any motif, and links its diagnoses to the motif", async () => {
    serve(true, filesWithRecord);
    render(<App />);
    await openPatient();
    expect(screen.getByText("Original record · before any motif")).toBeTruthy();
    expect(screen.queryByRole("img", { name: "graph" })).toBeNull();
    expect(screen.getByText("Related disease")).toBeTruthy();                      // a recorded diagnosis, as stated
    expect(screen.getByText("Unsupported disease")).toBeTruthy();
    expect(screen.getAllByText("isolated").length).toBeGreaterThan(0);              // what the pipeline made of it
    expect(screen.getByText("5 mg, 10 mg · PO")).toBeTruthy();                      // grouped medication events
    expect(screen.getByText(/recorded range 150–400 K\/uL/)).toBeTruthy();
    expect(screen.getByText(/4 readings HDS added/)).toBeTruthy();                  // counted, not mixed into the record
    fireEvent.change(screen.getByLabelText("find in record"), { target: { value: "platelet" } });
    expect(screen.queryByText("Related disease")).toBeNull();
    fireEvent.change(screen.getByLabelText("find in record"), { target: { value: "" } });
    fireEvent.click(screen.getAllByRole("button", { name: "in motif →" })[0]);
    expect(screen.getByRole("img", { name: "graph" })).toBeTruthy();                // the motif the diagnosis belongs to
    fireEvent.click(screen.getByRole("button", { name: "Original record" }));
    expect(screen.getByText("Original record · before any motif")).toBeTruthy();
  });

  it("shows the recorded context of the diagnoses' encounters apart from the supported core", async () => {
    serve(true, filesWithContext);
    render(<App />);
    await openPatient();
    fireEvent.click(screen.getByRole("button", { name: "Recorded context" }));
    expect(screen.queryByRole("img", { name: "graph" })).toBeNull();
    expect(screen.getByText("Drainage of cavity")).toBeTruthy();                   // a child encounter of the diagnosis encounter
    const table = () => within(screen.getByRole("table"));
    expect(table().getByText("recorded in encounter")).toBeTruthy();               // membership, never a relationship
    expect(screen.queryByText("Other stay procedure")).toBeNull();                 // another stay is not in the scope
    fireEvent.click(screen.getByRole("button", { name: /^Medications/ }));
    expect(table().getByText("supported")).toBeTruthy();                           // the supported member, marked as such
    fireEvent.click(screen.getByRole("button", { name: /Context only \(1\)/ }));
    fireEvent.click(screen.getByRole("button", { name: /Unsupported disease/ }));
    expect(screen.getByText("Context-only disease pattern · not a motif")).toBeTruthy();
    expect(screen.getAllByText(/no accepted knowledge-graph identity/).length).toBeGreaterThan(0);
  });

  it("asks for a run when none is bundled", async () => {
    serve(false);
    render(<App />);
    expect(await screen.findByText("Open a run")).toBeTruthy();
  });
});
