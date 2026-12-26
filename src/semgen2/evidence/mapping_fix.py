"""Corrected Stage 5, increment 2: only the mapping and clinical-role corrections the Stage 5 investigation demonstrated.

1. Cross-reference discovery that Stage 4.1 missed (only for KG node types the identity has no exact endpoint of;
   a further same-type node is listed for review, never applied, so no verified mapping becomes ambiguous): OptimusKG PHE nodes whose own ``UMLS:`` xref (or umls_cui) is the
   identity's CUI, and DIS/PHE nodes that cross-reference the identity's own SNOMED CT concept (``SCTID:`` /
   ``SNOMEDCT_US:`` xrefs, ``snomed_concept_ids``). Same CUI or same SNOMED concept = the existing exact-identity rule.
2. Verified one-step broader endpoints for condition identities with no exact endpoint: a direct SNOMED CT is-a parent
   (RF2 snapshot) or a direct UMLS PAR/CHD parent asserted by SNOMEDCT_US, ICD10CM or ICD9CM, whose concept has an exact
   OptimusKG node. Kept as ``broader`` (retrieval identity), never merged into the clinical identity.
3. Medication products without a validated ingredient route: the reason is recorded; HDS candidates are not accepted.
4. Evidence roles: history / status / external-cause classification codes (ICD-10-CM Chapter 21 Z codes and external
   causes V00-Y99; ICD-9-CM V and E supplementary classifications) are not current manifestations.

The Stage 4.1 dictionary and mapping artifacts are read, never rewritten; rows produced here are supplements with
their own ``mapping_source`` and evidence string.
"""
from __future__ import annotations

import json
from collections import defaultdict

import polars as pl

COND = ("disease_or_condition", "clinical_finding")
ICD10 = "http://hl7.org/fhir/sid/icd-10-cm"
ICD9 = "http://hl7.org/fhir/sid/icd-9-cm"
SCT = "http://snomed.info/sct"
KEY = ["resource_type", "clinical_role", "source_system", "source_code"]


def history_or_status(system: str | None, code: str | None) -> str | None:
    """Classification-structure rule (no disease-specific list). Returns the classification segment or None."""
    if not code or not system:
        return None
    c = code.upper()
    if system.endswith("icd-10-cm") or "icd10" in system.lower():
        if c.startswith("Z"):
            return "ICD-10-CM chapter 21 (Z00-Z99): factors influencing health status and contact with health services"
        if c[:1] in ("V", "W", "X", "Y"):
            return "ICD-10-CM chapter 20 (V00-Y99): external causes of morbidity"
    if system.endswith("icd-9-cm") or "icd9" in system.lower():
        if c.startswith("V"):
            return "ICD-9-CM V01-V91: supplementary classification of factors influencing health status"
        if c.startswith("E"):
            return "ICD-9-CM E000-E999: supplementary classification of external causes"
    return None


# Final correction: the chapter-level rule above treated every supplementary code as history. The clinical role is
# now read from the ICD tabular structure (chapter -> block -> 3-character category, as published in ICD-10-CM /
# ICD-9-CM and present in the UMLS index hier table); a block or category that groups more than one kind of meaning is
# left unresolved. Ranges are (first, last) 3-character categories, inclusive.
ROLE_ICD10_Z = [("Z00", "Z13", "administrative_or_workflow"), ("Z14", "Z19", "clinical_status_or_contextual_factor"),
                ("Z20", "Z22", "clinical_status_or_contextual_factor"), ("Z23", "Z23", "administrative_or_workflow"),
                ("Z28", "Z29", "administrative_or_workflow"), ("Z30", "Z39", "clinical_status_or_contextual_factor"),
                ("Z40", "Z53", "administrative_or_workflow"), ("Z55", "Z65", "clinical_status_or_contextual_factor"),
                ("Z66", "Z68", "clinical_status_or_contextual_factor"), ("Z69", "Z76", "administrative_or_workflow"),
                ("Z77", "Z79", "clinical_status_or_contextual_factor"), ("Z80", "Z84", "family_history"),
                ("Z85", "Z87", "historical_condition"), ("Z88", "Z91", "clinical_status_or_contextual_factor"),
                ("Z92", "Z92", "historical_condition"), ("Z93", "Z99", "clinical_status_or_contextual_factor")]
ROLE_ICD9_V = [("V01", "V09", "clinical_status_or_contextual_factor"), ("V10", "V15", "historical_condition"),
               ("V16", "V19", "family_history"), ("V20", "V29", "clinical_status_or_contextual_factor"),
               ("V40", "V49", "clinical_status_or_contextual_factor"), ("V50", "V59", None),       # procedures, aftercare AND long-term drug use: mixed
               ("V60", "V62", "clinical_status_or_contextual_factor"), ("V63", "V68", "administrative_or_workflow"),
               ("V69", "V69", "clinical_status_or_contextual_factor"), ("V70", "V82", "administrative_or_workflow"),
               ("V83", "V86", "clinical_status_or_contextual_factor"), ("V87", "V87", None), ("V88", "V91", "clinical_status_or_contextual_factor")]
ROLE_ICD9_V_CATEGORY = {"V58": None, "V87": None}   # categories that themselves mix encounter/aftercare, status and history: unresolved
SNOMED_CONTEXT = [("416471007", "family_history"), ("417662000", "historical_condition"), ("272379006", "external_cause")]
CURRENT_ROLES = ("current_condition", "clinical_finding")


def clinical_role(system: str | None, code: str | None, semantic_type: str | None, snomed_ancestors: set[str]) -> tuple[str, str]:
    """(role class, basis) for one recorded condition code. External causes and supplementary-classification codes are
    classified from the ICD tabular structure; SNOMED CT situation / event hierarchies (where the code's concept has a
    SNOMED CT equivalent) take precedence for other codes and must agree for supplementary codes."""
    sn = next((cls for top, cls in SNOMED_CONTEXT if top in snomed_ancestors), None)
    c = (code or "").upper()
    seg = history_or_status(system, code)
    if seg and "external causes" in seg:
        icd = ("external_cause", seg)
    elif seg:
        cat = c.split(".")[0][:3]
        table = ROLE_ICD10_Z if c.startswith("Z") else ROLE_ICD9_V
        cls = next((x for lo, hi, x in table if lo <= cat <= hi), None)
        if c.startswith("V") and cat in ROLE_ICD9_V_CATEGORY:
            cls = None
        icd = (cls or "unresolved_clinical_role", f"ICD category {cat} in {seg.split(':')[0]}" + ("" if cls else ": category groups several kinds of meaning"))
    else:
        icd = None
    if icd:
        if sn and icd[0] != "unresolved_clinical_role" and sn != icd[0]:
            return "unresolved_clinical_role", f"{icd[1]} disagrees with SNOMED CT hierarchy ({sn})"
        return icd
    if sn:
        return sn, "SNOMED CT situation/event hierarchy of the code's concept"
    if semantic_type == "disease_or_condition":
        return "current_condition", "Stage 4.1 semantic type disease_or_condition"
    if semantic_type == "clinical_finding":
        return "clinical_finding", "Stage 4.1 semantic type clinical_finding"
    return "unresolved_clinical_role", f"semantic type {semantic_type}"


def node_index(nodes_path) -> dict:
    """OptimusKG DIS/PHE nodes by CUI and by SNOMED concept, plus record identifiers (for HPO source applicability)."""
    n = pl.read_parquet(nodes_path, columns=["id", "label", "properties"]).filter(pl.col("label").is_in(["DIS", "PHE"]))
    by_cui, by_sct, label, name, records = defaultdict(set), defaultdict(set), {}, {}, {}
    for nid, lab, props in n.iter_rows():
        p = json.loads(props) if props else {}
        label[nid], name[nid] = lab, p.get("name")
        if p.get("umls_cui"):
            by_cui[p["umls_cui"]].add(nid)
        for s in p.get("snomed_concept_ids") or []:
            by_sct[str(s).split(".")[0]].add(nid)
        rec = set()
        for x in p.get("xrefs") or []:
            pre, _, val = x.partition(":")
            if pre == "UMLS":
                by_cui[val].add(nid)
            elif pre in ("SCTID", "SNOMEDCT_US", "SNOMEDCT"):
                by_sct[val.split(".")[0]].add(nid)
            elif pre in ("OMIM", "Orphanet", "ORPHA", "DECIPHER"):
                rec.add(f"{'ORPHA' if pre == 'Orphanet' else pre}:{val}")
        if nid.startswith("Orphanet_"):
            rec.add("ORPHA:" + nid.split("_", 1)[1])
        if nid.startswith("OMIM_"):
            rec.add("OMIM:" + nid.split("_", 1)[1])
        records[nid] = rec
    return {"by_cui": by_cui, "by_sct": by_sct, "label": label, "name": name, "records": records}


def umls_parents(rel_path, cuis: set[str], sabs: tuple[str, ...]) -> dict[str, set[tuple[str, str]]]:
    """Direct parents asserted in MRREL. In this index a hierarchical row reads (cui1=parent, CHD, cui2=child) and
    (cui1=child, PAR, cui2=parent) (checked: C0011860 T2D -CHD-> C0494290 E11.9)."""
    r = pl.scan_parquet(rel_path).filter(pl.col("rel").is_in(["PAR", "CHD"]) & pl.col("sab").is_in(list(sabs)) & (pl.col("suppress") == "N"))
    a = r.filter((pl.col("rel") == "PAR") & pl.col("cui1").is_in(list(cuis))).select(pl.col("cui1").alias("child"), pl.col("cui2").alias("parent"), "sab").collect()
    b = r.filter((pl.col("rel") == "CHD") & pl.col("cui2").is_in(list(cuis))).select(pl.col("cui2").alias("child"), pl.col("cui1").alias("parent"), "sab").collect()
    out = defaultdict(set)
    for c, p, s in pl.concat([a, b]).unique().iter_rows():
        if c != p:
            out[c].add((p, s))
    return out


def discover(dictionary: pl.DataFrame, okg_map: pl.DataFrame, res, nix: dict, rel_path, nchild: dict[str, int], cfg: dict) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Supplementary mapping rows (same columns as optimuskg_mappings) and a per-identity discovery report."""
    pol = cfg["mapping_corrections"]
    d = dictionary.filter((pl.col("resource_type") == "Condition") & pl.col("semantic_type").is_in(list(COND)))
    have_exact = {tuple(r[k] for k in KEY): set() for r in d.iter_rows(named=True)}
    for r in okg_map.filter((pl.col("mapping_relation") == "exact") & (pl.col("validation_status") == "validated")).iter_rows(named=True):
        k = tuple(r[x] for x in KEY)
        if k in have_exact:
            have_exact[k].add(r["okg_node_id"])
    sct_cui = {}
    for cui, codes in res.cui_snomed.items():
        for s in codes:
            sct_cui.setdefault(s, set()).add(cui)
    cuis = {c for c in d["umls_cui"].drop_nulls()}
    upar = umls_parents(rel_path, cuis, tuple(pol["broader_umls_sabs"]))
    rows, report = [], []

    def row(r, nid, rel, src, ev, hop):
        return {"domain": r["domain"], **{k: r[k] for k in KEY}, "source_label": r["source_label"], "canonical_ct_id": r["canonical_ct_id"],
                "okg_node_id": nid, "okg_namespace": nid.split("_")[0], "okg_node_type": nix["label"][nid], "okg_node_name": nix["name"][nid],
                "mapping_relation": rel, "validation_status": "validated", "mapping_source": src, "evidence": ev,
                "hds_candidate_agrees": None, "ambiguous": False, "mapping_version": "stage5-correction-2", "hierarchy_steps": hop}
    for r in d.iter_rows(named=True):
        k = tuple(r[x] for x in KEY)
        cui = r["umls_cui"]
        ht_bad = r["canonical_status"] == "unresolved_ht_uncorroborated"
        own_sct = set(res.cui_snomed.get(cui, [])) if cui else set()
        if r["source_system"] == SCT:
            own_sct.add(r["source_code"])
        rep = {**{x: r[x] for x in KEY}, "source_label": r["source_label"], "umls_cui": cui, "existing_exact_nodes": ";".join(sorted(have_exact[k])) or None,
               "new_exact_nodes": None, "new_exact_basis": None, "same_type_xref_not_applied": None, "broader_nodes": None, "broader_basis": None, "history_or_status": history_or_status(r["source_system"], r["source_code"]),
               "outcome": None}
        if ht_bad:
            rep["outcome"] = "skipped_ht_uncorroborated_identity"
            report.append(rep)
            continue
        new, basis, conflicts = {}, {}, []
        have_types = {nix["label"].get(n) for n in have_exact[k]}
        if cui and pol["phe_and_dis_umls_xref"]:
            for nid in sorted(nix["by_cui"].get(cui, set())):
                if nid not in have_exact[k]:
                    new[nid] = (f"OptimusKG {nix['label'][nid]} node cross-references the identity's CUI {cui}", "OptimusKG node UMLS xref (DIS or PHE)")
        if pol["snomed_xref"]:
            for s in sorted(own_sct):
                for nid in sorted(nix["by_sct"].get(s, set())):
                    if nid not in have_exact[k] and nid not in new:
                        new[nid] = (f"OptimusKG {nix['label'][nid]} node cross-references the identity's own SNOMED CT concept {s}", "OptimusKG node SNOMED CT xref")
        for nid in list(new):
            if nix["label"].get(nid) in have_types:      # fill only node types the identity lacks; never perturb a verified mapping
                conflicts.append(nid)
                del new[nid]
        for nid, (ev, src) in new.items():
            rows.append(row(r, nid, "exact", src, ev, 0))
            basis[nid] = src
        rep["same_type_xref_not_applied"] = ";".join(sorted(conflicts)) or None
        rep["new_exact_nodes"] = ";".join(sorted(new)) or None
        rep["new_exact_basis"] = ";".join(sorted(set(basis.values()))) or None
        if have_exact[k] or new:
            rep["outcome"] = "exact_existing" if not new else "exact_new"
            report.append(rep)
            continue
        # one-step broader endpoints
        br = {}
        if pol["broader_snomed_isa"]:
            for s in sorted(own_sct):
                for p in sorted(res.snomed_parents.get(s, [])):
                    tgt = set(nix["by_sct"].get(p, set()))
                    for pc in sct_cui.get(p, set()):
                        tgt |= nix["by_cui"].get(pc, set())
                    for nid in sorted(tgt):
                        br.setdefault(nid, f"SNOMED CT {s} is-a {p} ({res.snomed_fsn.get(p)}); node cross-references {p}")
        if cui:
            for pc, sab in sorted(upar.get(cui, set())):
                for nid in sorted(nix["by_cui"].get(pc, set())):
                    br.setdefault(nid, f"UMLS {sab} hierarchical parent: {cui} child of {pc}; node cross-references {pc}")
        for nid, ev in br.items():
            rows.append(row(r, nid, "broader", "one-step terminology parent (SNOMED CT is-a / UMLS PAR-CHD)", ev, 1))
        rep["broader_nodes"] = ";".join(sorted(br)) or None
        rep["broader_basis"] = " | ".join(sorted(set(br.values())))[:2000] or None
        rep["outcome"] = "broader_only" if br else "unresolved"
        report.append(rep)
    sup = pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame(schema={**{c: pl.Utf8 for c in okg_map.columns}, "hierarchy_steps": pl.Int64})
    if sup.height:
        sup = sup.with_columns(pl.col("okg_node_id").replace_strict(nchild, default=0).alias("okg_node_children"))
    return sup, pl.DataFrame(report, infer_schema_length=None)


def medication_gaps(dictionary: pl.DataFrame, okg_map: pl.DataFrame, res) -> pl.DataFrame:
    """Why each medication identity without a validated ingredient mapping stays unmapped (no HDS candidate accepted)."""
    med = dictionary.filter(pl.col("domain") == "medication")
    val = okg_map.filter(pl.col("validation_status") == "validated").select(KEY).unique().with_columns(pl.lit(True).alias("_v"))
    m = med.join(val, on=KEY, how="left").filter(pl.col("_v").is_null())
    out = []
    for r in m.iter_rows(named=True):
        ings = [x for x in (r["rxnorm_ingredients"] or "").split(";") if x]
        if not ings:
            why = "no RxNorm co-coding on the record (NDC/UNII product-ingredient tables are not in the local indexes)"
        else:
            cuis = [res.rx_cui.get(i) for i in ings]
            dbs = [d for c in cuis for d in res.drugbank_by_cui.get(c, [])]
            if not dbs:
                why = "RxNorm ingredient has no DrugBank atom in its UMLS concept: OptimusKG drug identity cannot be verified"
            elif not [n for d in dbs for n in res.okg_by_drugbank.get(d, [])]:
                why = "DrugBank identity of the ingredient is not an OptimusKG drug source id"
            else:
                why = "ingredient route exists but Stage 4.1 marked it ambiguous or partial"
        out.append({**{k: r[k] for k in KEY}, "source_label": r["source_label"], "patients": r["patients"], "rxnorm_ingredients": r["rxnorm_ingredients"],
                    "hds_candidates": r["hds_candidates"], "reason_unmapped": why, "hds_candidate_accepted": False})
    return pl.DataFrame(out, infer_schema_length=None)
