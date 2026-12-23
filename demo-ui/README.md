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

`OUT` is the folder `semgen construct --out OUT ...` wrote (for example `runs/fhir_edges_2026-12-22`). A run in `public/run/`
opens on start (it is git-ignored: patient data is never committed). Without one the app asks for files, or runs the pipeline
through `semgen serve` (`POST /v1/construct`, loopback only). `npm test` runs the tests, `npm run build` type-checks and builds.

## A five-minute demo

The bundled run is `runs/fhir_edges_2026-12-22` (copy its files into `public/run/` as above). Paste these addresses after
`http://127.0.0.1:5173/`:

| Example | Address | What it shows |
|---|---|---|
| **Supraventricular tachycardia** (MIMIC-00002), the walkthrough | `#MIMIC-00002/c1d7ed6372be9dfba46e/motif` | three amiodarone products by MED-RT `may treat`; two recorded links between them (an administration and a dispense of amiodarone refer to orders recorded as amiodarone hydrochloride and as amiodarone + glucose) |
| **Atrial fibrillation** (MIMIC-00042) | `#MIMIC-00042/10382441f13b69671055/motif` | six members, three recorded order links |
| **Asthma** (MIMIC-00055) | `#MIMIC-00055/fba491a9b8bb9822e1f3/motif` | six members, two recorded links |
| **Schizophrenia** (MIMIC-00064) | `#MIMIC-00064/ba72291b7f24fcdde2bf/motif` | five members by `indication` / `phenotype present` and no recorded link between them: linked only through the patient |

Walkthrough on the first example:

1. **Banner** (above the graph). The anchor, *Supraventricular tachycardia*, recorded once (ICD-10-CM I47.1), and what the
   motif holds: 3 medications, 2 recorded links between members.
2. **Graph**: every line is a reference the patient's FHIR record states. Grey lines: each record refers to the patient
   (`Condition.subject`, `MedicationAdministration.subject`, ...). Pink lines: one record refers to another
   (`MedicationAdministration.request`, `MedicationDispense.authorizingPrescription`). Dotted lines are SemGen's own links
   (diagnosis → its concept, value → bucket → finding), not recorded relationships. There is no line between the disease and
   a drug: MIMIC records no reason for a medication.
3. **How this motif was built** (right), read top to bottom:
   1. *The recorded diagnosis* and the concept it resolves to.
   2. *Why these are in the motif*: each amiodarone product `may treat` the disease (UMLS MED-RT): general knowledge, the
      reason it is a member, explained here and never drawn.
   3. *What the patient's record links*: the two pink references, with their FHIR paths and how many records state them.
   4. *What this motif does not claim*, and the statements that were checked and did not support a match.
4. **Click a pink line.** The kicker reads *Recorded FHIR reference between two members*; below, each path with the
   referring and referenced resources.
5. **Click Amiodarone + Glucose.** Under *Recorded links within this member*: its administrations refer to its own orders
   (provenance of the member, not a link to another one).
6. **Without a motif** (second column): the patient's other diseases grouped by why no motif exists. **Patient map**: all
   motifs of a patient at once (a dotted line marks that a record is in a disease's motif). **Original record**: the record
   before any motif.

The address bar holds `#patient/motif/mode`, so a view can be bookmarked or pasted.

## What you see

- **Graph encoding**: red square = anchor disease; grey diamond = its diagnosis records (a number = recorded several times);
  coloured circles = matched recorded attributes (blue medication, green measurement finding, purple symptom / finding, teal
  procedure); grey circles = observation results; grey line = a record's FHIR reference to the patient; solid pink line = a
  FHIR reference between two members' records, named by its path; dotted line = SemGen's structural link (concept, bucket,
  interpretation), not recorded; orange dashed arrow and box = reference to another recorded disease. Knowledge is never a
  line: why a record is a member is in the inspector. Drag nodes, scroll to zoom, click a legend entry to hide a kind; *link
  names* labels every link, *record links* draws the patient's record edges (on by default).
- **Inspector** (right): for the motif, the numbered *How this motif was built* steps, mapping and concept, referenced diseases and the knowledge
  that did not support a match; for a node, its codes (record and HDS), derived statements, medication ingredients / products
  / events, measured values, why it is in the motif (its matched knowledge) and its recorded links; for a line, each FHIR
  reference path with the referring and referenced resources.
