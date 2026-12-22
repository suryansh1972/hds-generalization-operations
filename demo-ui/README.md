# Semgen motif explorer

A local browser app to explore the disease-centred motifs that one `semgen construct` run produced. It shows what the pipeline
wrote and adds nothing to it: no node, no link, no ranking. React 18 + Vite + TypeScript, no other dependencies.

## Run it

```bash
cd demo-ui
npm install
mkdir -p public/run && cp OUT/*.jsonl OUT/*.json public/run/
npm run dev          # http://127.0.0.1:5173
```

`OUT` is the folder `semgen construct --out OUT ...` wrote (for example `runs/clinical_edges_2026-12-21`). A run in `public/run/`
opens on start (it is git-ignored: patient data is never committed). Without one the app asks for files, or runs the pipeline
through `semgen serve` (`POST /v1/construct`, loopback only). `npm test` runs the tests, `npm run build` type-checks and builds.

## A five-minute demo

The bundled run is `runs/clinical_edges_2026-12-21` (copy its files into `public/run/` as above). Paste these addresses after
`http://127.0.0.1:5173/`:

| Example | Address | What it shows |
|---|---|---|
| **Elevated white blood cell count** (MIMIC-00023), the walkthrough | `#MIMIC-00023/10c571b3c6b19a823b7b/motif` | small and complete: one drug, one lab finding, one member link |
| **Schizophrenia** (MIMIC-00064) | `#MIMIC-00064/ba72291b7f24fcdde2bf/motif` | four antipsychotics by `indication`, hallucinations by `phenotype present`, six drug–drug interactions between members, a reference to psychosis |
| **Iron deficiency anemia** (MIMIC-00007) | `#MIMIC-00007/ccbcf893d3d63be039ae/motif` | inferred statements on member–disease edges: pink dashed beside the blue line, `+ is a` (SNOMED CT), not membership |
| **Asthma** (MIMIC-00055) | `#MIMIC-00055/fba491a9b8bb9822e1f3/motif` | several sources stating one relationship, 14 member links |

Walkthrough on the first example:

1. **Banner** (above the graph). The anchor, *Elevated white blood cell count, unspecified*, recorded once (ICD-10-CM D72.829,
   SNOMED CT 111583006), and what the motif holds: 1 medication, 1 measurement finding, 1 link between members.
2. **Graph**, left to right: patient → diagnosis record → disease (red) → *Hydroxycarbamide* (blue) and *Leukocytosis* (green)
   → the 29 white-blood-cell results. Blue arrows tie a member to the disease; the pink dashed arc relates two members.
3. **How this motif was built** (right), read top to bottom:
   1. *The recorded diagnosis* and the concept it resolves to (here the record code's own concept: no KG node is an identity).
   2. *Why these are in the motif*: hydroxycarbamide (recorded 39×) `may treat` the disease (UMLS MED-RT, stated in both
      directions, folded to one fact); leukocytosis (29×) `interprets` it (SNOMED CT: the disease interprets the white blood
      cell count as above the reference range, and the lab's own interpretation agrees). Click a line to select the node.
   3. *How the members relate to each other*: hydroxycarbamide `may treat` leukocytosis (MED-RT): a connection, not a member.
   4. *What this motif does not claim*: the statements are knowledge about the concepts, not why the drug was given; plus the
      statements that were checked and did not support a match.
4. **Click the pink arc.** The kicker reads *relationship between two members · a connection, not membership*; below are the
   statement as a sentence, the source's own row ids and the occurrences it rests on. Untick **inferred links** to hide arcs and the pink lines beside anchor edges.
5. **Click Leukocytosis.** Its codes, the 29 values against the laboratory's range, why it is in the motif and, under *Related
   to other members*, the arc's statement.
6. Open **Schizophrenia**: the six arcs between antipsychotics are DrugBank interactions (OptimusKG calls them
   `SYNERGISTIC_INTERACTION`; DrugBank's own sentence says what the interaction is). The orange dashed box is psychosis, a
   referenced recorded disease, never merged.
7. **Without a motif** (second column): the patient's other diseases grouped by why no motif exists. **Patient map**: all
   motifs of a patient at once. **Original record**: the record before any motif.

The address bar holds `#patient/motif/mode`, so a view can be bookmarked or pasted.

## What you see

- **Graph encoding**: red square = anchor disease; grey diamond = its diagnosis records (a number = recorded several times);
  coloured circles = matched recorded attributes (blue medication, green measurement finding, purple symptom / finding, teal
  procedure); grey circles = observation results; solid blue arrow = knowledge relationship tying a member to the disease, named
  as the source names it; pink dashed arc = knowledge relationship between two members (connectivity, never membership);
  orange dashed arrow and box = reference to another recorded disease. Drag nodes, scroll to zoom, click a legend entry to hide
  a kind; *link names* labels every link, *record links* draws the patient's record edges.
- **Inspector** (right): for the motif, the numbered *How this motif was built* steps, mapping and concept, referenced diseases and the knowledge
  that did not support a match; for a node, its codes (record and HDS), derived statements, medication ingredients / products
  / events, measured values and its relations; for an arrow, each native relation record.
