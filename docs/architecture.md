# Architecture

One production path, `semgen.pipeline.run_construct`, called by the CLI, the library and `POST /v1/construct`.

```mermaid
flowchart LR
    A[HDS coded FHIR build] --> B[1 patient graph preparation<br/>ingestion · bucketing]
    B --> C[2 concept resolution<br/>terminology]
    C --> D[3 motif identification<br/>identification: anchors · relation records]
    K[(OptimusKG · MED-RT · SNOMED CT)] --> D
    D --> E[4 motif construction<br/>construction]
    E --> F[reporting: run files, report]
```

| Package | Responsibility | Depends on |
|---|---|---|
| `ingestion` | coded build, longitudinal `Record`, derived statements | `model` |
| `bucketing` | normative bucketing (numerical abstraction only) | `model` |
| `terminology` | code → concept → node, independent verification, finding check | `ingestion`, `bucketing` |
| `knowledge` | read-only OptimusKG access | `settings` |
| `identification` | anchors, eligible-relationship matching, motif id | `terminology`, `knowledge` |
| `construction` | one motif per matched anchor; provenance | `identification` |
| `reporting` | report, deterministic export, annotate, trace | all above |
| `pipeline`, `motifs`, `cli`, `api` | the one pipeline, library facade, command line, HTTP | all above |

Invariants: patient data stays local; no unrecorded concept is a node; knowledge never changes what the record says;
every relation record keeps its native predicate, direction, source and ids; unsupported matches keep a reason.
