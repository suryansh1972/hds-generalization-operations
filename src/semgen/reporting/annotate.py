"""Annotated export of a construct run: every motif item marked with its source (patient record, derived reading,
terminology identity), whether it is an addition to the patient record, the stage that added it, and why it is in the
motif (the matched knowledge relationships of its ``supporting``, with their native predicate and knowledge ids; never
an edge). Links are the motif's edges: recorded FHIR references (with their paths) and SemGen's structural links.

Reads only the run's files (`motifs.jsonl`, `relations.jsonl`); writes `motifs_annotated.jsonl`, `motif_items.tsv`,
`motif_links.tsv`, `summary.json` and `readable/<patient>.md`. Restricted data in, restricted data out.
"""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

FHIR = {"patient": "FHIR Patient", "diagnosis": "FHIR Condition", "observation": "FHIR Observation"}
ATTR_RESOURCE = {"medication": "FHIR MedicationRequest / MedicationAdministration / MedicationDispense",
                 "procedure": "FHIR Procedure", "condition_phenotype": "FHIR Condition (finding / symptom)"}


def origin(m):
    """(source, is_addition, addition_type, added_by_stage, source_detail)"""
    role, kind, key = m["role"], m["kind"], m["concept"] or ""
    if role in FHIR:
        return ("patient_record", False, "", "1 record", FHIR[role])
    if role == "attribute" and m["prov"] == "asserted":
        return ("patient_record", False, "", "1 record", ATTR_RESOURCE.get(kind, "FHIR " + kind))
    if role == "attribute":     # measurement_phenotype: the data provider's reading of an Observation
        return ("derived_from_patient_record", True, "derived_reading", "1-2 patient graph (HDS reading, bucket checked)",
                "the data provider's own reading of the patient's Observation, resolved to this HPO phenotype by "
                "terminology reconciliation; kept only while the Observation's bucket is outside the reference "
                "interval and does not contradict the reading (bucketing itself produces no phenotype)")
    if role == "bucket":
        return ("derived_from_patient_record", True, "derived_reading", "1 patient graph (bucketing)",
                "normative bucket: the patient's Observation value below, within or above its reference interval")
    if role == "disease_concept":
        dk = m["disease_key"] or ""
        if dk.startswith("KG:"):
            return ("optimuskg_identity", True, "terminology_identity", "2 concept resolution",
                    f"OptimusKG disease node {key} the recorded diagnosis resolves to "
                    f"(mapping: {m['mapping_status']})")
        if dk.startswith("UMLS:"):
            return ("umls_identity", True, "terminology_identity", "2 concept resolution",
                    f"UMLS concept {dk[5:]} of the recorded diagnosis code (no OptimusKG node accepted)")
        return ("patient_record", False, "", "1 record",
                f"the recorded diagnosis code itself ({dk}); no UMLS concept and no OptimusKG node")
    return (m["prov"], m["prov"] != "asserted", "other", "", "")


def edge_source(e, relations):
    if e["relation_ids"]:   # runs before patient-grounded edges: a knowledge edge
        rs = [relations[i] for i in e["relation_ids"] if i in relations]
        return (" + ".join(sorted({r["source"] for r in rs})) or "relation",
                "; ".join(f"{r['relation_type']} [{', '.join(r['source_ids'])}] {'matched' if r['matched'] else 'unmatched'}" for r in rs))
    if e["prov"] == "asserted":
        paths = sorted({r["path"] for r in e.get("records") or () if r.get("path")})
        return ("patient_record", "FHIR reference: " + ", ".join(paths) if paths else "FHIR reference between the resources")
    if e["prov"] == "derived":
        return ("derived_from_patient_record", "bucketing / interpretation of the patient's values")
    if e["rel"] == "resolves_to":
        return ("terminology", "the recorded diagnosis code resolves to this concept")
    return (e["prov"], "")


ITEM_COLS = ["patient_id", "motif_id", "motif_title", "member_id", "role", "kind", "label", "concept", "source",
             "is_addition", "addition_type", "added_by_stage", "source_detail", "why_in_motif", "source_fact_ids",
             "source_stay_ids", "codings"]
LINK_COLS = ["patient_id", "motif_id", "from_member", "from_label", "to_member", "to_label", "relation", "prov",
             "source", "source_detail"]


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

    stats: Counter[str] = Counter()
    by_patient = defaultdict(list)
    for line in open(run / "motifs.jsonl"):
        m = json.loads(line)
        title = m["disease_label"]
        labels = {x["member_id"]: x["label"] for x in m["members"]}
        why = defaultdict(list)
        links = []
        for x in m["members"]:   # why a member is in the motif: the knowledge that matched it (never an edge)
            for i in x.get("supporting") or ():
                if (r := relations.get(i)) is not None:
                    why[x["member_id"]].append(f"{r['relation_type']} ({r['direction']}) with {title} [{r['source']}]")
        for e in m["edges"]:
            src, detail = edge_source(e, relations)
            for end, other in (("target", "source"), ("source", "target")):
                if e["prov"] != "asserted":
                    why[e[end]].append(f"{e['rel']} with {labels.get(e[other], e[other])} [{src}]")
            link = {"from_member": e["source"], "from_label": labels.get(e["source"], ""), "to_member": e["target"],
                    "to_label": labels.get(e["target"], ""), "relation": e["rel"], "prov": e["prov"], "source": src,
                    "source_detail": detail}
            links.append(link)
            links_w.writerow({"patient_id": m["patient_id"], "motif_id": m["motif_id"], **link})
        items = []
        for x in m["members"]:
            src, add, atype, stage, detail = origin(x)
            codings = [{"system": c.get("system"), "code": c.get("code"), "display": c.get("display"),
                        "code_source": "patient_record" if c.get("source") == "record" else c.get("source"),
                        "relation": c.get("relation"), "eligibility": c.get("eligibility")} for c in x["codings"]]
            item = {"member_id": x["member_id"], "role": x["role"], "kind": x["kind"], "label": x["label"],
                    "concept": x["concept"], "source": src, "is_addition": add,
                    "addition_type": atype, "added_by_stage": stage, "source_detail": detail,
                    "why_in_motif": sorted(set(why.get(x["member_id"], []))), "relation_types": x["relation_types"],
                    "source_fact_ids": x["source_fact_ids"], "source_stay_ids": x["source_stay_ids"],
                    "codings": codings}
            items.append(item)
            stats[src] += 1
            items_w.writerow({"patient_id": m["patient_id"], "motif_id": m["motif_id"], "motif_title": title,
                              **{k: item[k] for k in ITEM_COLS if k in item and k not in ("why_in_motif", "codings",
                                                                                          "source_fact_ids", "source_stay_ids")},
                              "why_in_motif": " | ".join(item["why_in_motif"]),
                              "source_fact_ids": " ".join(s or "" for s in x["source_fact_ids"]),
                              "source_stay_ids": " ".join(s or "no_stay" for s in x["source_stay_ids"]),
                              "codings": " | ".join(f"{c['system']}|{c['code']} ({c['code_source']})" for c in codings)})
        record = {"patient_id": m["patient_id"], "motif_id": m["motif_id"], "title": title,
                  "anchor": {"key": m["disease_key"], "label": m["disease_label"], "kg_id": m["disease_kg_id"],
                             "mapping": m["disease_mapping"]},
                  "disease_links": m["disease_links"], "claim": m["claim"], "scope": m["motif_scope"],
                  "counts": dict(Counter(i["source"] for i in items)), "items": items, "links": links,
                  "versions": {"motif_definition": m["motif_definition_version"],
                               "identification_policy": m["identification_policy_version"],
                               "knowledge_graph": m["knowledge_graph_version"]}}
        ann_f.write(json.dumps(record, ensure_ascii=False) + "\n")
        by_patient[m["patient_id"]].append(record)

    TAG = {"patient_record": "RECORD", "derived_from_patient_record": "DERIVED", "optimuskg_identity": "OPTIMUSKG-ID",
           "umls_identity": "UMLS-ID"}
    for pid, recs in sorted(by_patient.items()):
        lines = [f"# {pid}: {len(recs)} motifs", ""]
        for r in recs:
            lines += [f"## {r['title']}", f"motif `{r['motif_id']}` · anchor `{r['anchor']['key']}` "
                      f"({r['anchor']['mapping']})", ""]
            for g in r["disease_links"]:
                lines.append(f"- disease link: {g.get('relation_type')} {g.get('direction')} {g.get('other_label')}")
            lines += ["", "| tag | addition | role | item | why in motif |", "|---|---|---|---|---|"]
            order = ["patient_record", "derived_from_patient_record", "optimuskg_identity", "umls_identity"]
            rows: Counter[tuple[str, ...]] = Counter()
            for i in sorted(r["items"], key=lambda i: (order.index(i["source"]) if i["source"] in order else 9, i["role"],
                                                       i["label"] or "")):
                w = "; ".join(i["why_in_motif"][:4]).replace("|", "/")
                rows[(TAG.get(i['source'], i['source']), 'ADDED' if i['is_addition'] else 'original', i['role'],
                      (i['label'] or '').replace('|', '/'), w)] += 1
            for (tag, add, role, label, w), n in rows.items():
                lines.append(f"| {tag} | {add} | {role} | {label}{f' (×{n})' if n > 1 else ''} | {w} |")
            lines.append("")
        (out / "readable" / f"{pid}.md").write_text("\n".join(lines))

    for f in (items_f, links_f, ann_f):
        f.close()
    summary = dict(sorted(stats.items()))
    (out / "summary.json").write_text(json.dumps({"motifs": sum(len(v) for v in by_patient.values()),
                                                  "patients": len(by_patient), "items_by_source": summary}, indent=1))
    return {"motifs": sum(len(v) for v in by_patient.values()), "patients": len(by_patient),
            "items_by_source": summary}
