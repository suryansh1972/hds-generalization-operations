# Semgen motif explorer

A local browser app to explore the motifs one `semgen construct` run produced, as graphs. It shows what the pipeline
wrote and adds nothing to it: no node, no link, no ranking. React 18 + Vite + TypeScript, no other dependencies.

## Run it

```bash
cd demo-ui
npm install
mkdir -p public/run && cp OUT/{run_header.json,report.json,patients.jsonl,candidates.jsonl,motifs.jsonl,reduced_motifs.jsonl,relations.jsonl,derived_facts.jsonl,patient_records.jsonl,encounter_context.jsonl,context_patterns.jsonl} public/run/
npm run dev          # http://127.0.0.1:5173
```

`OUT` is the folder `semgen construct --out OUT ...` wrote. A run in `public/run/` opens on start (it is git-ignored:
patient data is never committed). Without one the app asks for files (select the run's `.jsonl` / `.json` files, at
least `motifs.jsonl`; or a single API result), or runs the pipeline through `semgen serve` (`POST /v1/construct`,
loopback only; the dev server proxies it). `npm test` runs the tests, `npm run build` type-checks and builds.

## What you see

- **Overview**: the run's counts, how motifs are supported (exact, parent-disease only, both), context by category,
  what attribute removal took out.
- **Patients** (left): with / without motifs, search; the count is motifs / recorded diseases.
- **Motifs** (second column): each qualified disease group (titled `anchor + related diseases`, with a "2 diseases" chip),
  labelled exact / exact + parent / parent only. **Not qualified**
  lists the recorded diseases that did not qualify, with every relation that was tried and why it fell short.
  **Context only** lists the context-only disease patterns (recorded diseases no supported motif holds: open one to see
  its encounter context and why qualification was unavailable) and, collapsed, the unresolved clinical records.
- **Original record** (centre, the first view of a patient when the run has `patient_records.jsonl`): what the coded build
  states about the patient before any motif: sex and birth date, the stays, every diagnosis and procedure with its codes,
  medications and measurements (all events of one item grouped: count, period, doses or value range, recorded reference
  range). A badge on each diagnosis says what the pipeline made of it (a link to its motif, contextual only, or isolated).
  Record layer only: HDS-added readings are counted, not listed.
- **Graph** (centre):
  - *Motif* draws one disease group: the patient, its diagnosis records, the anchor disease and any related disease
    (square nodes, an arrow from the dependent to its cause, e.g. anaemia → chronic kidney disease, "due to"), the
    patient attributes that support them (medications, measurement findings, procedures), their observations, and
    external context. An external concept the record also holds elsewhere is drawn with a dashed thick outline
    ("also recorded for this patient"); a link's knowledge rows (class, seed, sources) are in the inspector.
    *Supported core* hides all external knowledge; *External knowledge* shows it; *Reduced* shows what attribute removal
    keeps (edges of a removed member move to the member that stands for it). *Recorded context* (not a graph) lists what
    the encounters of the motif's diagnoses hold, by stay and by kind (diagnoses, procedures, medications, HDS findings,
    measurements), each with its attribution: supported (a knowledge-supported member), compatible (a contextual relation
    names it, not attributed), unresolved, or only recorded in the encounter (no relationship claimed). Supported
    attribute counts and recorded event counts are shown separately.
  - *Patient map* draws every disease group of the patient (anchor and related diseases, dependency arrows) with the
    attributes they share (a number on a node says how many).
  - Radial or layered layout; observations grouped or one by one; link names; record links; find in graph; click a
    legend entry to hide a kind. Drag nodes, scroll to zoom, double-click a disease on the map to open it.
  - Encoding: filled = recorded or derived for the patient; **hollow ring = external knowledge, never a patient
    finding**; red ring and strike-through = removed in the reduced view; dashed amber ring = pending review; solid
    blue link = qualifying support; dashed amber link = support through a parent disease; dotted = knowledge-graph row.
- **Inspector** (right): for a node, its source records, why it is in the motif (each relation with status, source and
  evidence), measured values over time against the laboratory range, medication ingredients / products / events,
  knowledge-graph rows with their sources, retention decision and what was taken over from removed members. For the
  motif: what was removed and why, reference knowledge that is not in the graph, evidence that did not qualify.

The address bar holds `#patient/motif/mode`, so a view can be bookmarked or shared.

`motif-viewer.html` (a single file, no build) is an older, simpler viewer of the same files.
