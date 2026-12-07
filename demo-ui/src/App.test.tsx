// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { files } from "./test/fixture";

const serve = (present: boolean) => vi.stubGlobal("fetch", async (url: string) => {
  const file = present ? files.find((f) => url === `/run/${f.name}`) : undefined;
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
    expect(screen.getByText("Other episode disease")).toBeTruthy();               // the possible link, not merged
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
    expect(graph().getByRole("button", { name: "GENE1" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Clinical core" }));
    expect(graph().queryByRole("button", { name: "GENE1" })).toBeNull();
    expect(screen.getByText("GENE9")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Not qualified \(1\)/ }));
    expect(screen.getByText("Unsupported disease")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Patient map" }));
    expect(screen.getByText("Derived statements without full support")).toBeTruthy();
    expect(graph().getByRole("button", { name: "Synthetic disease" })).toBeTruthy();
    expect(graph().getByRole("button", { name: "Related disease" })).toBeTruthy();
  });

  it("shows why an external concept is in the motif and where else the patient has it", async () => {
    render(<App />);
    await openPatient();
    fireEvent.click(screen.getByRole("button", { name: "Interactdrug" }));
    expect(screen.getByText(/recorded interaction/)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "open motif" })).toHaveLength(1);       // the other motif, not this one
  });

  it("asks for a run when none is bundled", async () => {
    serve(false);
    render(<App />);
    expect(await screen.findByText("Open a run")).toBeTruthy();
  });
});
