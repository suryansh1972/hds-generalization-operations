"""Minimal versioned CT dictionary (spec 2.2) over the distinct recorded source identities.

Two separate operations per distinct source identity (domain, system, code):

A. Canonical identity: which clinical concept the source code *is*. Established only from an explicit terminology
   assertion of synonymy:
     - ICD-9-CM / ICD-10-CM / ICD-10-PCS / SNOMED CT: the UMLS concept (CUI) holding the code's preferred-term atom
       (ICD: PT; SNOMED: FN or PT; not suppressible). Two source codes merge only when UMLS editors placed both
       preferred terms in the same CUI. A code whose preferred term sits in several CUIs is ambiguous.
     - Medication products: an RxNorm clinical/branded drug (TTY SCD or SBD; ingredient + strength + dose form)
       that the record itself co-codes with the source product code on every instance. An ingredient-level RxNorm
       co-coding (IN/PIN/MIN) is *broader* and never becomes the product's identity.
   Not used: lexical similarity, shared parents, shared ingredient, shared HDS candidate, shared OptimusKG node.

B. OptimusKG evidence mapping: which OptimusKG node the concept can be linked to for evidence retrieval, with its
   typed relation. Validated only through explicit cross-references:
     - disease/finding: OptimusKG DIS node whose ``umls_cui`` or ``UMLS:`` xref equals the canonical CUI (exact),
       PHE node whose HPO code has a preferred term in that CUI (exact);
     - medication: RxNorm ingredients of the canonical product (or of an ingredient co-coding) -> the DrugBank
       ingredient in the same CUI -> OptimusKG DRG node with that DrugBank id (relation ``has_ingredient``).
   HDS-supplied candidate nodes are classified against these (confirmed / broader / narrower / unverified) and
   unverified ones go to the review queue.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import polars as pl

SAB_OF_SYSTEM = {"http://hl7.org/fhir/sid/icd-9-cm": "ICD9CM", "http://hl7.org/fhir/sid/icd-10-cm": "ICD10CM",
                 "http://www.cms.gov/Medicare/Coding/ICD10": "ICD10PCS", "http://snomed.info/sct": "SNOMEDCT_US"}
PREFERRED_TTY = {"ICD9CM": ("PT",), "ICD10CM": ("PT",), "ICD10PCS": ("PT",), "SNOMEDCT_US": ("FN", "PT")}
# A code that is a non-billable header in this release has no PT, only the source's own hierarchical term (HT) for that
# same code. HT is used only when the code has no PT. Entry terms (ET) are inclusion terms and are never used.
FALLBACK_TTY = {"ICD9CM": ("HT",), "ICD10CM": ("HT",), "ICD10PCS": ("HT",)}
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
PRODUCT_TTY = ("SCD", "SBD")
INGREDIENT_TTY = ("IN", "PIN", "MIN")
D_ITEMS_SYSTEMS = {"http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-d-items": "procedureevents",
                   "http://mimic.mit.edu/fhir/mimic/CodeSystem/mimic-medication-icu": "inputevents"}
DOMAIN = {"Condition": "condition", "Procedure": "procedure", "MedicationRequest": "medication",
          "MedicationAdministration": "medication", "MedicationDispense": "medication",
          "MedicationStatement": "medication", "Observation": "observation", "DiagnosticReport": "report"}
ISA = "116680003"


@dataclass
class Resources:
    umls_pref: pl.DataFrame            # sab, code, cui (preferred atoms only)
    tuis: dict[str, set[str]]
    snomed_parents: dict[str, list[str]]
    snomed_fsn: dict[str, str]
    cui_snomed: dict[str, list[str]]    # CUI -> SNOMED codes with a preferred atom in it
    hpo_by_cui: dict[str, list[str]]
    drugbank_by_cui: dict[str, list[str]]
    rx_tty: dict[str, set[str]]
    rx_name: dict[str, str]
    rx_cui: dict[str, str]
    rx_edges: pl.DataFrame              # x1, rela, x2 : "x2 rela x1"
    okg_dis_by_cui: dict[str, list[str]]
    okg_node: dict[str, dict]
    okg_by_drugbank: dict[str, list[str]]
    okg_snomed: dict[str, set[str]]     # node -> SNOMED ids it states
    d_items: dict[tuple[str, str], tuple[str, str]]   # (linksto, itemid) -> (category, label)
    versions: dict = field(default_factory=dict)
    _anc: dict = field(default_factory=dict)

    def snomed_ancestors(self, c: str) -> set[str]:
        if c in self._anc:
            return self._anc[c]
        out, st = set(), [c]
        while st:
            for p in self.snomed_parents.get(st.pop(), []):
                if p not in out:
                    out.add(p)
                    st.append(p)
        self._anc[c] = out
        return out


def load_resources(umls_index: Path, rxnorm_index: Path, rf2_dir: Path, optimus_nodes: Path, d_items: Path,
                   log=print) -> Resources:
    log("  loading UMLS index ...")
    conso = pl.read_parquet(umls_index / "conso.parquet").filter(pl.col("suppress") == "N")
    pref = pl.concat([conso.filter((pl.col("sab") == s) & pl.col("tty").is_in(list(t))) for s, t in PREFERRED_TTY.items()])
    pref = pref.select("sab", "code", "cui").unique().with_columns(pl.lit("PT").alias("term_type"))
    fb = pl.concat([conso.filter((pl.col("sab") == s) & pl.col("tty").is_in(list(t))) for s, t in FALLBACK_TTY.items()])
    fb = fb.select("sab", "code", "cui").unique().join(pref.select("sab", "code"), on=["sab", "code"], how="anti")
    pref = pl.concat([pref, fb.with_columns(pl.lit("HT").alias("term_type"))])
    sty = pl.read_parquet(umls_index / "sty.parquet")
    tuis: dict[str, set[str]] = {}
    want = set(pref["cui"])
    for cui, tui in sty.filter(pl.col("cui").is_in(sorted(want))).iter_rows():
        tuis.setdefault(cui, set()).add(tui)
    cui_snomed: dict[str, list[str]] = {}
    for cui, code in pref.filter(pl.col("sab") == "SNOMEDCT_US").select("cui", "code").unique().sort("code").iter_rows():
        cui_snomed.setdefault(cui, []).append(code)
    hpo, db = {}, {}
    for cui, code in conso.filter((pl.col("sab") == "HPO") & (pl.col("tty") == "PT")).select("cui", "code").unique().sort("code").iter_rows():
        hpo.setdefault(cui, []).append(code)
    for cui, code in conso.filter((pl.col("sab") == "DRUGBANK") & (pl.col("tty") == "IN")).select("cui", "code").unique().sort("code").iter_rows():
        db.setdefault(cui, []).append(code)
    log("  loading SNOMED CT RF2 ...")
    t = rf2_dir / "Snapshot" / "Terminology"
    rel = pl.read_csv(next(t.glob("sct2_Relationship_Snapshot_*.txt")), separator="\t", quote_char=None,
                      schema_overrides={"sourceId": pl.Utf8, "destinationId": pl.Utf8, "typeId": pl.Utf8, "active": pl.Int8})
    rel = rel.filter((pl.col("active") == 1) & (pl.col("typeId") == ISA))
    parents: dict[str, list[str]] = {}
    for s, d in zip(rel["sourceId"], rel["destinationId"]):
        parents.setdefault(s, []).append(d)
    desc = pl.read_csv(next(t.glob("sct2_Description_Snapshot-en_*.txt")), separator="\t", quote_char=None,
                       schema_overrides={"conceptId": pl.Utf8, "typeId": pl.Utf8, "active": pl.Int8})
    desc = desc.filter((pl.col("active") == 1) & (pl.col("typeId") == "900000000000003001"))
    fsn = dict(zip(desc["conceptId"], desc["term"]))
    log("  loading RxNorm index ...")
    rc = pl.read_parquet(rxnorm_index / "rx_conso.parquet").filter(pl.col("suppress") == "N")
    rx_tty: dict[str, set[str]] = {}
    for x, tt in rc.select("rxcui", "tty").unique().iter_rows():
        rx_tty.setdefault(x, set()).add(tt)
    names = rc.filter(pl.col("tty").is_in(["SCD", "SBD", "IN", "PIN", "MIN", "GPCK", "BPCK", "BN", "SCDC"])).sort("rxcui", "tty")
    rx_name = dict(zip(names["rxcui"], names["str"]))
    rx_cui = dict(zip(rc["rxcui"], rc["cui"]))
    a2r = rc.select("aui", "rxcui").unique()
    rr = pl.read_parquet(rxnorm_index / "rx_rel.parquet").filter(pl.col("rela").is_in(["constitutes", "ingredient_of", "has_tradename"]))
    edges = (rr.join(a2r.rename({"aui": "aui1", "rxcui": "x1"}), on="aui1")
             .join(a2r.rename({"aui": "aui2", "rxcui": "x2"}), on="aui2").select("x1", "rela", "x2").unique())
    log("  loading OptimusKG nodes and MIMIC d_items ...")
    nodes = pl.read_parquet(optimus_nodes).filter(pl.col("label").is_in(["DIS", "PHE", "DRG"]))
    okg_node, dis_by_cui, by_db, okg_sn = {}, {}, {}, {}
    for nid, lab, props in nodes.iter_rows():
        p = json.loads(props)
        okg_node[nid] = {"label": lab, "name": p.get("name"), "namespace": nid.split("_")[0].split(":")[0]}
        cuis = set()
        if p.get("umls_cui"):
            cuis.add(p["umls_cui"])
        sn = {s.split(".")[0] for s in (p.get("snomed_concept_ids") or [])}
        for x in p.get("xrefs") or []:
            if x.startswith("UMLS:"):
                cuis.add(x[5:])
            elif x.startswith("SCTID:"):
                sn.add(x[6:])
        if lab == "DIS":
            for c in cuis:
                dis_by_cui.setdefault(c, []).append(nid)
        if sn:
            okg_sn[nid] = sn
        if lab == "DRG":
            ids = [nid.split(":", 1)[1]] if nid.startswith("DRUGBANK:") else [s for s in (p.get("source_ids") or []) if str(s).startswith("DB")]
            for d in ids:
                by_db.setdefault(d, []).append(nid)
    di = pl.read_csv(d_items, infer_schema_length=0)
    dmap = {(lk, i): (cat, lab) for i, lab, lk, cat in di.select("itemid", "label", "linksto", "category").iter_rows()}
    for d in (dis_by_cui, by_db):
        for k in d:
            d[k] = sorted(set(d[k]))
    umls_manifest = json.loads((umls_index / "manifest.json").read_text())
    rx_manifest = json.loads((rxnorm_index / "manifest.json").read_text())
    versions = {"umls_release": umls_manifest.get("release"), "umls_index": umls_manifest.get("index_version"),
                "rxnorm_index": rx_manifest.get("index_version"), "rxnorm_release": rx_manifest.get("release"),
                "snomed_rf2": rf2_dir.name, "optimuskg_nodes": str(optimus_nodes), "d_items": str(d_items)}
    return Resources(pref, tuis, parents, fsn, cui_snomed, hpo, db, rx_tty, rx_name, rx_cui, edges, dis_by_cui,
                     okg_node, by_db, okg_sn, dmap, versions)


# ------------------------------------------------------------------ semantics

def semantic_type(ident: dict, res: Resources, policy: dict, registry: dict[tuple[str, str], dict]) -> tuple[str, str, str]:
    """(semantic_type, rule_id, evidence) for one distinct identity. ident has resource_type, clinical_role, system,
    code, cui, tuis."""
    sysc, code, rt, role = ident["system"], ident["code"], ident["resource_type"], ident["clinical_role"]
    reg = registry.get((sysc, code))
    if reg:
        return reg["semantic_type"], "REGISTRY", "; ".join(reg["evidence"])
    groups = policy["umls_semantic_groups"]
    if rt in ("MedicationDispense", "MedicationStatement"):
        return "medication_dispense_or_statement", "RESOURCE", f"{rt} resource"
    if sysc in D_ITEMS_SYSTEMS and rt in ("Procedure", "MedicationAdministration"):
        lk = D_ITEMS_SYSTEMS[sysc]
        hit = res.d_items.get((lk, code))
        if hit is None:
            return "unresolved", "D_ITEMS", f"itemid {code} not in d_items ({lk})"
        st = policy["mimic_d_items_category"][lk].get(hit[0], "unresolved")
        return st, "D_ITEMS", f"d_items itemid {code} '{hit[1]}': linksto={lk}, category='{hit[0]}'"
    if rt == "Condition":
        if not ident["cui"]:
            return "unresolved", "UMLS_TUI", "no UMLS preferred-term concept for the code"
        tu = ident["tuis"]
        if tu & set(groups["DISO_disease"]):
            return "disease_or_condition", "UMLS_TUI", f"{ident['cui']} TUI {sorted(tu)} in DISO (disease)"
        if tu & set(groups["DISO_finding"]):
            return "clinical_finding", "UMLS_TUI", f"{ident['cui']} TUI {sorted(tu)} in DISO (finding)"
        return "unresolved", "UMLS_TUI", f"{ident['cui']} TUI {sorted(tu)} outside the Disorders group"
    if rt == "Procedure":
        if sysc == "http://snomed.info/sct":
            rule = policy["snomed_procedure_rule"]
            anc = res.snomed_ancestors(code)
            if rule["administrative_root"] in anc:
                return "administrative_or_workflow", "SNOMED_ISA", f"SNOMED {code} descends from 14734007 |Administrative procedure|"
            if rule["procedure_root"] in anc:
                inter = "386053000 |Evaluation procedure|" if "386053000" in anc else "71388002 |Procedure|"
                return "clinical_procedure", "SNOMED_ISA", f"SNOMED {code} '{res.snomed_fsn.get(code)}' descends from {inter}, not from 14734007 |Administrative procedure|"
            return "unresolved", "SNOMED_ISA", f"SNOMED {code} not under 71388002"
        if not ident["cui"]:
            return "unresolved", "UMLS_TUI", "no UMLS preferred-term concept for the code"
        if ident["tuis"] & set(groups["PROC"]):
            return "clinical_procedure", "UMLS_TUI", f"{ident['cui']} TUI {sorted(ident['tuis'])} in PROC"
        return "unresolved", "UMLS_TUI", f"{ident['cui']} TUI {sorted(ident['tuis'])} outside PROC"
    if rt == "Observation":
        key = f"Observation:{role}"
        st = policy["resource_defaults"].get(key, policy["resource_defaults"]["Observation"])
        return st, "PROFILE", f"Observation role {role} (profile semantics)"
    return policy["resource_defaults"].get(rt, "unresolved"), "RESOURCE", f"{rt} resource semantics"


# ------------------------------------------------------------------ RxNorm

def rx_ingredients(rxcui: str, res: Resources) -> list[str]:
    tt = res.rx_tty.get(rxcui, set())
    if tt & set(INGREDIENT_TTY):
        return [rxcui]
    e = res.rx_edges
    comps = set(e.filter((pl.col("x1") == rxcui) & (pl.col("rela") == "constitutes"))["x2"])
    ings = set(e.filter(pl.col("x1").is_in(sorted(comps)) & (pl.col("rela") == "ingredient_of"))["x2"]) if comps else set()
    return sorted(i for i in ings if res.rx_tty.get(i, set()) & {"IN"})


# ------------------------------------------------------------------ dictionary

def medication_rxnorm(concepts: pl.DataFrame) -> dict[tuple[str, str], tuple[set[str], int, int]]:
    """(system, code) of a medication source identity -> (RxNorm codes recorded alongside it, instances with an
    RxNorm co-coding, all instances), over every medication resource type and role."""
    m = concepts.filter(pl.col("resource_type").str.starts_with("Medication") & pl.col("source_code").is_not_null())
    m = m.with_columns(pl.col("source_codings_json").str.extract_all(r'"code": "([^"]+)", "display": [^,]+, "origin": "[^"]+", "system": "http://www.nlm.nih.gov/research/umls/rxnorm"').alias("_rx"))
    out: dict[tuple[str, str], list] = {}
    for sysc, code, rx in m.select("source_system", "source_code", "_rx").iter_rows():
        e = out.setdefault((sysc, code), [set(), 0, 0])
        e[2] += 1
        if rx:
            e[1] += 1
            for x in rx:
                e[0].add(x.split('"code": "')[1].split('"')[0])
    return {k: (v[0], v[1], v[2]) for k, v in out.items()}


def build_dictionary(concepts: pl.DataFrame, res: Resources, policy: dict, registry_raw: dict) -> dict[str, pl.DataFrame]:
    registry = {(e["system"], e["code"]): e for e in registry_raw["entries"]}
    ids = (concepts.group_by("resource_type", "clinical_role", "source_system", "source_code").agg(
        pl.col("label").drop_nulls().mode().sort().first().alias("source_label"),
        pl.col("source_identity_key").first(), pl.len().alias("instances"),
        pl.col("patient_id").n_unique().alias("patients"),
        pl.col("source_codings_json").drop_nulls().unique().alias("_codings"),
        pl.col("hds_candidate_codings_json").drop_nulls().unique().alias("_hds"),
        pl.col("hds_stage1_ids_json").drop_nulls().unique().alias("_s1"),
    ).with_columns(pl.col("resource_type").replace_strict(DOMAIN, default="other").alias("domain"))
     .sort("domain", "resource_type", "clinical_role", "source_system", "source_code", nulls_last=True))
    med_rx = medication_rxnorm(concepts)
    pref = {(s, c): [] for s, c in zip(res.umls_pref["sab"], res.umls_pref["code"])}
    pref_tty: dict[tuple[str, str], str] = {}
    for s, c, cui, tt in res.umls_pref.select("sab", "code", "cui", "term_type").iter_rows():
        pref[(s, c)].append(cui)
        pref_tty[(s, c)] = tt
    dict_rows, term_rows, okg_rows = [], [], []
    v = res.versions
    for r in ids.iter_rows(named=True):
        sysc, code = r["source_system"], r["source_code"]
        sab = SAB_OF_SYSTEM.get(sysc)
        cuis = sorted(set(pref.get((sab, code), []))) if sab and code else []
        cui = cuis[0] if len(cuis) == 1 else None
        ident = {"system": sysc, "code": code, "resource_type": r["resource_type"], "clinical_role": r["clinical_role"],
                 "cui": cui, "tuis": res.tuis.get(cui, set()) if cui else set()}
        st, srule, sev = semantic_type(ident, res, policy, registry) if code else ("unresolved", "NONE", "no source code")
        canon = {"canonical_ct_id": None, "canonical_label": None, "canonical_relation": None,
                 "canonical_status": "unresolved", "canonical_source": None, "canonical_version": None,
                 "snomed_equivalents": None, "ambiguity": None}
        ingredients: list[str] = []
        ing_basis = None
        if sab:
            if len(cuis) > 1:
                canon.update(canonical_status="ambiguous", ambiguity=f"preferred term in {len(cuis)} CUIs: {cuis}")
            elif cui:
                sn = res.cui_snomed.get(cui, [])
                lab = res.snomed_fsn.get(sn[0]) if len(sn) == 1 else None
                canon.update(canonical_ct_id=f"UMLS:{cui}", canonical_label=lab or r["source_label"],
                             canonical_relation="exact", canonical_status="exact_umls_synonymy",
                             canonical_source=f"UMLS {v['umls_release']} MRCONSO: {sab} {code} " + (
                                 "preferred term" if pref_tty.get((sab, code)) == "PT" else "hierarchical term (code has no PT in this release)") + f" in {cui}",
                             canonical_version=f"UMLS {v['umls_release']}", snomed_equivalents=";".join(sn) or None)
            else:
                canon["ambiguity"] = f"no UMLS {v['umls_release']} preferred term for {sab} {code}"
        elif r["domain"] == "medication" and code:
            rxs, with_rx, all_inst = med_rx.get((sysc, code), (set(), 0, 0))
            if not rxs:
                canon["ambiguity"] = "no RxNorm co-coding recorded"
            elif len(rxs) > 1:
                canon.update(canonical_status="ambiguous", ambiguity=f"co-coded with {len(rxs)} RxNorm codes: {sorted(rxs)}")
            else:
                x = next(iter(rxs))
                tt = res.rx_tty.get(x, set())
                cov = f"co-coded on {with_rx}/{all_inst} medication instances, never contradicted"
                if tt & set(PRODUCT_TTY):
                    canon.update(canonical_ct_id=f"RXNORM:{x}", canonical_label=res.rx_name.get(x), canonical_relation="exact",
                                 canonical_status="exact_rxnorm_product",
                                 canonical_source=f"recorded co-coding of {sysc.rsplit('/', 1)[-1]}|{code} with RxNorm {x} ({'/'.join(sorted(tt & set(PRODUCT_TTY)))}; {cov}); RxNorm {v['rxnorm_release']}",
                                 canonical_version=f"RxNorm (UMLS {v['rxnorm_release']})")
                elif tt & set(INGREDIENT_TTY):
                    canon.update(canonical_status="broader_only", canonical_relation=None,
                                 ambiguity=f"co-coded RxNorm {x} is an ingredient ({'/'.join(sorted(tt & set(INGREDIENT_TTY)))}): broader than the product")
                    term_rows.append(_term(r, "RXNORM", x, res.rx_name.get(x), "broader", "validated_recorded_cocoding",
                                           f"recorded co-coding ({cov}); RxNorm TTY {sorted(tt)}", v))
                else:
                    canon["ambiguity"] = f"co-coded RxNorm {x} with TTY {sorted(tt) or 'not in RxNorm index'}"
                ingredients = rx_ingredients(x, res)
                ing_basis = f"RxNorm {x} -> ingredients {ingredients}"
        if canon["canonical_status"] == "exact_rxnorm_product" or canon["canonical_status"] == "exact_umls_synonymy":
            term_rows.append(_term(r, canon["canonical_ct_id"].split(":")[0], canon["canonical_ct_id"].split(":", 1)[1],
                                   canon["canonical_label"], "exact", "validated", canon["canonical_source"], v))
        # HDS candidates: classify, never adopt
        hds = {}
        for hj in r["_hds"]:
            for h in json.loads(hj):
                hds[(h.get("system"), h.get("code"))] = h
        for (hs, hc), h in sorted(hds.items(), key=lambda kv: (kv[0][0] or "", kv[0][1] or "")):
            rel, why = _classify_hds(hs, hc, cui, canon, ingredients, res)
            term_rows.append(_term(r, (hs or "").rsplit("/", 1)[-1], hc, res.snomed_fsn.get(hc) if hs == "http://snomed.info/sct" else None,
                                   rel, "validated" if rel in ("exact", "broader", "narrower", "related_has_ingredient") else "unverified",
                                   f"HDS urn:hds:fhir:coding-added rule: {h.get('rule')}; classification: {why}", v, origin="hds_candidate"))
        # OptimusKG
        okg = _okg(r, st, cui, ingredients, ing_basis, res)
        s1 = sorted({i for sj in r["_s1"] for i in json.loads(sj)})
        validated_ids = {o["okg_node_id"] for o in okg}
        for i in s1:
            if i in validated_ids:
                for o in okg:
                    if o["okg_node_id"] == i:
                        o["hds_candidate_agrees"] = True
                continue
            node = res.okg_node.get(i)
            rel, why = _classify_okg_candidate(i, node, cui, canon, res)
            okg.append({"okg_node_id": i, "okg_namespace": node["namespace"] if node else None,
                        "okg_node_type": node["label"] if node else None, "okg_node_name": node["name"] if node else None,
                        "mapping_relation": rel, "validation_status": "validated" if rel in ("broader", "narrower") else "unverified",
                        "mapping_source": "HDS stage1-id (urn:hds:fhir:coding-added)", "evidence": why, "hds_candidate_agrees": True})
        targets = [o for o in okg if o["validation_status"] == "validated" and o["mapping_relation"] in ("exact", "has_ingredient")]
        n_t = len({o["okg_node_id"] for o in targets})
        okg_status = ("no_compatible_node_type" if r["domain"] in ("procedure",) or st in ("identified_organism", "observable", "laboratory_workflow_or_result_status")
                      else "validated" if n_t else "candidates_unverified" if okg else "unresolved")
        for o in okg:
            okg_rows.append({"domain": r["domain"], "resource_type": r["resource_type"], "clinical_role": r["clinical_role"],
                             "source_system": sysc, "source_code": code, "source_label": r["source_label"],
                             "canonical_ct_id": canon["canonical_ct_id"], **o,
                             "ambiguous": n_t > 1 and o in targets, "mapping_version": f"OptimusKG nodes; UMLS {v['umls_release']}",
                             "hds_candidate_agrees": o.get("hds_candidate_agrees", False)})
        dict_rows.append({
            "domain": r["domain"], "resource_type": r["resource_type"], "clinical_role": r["clinical_role"],
            "source_system": sysc, "source_code": code, "source_label": r["source_label"],
            "source_identity_key": r["source_identity_key"], "source_version": None,
            "instances": r["instances"], "patients": r["patients"],
            "semantic_type": st, "semantic_rule": srule, "semantic_evidence": sev,
            "umls_cui": cui, "umls_tuis": ";".join(sorted(ident["tuis"])) or None, **canon,
            "true_parents": _parents(sab, code, cui, res),
            "rxnorm_ingredients": ";".join(f"{i}:{res.rx_name.get(i)}" for i in ingredients) or None,
            "okg_mapping_status": okg_status, "okg_validated_targets": n_t,
            "hds_candidates": len(hds), "review_status": "terminology_asserted" if canon["canonical_relation"] == "exact" else "needs_review" if canon["canonical_status"] in ("ambiguous", "broader_only") else "unresolved",
            "dictionary_version": "ct-dictionary-1.0.0",
        })
    d = pl.DataFrame(dict_rows, infer_schema_length=None)
    return {"dictionary": d, "terminology": pl.DataFrame(term_rows, infer_schema_length=None),
            "okg": pl.DataFrame(okg_rows, infer_schema_length=None) if okg_rows else pl.DataFrame()}


def _term(r, tsys, tcode, tlabel, rel, status, src, v, origin="terminology") -> dict:
    return {"domain": r["domain"], "resource_type": r["resource_type"], "clinical_role": r["clinical_role"],
            "source_system": r["source_system"], "source_code": r["source_code"], "source_label": r["source_label"],
            "target_system": tsys, "target_code": tcode, "target_label": tlabel, "mapping_relation": rel,
            "mapping_status": status, "mapping_origin": origin, "mapping_source": src,
            "terminology_version": f"UMLS {v['umls_release']}; SNOMED {v['snomed_rf2']}; RxNorm {v['rxnorm_release']}"}


def _parents(sab, code, cui, res) -> str | None:
    if sab == "SNOMEDCT_US":
        return ";".join(sorted(res.snomed_parents.get(code, []))) or None
    if cui:
        sn = res.cui_snomed.get(cui, [])
        if len(sn) == 1:
            return ";".join(f"SNOMED:{p}" for p in sorted(res.snomed_parents.get(sn[0], []))) or None
    return None


def _classify_hds(hs, hc, cui, canon, ingredients, res) -> tuple[str, str]:
    if hs == "http://snomed.info/sct":
        if cui is None:
            return "unresolved", "source has no canonical CUI to compare against"
        sn = res.cui_snomed.get(cui, [])
        if hc in sn:
            return "exact", f"SNOMED {hc} preferred term in the source's CUI {cui}"
        anc = set().union(*(res.snomed_ancestors(s) for s in sn)) if sn else set()
        if hc in anc:
            return "broader", f"SNOMED {hc} is an is-a ancestor of {sn}"
        if any(s in res.snomed_ancestors(hc) for s in sn):
            return "narrower", f"SNOMED {hc} is an is-a descendant of {sn}"
        return "related_unverified", f"SNOMED {hc} neither equivalent to nor subsumption-related to {sn or 'any SNOMED concept of ' + cui}"
    return "related_unverified", f"{(hs or '').rsplit('/', 1)[-1]} candidate: no terminology assertion links it to the source"


def _okg(r, st, cui, ingredients, basis, res) -> list[dict]:
    out = []
    if st in ("disease_or_condition", "clinical_finding") and cui:
        for nid in res.okg_dis_by_cui.get(cui, []):
            n = res.okg_node[nid]
            out.append({"okg_node_id": nid, "okg_namespace": n["namespace"], "okg_node_type": n["label"], "okg_node_name": n["name"],
                        "mapping_relation": "exact", "validation_status": "validated",
                        "mapping_source": "OptimusKG node umls_cui / UMLS xref", "evidence": f"node cross-references the source's CUI {cui}"})
        for hp in res.hpo_by_cui.get(cui, []):
            nid = "HP_" + hp.split(":")[1]
            if nid in res.okg_node:
                n = res.okg_node[nid]
                out.append({"okg_node_id": nid, "okg_namespace": "HP", "okg_node_type": n["label"], "okg_node_name": n["name"],
                            "mapping_relation": "exact", "validation_status": "validated",
                            "mapping_source": "UMLS MRCONSO HPO PT", "evidence": f"HPO {hp} preferred term in the source's CUI {cui}"})
    if r["domain"] == "medication" and ingredients:
        for ing in ingredients:
            icui = res.rx_cui.get(ing)
            for dbid in res.drugbank_by_cui.get(icui, []):
                for nid in res.okg_by_drugbank.get(dbid, []):
                    n = res.okg_node[nid]
                    out.append({"okg_node_id": nid, "okg_namespace": n["namespace"], "okg_node_type": n["label"], "okg_node_name": n["name"],
                                "mapping_relation": "has_ingredient", "validation_status": "validated",
                                "mapping_source": "RxNorm ingredient -> UMLS DrugBank IN (same CUI) -> OptimusKG DrugBank id",
                                "evidence": f"{basis}; ingredient {ing} ({res.rx_name.get(ing)}) CUI {icui} = DrugBank {dbid}"})
    seen, uniq = set(), []
    for o in out:
        if o["okg_node_id"] not in seen:
            seen.add(o["okg_node_id"])
            uniq.append(o)
    return uniq


def _classify_okg_candidate(nid, node, cui, canon, res) -> tuple[str, str]:
    if node is None:
        return "unresolved", "candidate id is not an OptimusKG DIS/PHE/DRG node"
    sn_src = res.cui_snomed.get(cui, []) if cui else []
    sn_node = res.okg_snomed.get(nid, set())
    if sn_src and sn_node:
        anc = set().union(*(res.snomed_ancestors(s) for s in sn_src))
        if sn_node & anc:
            return "broader", f"node SNOMED {sorted(sn_node & anc)} is an ancestor of the source's SNOMED {sn_src}"
        if any(s in res.snomed_ancestors(n) for n in sn_node for s in sn_src):
            return "narrower", f"node SNOMED {sorted(sn_node)} descends from the source's SNOMED {sn_src}"
    return "related_unverified", "no explicit cross-reference or subsumption links the candidate to the source"
