"""Annotated export of a construct run: every motif item marked with its source (patient record, derived reading,
terminology identity, OptimusKG enrichment), whether it is an addition to the patient record, the stage that added it,
why it is in the motif, and its retain flag as decided on the full motif before attribute removal.

Reads only the run's files (`motifs.jsonl`, `reduced_motifs.jsonl`, `relations.jsonl`); writes `motifs_annotated.jsonl`,
`motif_items.tsv`, `motif_links.tsv`, `summary.json` and `readable/<patient>.md`. Restricted data in, restricted data out.
"""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

FHIR = {"patient": "FHIR Patient", "diagnosis": "FHIR Condition", "observation": "FHIR Observation",
        "context_measurement": "FHIR Observation"}
ATTR_RESOURCE = {"medication": "FHIR MedicationRequest / MedicationAdministration / MedicationDispense",
                 "procedure": "FHIR Procedure", "condition_phenotype": "FHIR Condition (finding / symptom)"}


def origin(m):
    """(source, is_addition, addition_type, added_by_stage, source_detail)"""
    role, kind, key = m["role"], m["kind"], m["concept"] or ""
    if role in FHIR:
        return ("patient_record", False, "", "1 record", FHIR[role])
    if role == "attribute" and m["prov"] == "asserted":
        return ("patient_record", False, "", "1 record", ATTR_RESOURCE.get(kind, "FHIR " + kind))
    if role == "attribute":     # measurement_phenotype: an Observation reading interpreted as a phenotype
        return ("derived_from_patient_record", True, "derived_reading", "2 bucketing + 3 terminology",
                "the patient's Observation values outside the reference interval, read as this HPO phenotype")
    if role == "bucket":
        return ("derived_from_patient_record", True, "derived_reading", "2 bucketing",
                "normative bucket of the patient's Observation against its reference range")
    if role == "disease_concept":
        dk = m["disease_key"] or ""
        if dk.startswith("KG:"):
            return ("optimuskg_identity", True, "terminology_identity", "3 terminology",
                    f"OptimusKG disease node {key} the recorded diagnosis resolves to "
                    f"(mapping: {m['mapping_status']})")
        if dk.startswith("UMLS:"):
            return ("umls_identity", True, "terminology_identity", "3 terminology",
                    f"UMLS concept {dk[5:]} of the recorded diagnosis code (no OptimusKG node accepted)")
        return ("patient_record", False, "", "1 record",
                f"the recorded diagnosis code itself ({dk}); no UMLS concept and no OptimusKG node")
    if role == "kg_phenotype":
        return ("optimuskg_identity", True, "terminology_identity", "3 terminology",
                f"OptimusKG / HPO phenotype node {key} a recorded finding reads as")
    if role == "context_concept":
        c = m["context"] or {}
        srcs = sorted({s for e in c.get("kg_edges", []) for s in e.get("sources", [])})
        return ("optimuskg_enrichment", True, "knowledge_enrichment", "5 construction (enrichment)",
                f"OptimusKG {c.get('entity_type', kind)} {c.get('kg_id', key)}; rows: "
                + ", ".join(f"{e.get('label', '')}#{e.get('row', '')}" for e in c.get("kg_edges", [])[:20])
                + (f"; original sources: {', '.join(srcs)}" if srcs else ""))
    return (m["prov"], m["prov"] != "asserted", "other", "", "")


def edge_source(e, relations):
    if e["relation_ids"]:
        rs = [relations[i] for i in e["relation_ids"] if i in relations]
        return (" + ".join(sorted({r["source"] for r in rs})) or "relation",
                "; ".join(f"{r['relation_type']} [{', '.join(r['source_ids'])}] {r['status']}" for r in rs))
    if e["kg_edges"]:
        return ("OptimusKG", "; ".join(f"{k.get('label', '')} row {k.get('row', '')} "
                                      f"({', '.join(k.get('sources', []))})" for k in e["kg_edges"]))
    if e["prov"] == "asserted":
        return ("patient_record", "FHIR reference between the resources")
    if e["prov"] == "derived":
        return ("derived_from_patient_record", "bucketing / interpretation of the patient's values")
    if e["rel"] == "resolves_to":
        return ("terminology", "the recorded diagnosis code resolves to this concept")
    return (e["prov"], "")


RETAIN = {True: "RETAIN", False: "REMOVE", None: "UNDECIDED"}


def retain(m, reduced):
    if m["retention_reason"] == "not_an_attribute":
        flag = "NOT_SUBJECT_TO_REMOVAL"
    else:
        flag = RETAIN[m["attribute_retained"]]
    return {"retain_flag": flag, "attribute_retained": m["attribute_retained"], "retention_kind": m["retention_kind"],
            "retention_reason": m["retention_reason"], "retention_evidence": m["retention_evidence"],
            "merged_into": m["merged_into"], "kept_in_reduced_motif": m["member_id"] in reduced}


ITEM_COLS = ["patient_id", "motif_id", "motif_title", "member_id", "role", "kind", "label", "concept", "source",
             "is_addition", "addition_type", "added_by_stage", "source_detail", "why_in_motif", "source_fact_ids",
             "source_stay_ids", "codings", "retain_flag", "retention_kind", "retention_reason", "merged_into",
             "kept_in_reduced_motif"]
LINK_COLS = ["patient_id", "motif_id", "from_member", "from_label", "to_member", "to_label", "relation", "prov",
             "source", "source_detail", "in_reduced_motif"]


def annotate_run(run: Path, out: Path) -> dict:
    """Write the annotated export of the run directory `run` into `out` and return the summary."""
    run, out = Path(run), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "readable").mkdir(exist_ok=True)

    relations = {}
    for line in open(run / "relations.jsonl"):
        r = json.loads(line)
        relations[r["relation_id"]] = r

    items_f = open(out / "motif_items.tsv", "w", newline="")
    links_f = open(out / "motif_links.tsv", "w", newline="")
    items_w = csv.DictWriter(items_f, ITEM_COLS, delimiter="\t")
    links_w = csv.DictWriter(links_f, LINK_COLS, delimiter="\t")
    items_w.writeheader()
    links_w.writeheader()
    ann_f = open(out / "motifs_annotated.jsonl", "w")

    reduced_edges = {}
    for line in open(run / "reduced_motifs.jsonl"):
        r = json.loads(line)
        reduced_edges[r.get("motif_id")] = {(e["source"], e["target"], e["rel"]) for e in r["edges"]}

    stats: Counter[tuple[str, str]] = Counter()
    by_patient = defaultdict(list)
    for line in open(run / "motifs.jsonl"):
        m = json.loads(line)
        reduced = set(m["reduced_member_ids"])
        related = [d["label"] for d in m["diseases"] if d["role"] == "related"]
        title = m["disease_label"] + (" + " + ", ".join(related) if related else "")
        labels = {x["member_id"]: x["label"] for x in m["members"]}
        why = defaultdict(list)
        links = []
        red = reduced_edges.get(m["motif_id"], set())
        for e in m["edges"]:
            src, detail = edge_source(e, relations)
            for end, other in (("target", "source"), ("source", "target")):
                if e["prov"] != "asserted" or e["relation_ids"]:
                    why[e[end]].append(f"{e['rel']} with {labels.get(e[other], e[other])} [{src}]")
            link = {"from_member": e["source"], "from_label": labels.get(e["source"], ""), "to_member": e["target"],
                    "to_label": labels.get(e["target"], ""), "relation": e["rel"], "prov": e["prov"], "source": src,
                    "source_detail": detail,
                    "in_reduced_motif": any((a, b, e["rel"]) in red for a in (e["source"],) for b in (e["target"],))
                    or (e["source"] in reduced and e["target"] in reduced)}
            links.append(link)
            links_w.writerow({"patient_id": m["patient_id"], "motif_id": m["motif_id"], **link})
        items = []
        for x in m["members"]:
            src, add, atype, stage, detail = origin(x)
            codings = [{"system": c.get("system"), "code": c.get("code"), "display": c.get("display"),
                        "code_source": "patient_record" if c.get("source") == "record" else c.get("source"),
                        "relation": c.get("relation"), "eligibility": c.get("eligibility")} for c in x["codings"]]
            item = {"member_id": x["member_id"], "role": x["role"], "kind": x["kind"], "label": x["label"],
                    "concept": x["concept"], "disease_role": x["disease_role"], "source": src, "is_addition": add,
                    "addition_type": atype, "added_by_stage": stage, "source_detail": detail,
                    "why_in_motif": sorted(set(why.get(x["member_id"], []))), "relation_types": x["relation_types"],
                    "source_fact_ids": x["source_fact_ids"], "source_stay_ids": x["source_stay_ids"],
                    "codings": codings, **retain(x, reduced)}
            items.append(item)
            stats[(src, item["retain_flag"])] += 1
            items_w.writerow({"patient_id": m["patient_id"], "motif_id": m["motif_id"], "motif_title": title,
                              **{k: item[k] for k in ITEM_COLS if k in item and k not in ("why_in_motif", "codings",
                                                                                          "source_fact_ids", "source_stay_ids")},
                              "why_in_motif": " | ".join(item["why_in_motif"]),
                              "source_fact_ids": " ".join(s or "" for s in x["source_fact_ids"]),
                              "source_stay_ids": " ".join(s or "no_stay" for s in x["source_stay_ids"]),
                              "codings": " | ".join(f"{c['system']}|{c['code']} ({c['code_source']})" for c in codings)})
        rc = m.get("recorded_context") or {}
        record = {"patient_id": m["patient_id"], "motif_id": m["motif_id"], "title": title,
                  "anchor": {"key": m["disease_key"], "label": m["disease_label"], "kg_id": m["disease_kg_id"],
                             "mapping": m["disease_mapping"]},
                  "diseases": m["diseases"], "grouping_links": m["dependencies"], "possible_links": m["possible_links"],
                  "claim": m["claim"], "scope": m["motif_scope"], "reduced_motif_qualifies": m["reduced_qualifies"],
                  "counts": dict(Counter(i["source"] for i in items)),
                  "items": items, "links": links,
                  "recorded_context": {"source": "patient_record (encounter membership, not a clinical relationship)",
                                       "is_addition": False, **rc},
                  "versions": {"motif_definition": m["motif_definition_version"],
                               "identification_policy": m["identification_policy_version"],
                               "knowledge_graph": m["knowledge_graph_version"]}}
        ann_f.write(json.dumps(record, ensure_ascii=False) + "\n")
        by_patient[m["patient_id"]].append(record)

    TAG = {"patient_record": "RECORD", "derived_from_patient_record": "DERIVED", "optimuskg_identity": "OPTIMUSKG-ID",
           "umls_identity": "UMLS-ID", "optimuskg_enrichment": "OPTIMUSKG-ENRICH"}
    for pid, recs in sorted(by_patient.items()):
        lines = [f"# {pid}: {len(recs)} motifs", ""]
        for r in recs:
            lines += [f"## {r['title']}", f"motif `{r['motif_id']}` · anchor `{r['anchor']['key']}` "
                      f"({r['anchor']['mapping']}) · reduced motif qualifies: {r['reduced_motif_qualifies']}", ""]
            for g in r["grouping_links"]:
                lines.append(f"- grouping link: {g.get('dependent')} → {g.get('cause')} ({g.get('relation_type')})")
            lines += ["", "| tag | addition | role | item | retain flag (before removal) | reason | kept in reduced | why in motif |",
                      "|---|---|---|---|---|---|---|---|"]
            order = ["patient_record", "derived_from_patient_record", "optimuskg_identity", "umls_identity",
                     "optimuskg_enrichment"]
            rows: Counter[tuple[str, ...]] = Counter()
            for i in sorted(r["items"], key=lambda i: (order.index(i["source"]) if i["source"] in order else 9, i["role"],
                                                       i["label"] or "")):
                w = "; ".join(i["why_in_motif"][:4]).replace("|", "/")
                rows[(TAG.get(i['source'], i['source']), 'ADDED' if i['is_addition'] else 'original', i['role'],
                      (i['label'] or '').replace('|', '/'), i['retain_flag'], i['retention_reason'],
                      str(i['kept_in_reduced_motif']), w)] += 1
            for (tag, add, role, label, flag, reason, kept, w), n in rows.items():
                lines.append(f"| {tag} | {add} | {role} | {label}{f' (×{n})' if n > 1 else ''} | {flag} | {reason} | "
                             f"{kept} | {w} |")
            rc = r["recorded_context"]
            lines += ["", f"Recorded context (patient record, encounter membership): "
                          f"{json.dumps(rc.get('events_by_attribution', {}))}", ""]
        (out / "readable" / f"{pid}.md").write_text("\n".join(lines))

    for f in (items_f, links_f, ann_f):
        f.close()
    summary = {f"{s} / {f}": n for (s, f), n in sorted(stats.items())}
    (out / "summary.json").write_text(json.dumps({"motifs": sum(len(v) for v in by_patient.values()),
                                                  "patients": len(by_patient), "items_by_source_and_retain_flag": summary},
                                                 indent=1))
    return {"motifs": sum(len(v) for v in by_patient.values()), "patients": len(by_patient),
            "items_by_source_and_retain_flag": summary}
