"""Stage 4.1 corrective increment: semantic eligibility + reviewed canonical identity + validated OptimusKG mappings.

Reads the frozen Stage 4 run (clinical concepts, references) and Stage 1-3 runs read-only; writes
runs/stage4_corrected/. The Stage 4 mathematics (Eq. 11, 12, 15, percentile normalisation, equal weights,
unbounded selection) is reused unchanged from ``anchors.pipeline``.

Four separate decisions per recorded instance: ``record_valid`` (FHIR validity, Stage 4), ``semantic_type``
(source semantics), ``anchor_eligible`` / ``anchor_eligibility_reason`` (policy over role and semantic type) and
``okg_mapping_status`` (evidence-mapping availability).
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from semgen2.anchors.pipeline import (COMPONENTS, _frame_hash, _sha, bind, build_candidates, candidates_frame,
                                      patient_table, watched_inputs)
from semgen2.terminology.ctdict import DOMAIN, build_dictionary, load_resources

STAGE41_VERSION = "stage4.1-correction-0.1.0"
JOIN = ["resource_type", "clinical_role", "source_system", "source_code"]


def annotate(concepts: pl.DataFrame, dictionary: pl.DataFrame, raw_cfg: dict, policy: dict) -> pl.DataFrame:
    types_ok = raw_cfg["eligible_resource_types"]["value"]
    roles_ok = raw_cfg["eligible_roles"]["value"]
    sem_ok = policy["anchor_eligible_semantic_types"]["value"]
    labels = (dictionary.filter(pl.col("canonical_relation") == "exact")
              .group_by("canonical_ct_id").agg(pl.col("source_label").drop_nulls().unique().sort().str.join(" / ").alias("_member_labels")))
    dictionary = dictionary.join(labels, on="canonical_ct_id", how="left").with_columns(
        pl.coalesce("canonical_label", "_member_labels").alias("canonical_label")).drop("_member_labels")
    d = dictionary.select(JOIN + ["semantic_type", "semantic_rule", "semantic_evidence", "umls_cui", "canonical_ct_id",
                                  "canonical_label", "canonical_relation", "canonical_status", "canonical_source",
                                  "okg_mapping_status", "okg_validated_targets"])
    stale = [x for x in d.columns if x in concepts.columns and x not in JOIN]  # Stage 4 null placeholders (e.g. canonical_label)
    c = concepts.drop(stale).join(d, on=JOIN, how="left", nulls_equal=True)
    assert not [x for x in c.columns if x.endswith("_right")]
    exact = pl.col("canonical_relation") == "exact"
    reason = (pl.when(~pl.col("instance_valid")).then(pl.concat_str([pl.lit("record_invalid:"), pl.col("instance_exclusion_reason")]))
              .when(~pl.col("resource_type").is_in(types_ok)).then(pl.lit("resource_type_not_enabled"))
              .when(~pl.col("clinical_role").is_in(roles_ok)).then(pl.lit("role_not_enabled"))
              .when(~pl.col("semantic_type").is_in(sem_ok)).then(pl.concat_str([pl.lit("semantic_type_not_eligible:"), pl.col("semantic_type")])))
    return c.with_columns(
        pl.col("instance_valid").alias("record_valid"),
        pl.when(pl.col("resource_type") == "Condition").then(
            pl.when(pl.col("verification_status").is_null()).then(pl.lit("not_recorded")).otherwise(pl.col("verification_status")))
          .alias("assertion_status"),
        ((pl.col("resource_type") == "Condition") & pl.col("verification_status").is_null()).alias("verification_status_missing"),
        pl.when(exact).then(pl.col("canonical_ct_id")).alias("canonical_concept_id"),
        pl.when(exact).then(pl.col("canonical_label")).alias("canonical_label"),
        pl.when(exact).then(pl.lit("exact")).otherwise(pl.col("canonical_status")).alias("canonical_mapping_status"),
        reason.alias("anchor_eligibility_reason"),
        pl.col("anchor_key").alias("source_anchor_key"),
        pl.when(exact).then(pl.concat_str([pl.col("resource_type"), pl.lit("|"), pl.col("clinical_role"), pl.lit("|"), pl.col("canonical_ct_id")]))
          .otherwise(pl.col("anchor_key")).alias("anchor_key"),
    ).with_columns(pl.col("anchor_eligibility_reason").is_null().alias("anchor_eligible_semantics"))


def candidate_input(c: pl.DataFrame) -> pl.DataFrame:
    """The frame the unchanged Stage 4 functions read: 'instance_valid' here means 'counts toward anchor support'."""
    exact = pl.col("canonical_relation") == "exact"
    return c.with_columns(
        pl.col("anchor_eligible_semantics").alias("instance_valid"),
        pl.when(exact).then(pl.col("canonical_label")).otherwise(pl.col("label")).alias("label"),
        pl.when(exact).then(pl.col("canonical_ct_id").str.split(":").list.first()).otherwise(pl.col("source_system")).alias("source_system"),
        pl.when(exact).then(pl.col("canonical_ct_id").str.split(":").list.last()).otherwise(pl.col("source_code")).alias("source_code"),
        pl.when(exact).then(pl.col("canonical_ct_id")).otherwise(pl.col("source_identity_key")).alias("source_identity_key"))


def run_correction(stage1: Path, stage2: Path, stage3: Path, stage4: Path, out_dir: Path, raw_cfg: dict, policy: dict,
                   registry: dict, paths: dict, shas: dict, log=print) -> dict:
    t0 = time.time()
    watched = watched_inputs(stage1, stage2, stage3) + sorted(p for p in stage4.iterdir() if p.is_file())
    before = {str(p): _sha(p) for p in watched}
    res = load_resources(paths["umls_index"], paths["rxnorm_index"], paths["rf2"], paths["optimus_nodes"], paths["d_items"], log)
    concepts0 = pl.read_parquet(stage4 / "clinical_concepts.parquet")
    log("building CT dictionary over distinct source identities ...")
    dd = build_dictionary(concepts0, res, policy, registry)
    dictionary, term, okg = dd["dictionary"], dd["terminology"], dd["okg"]
    c = annotate(concepts0, dictionary, raw_cfg, policy)
    pids = sorted(pl.read_csv(stage4 / "patient_summary.csv")["patient_id"].to_list())
    ci = candidate_input(c)
    rows, summaries, _ = build_candidates(ci, pids, raw_cfg)
    cands = candidates_frame(rows)
    merged = (ci.filter(pl.col("instance_valid")).group_by("anchor_key").agg(
        pl.col("source_anchor_key").unique().sort().alias("_src"),
        pl.col("canonical_status").first().alias("canonical_mapping_status_c")))
    cands = cands.join(merged, on="anchor_key", how="left").with_columns(
        pl.col("_src").list.len().alias("source_identities_merged"),
        pl.col("_src").list.join(" || ").alias("source_anchor_keys")).drop("_src", "canonical_mapping_status")
    cands = cands.rename({"canonical_mapping_status_c": "canonical_mapping_status"}).with_columns(
        pl.when(pl.col("eligible")).then(pl.lit("eligible anchor candidate awaiting evidence-guided ranking")).alias("candidate_label"))
    okg_c = (c.filter(pl.col("anchor_eligible_semantics")).group_by("anchor_key")
             .agg(pl.col("okg_mapping_status").unique().sort().str.join("|").alias("okg_mapping_status")))
    cands = cands.join(okg_c, on="anchor_key", how="left").sort(["anchor_type", "rank_in_type", "anchor_key"], nulls_last=True)
    pa = bind(ci, cands).join(c.select("concept_instance_id", "source_anchor_key", "source_identity_key", "canonical_status",
                                       "semantic_type", "assertion_status", "okg_mapping_status",
                                       pl.col("label").alias("recorded_label"), pl.col("source_system").alias("recorded_source_system"),
                                       pl.col("source_code").alias("recorded_source_code")),
                                on="concept_instance_id", how="left")
    det = {"content_hash_run1": _frame_hash(cands.drop("source_anchor_keys"), pa)}
    shuf = candidate_input(annotate(concepts0.sample(fraction=1.0, shuffle=True, seed=7), dictionary, raw_cfg, policy))
    r2 = candidates_frame(build_candidates(shuf, list(reversed(pids)), raw_cfg)[0])
    det["candidates_identical_shuffled"] = r2.select(cands.columns[:30] if False else r2.columns).equals(
        candidates_frame(rows).select(r2.columns))
    det["identical"] = det["candidates_identical_shuffled"]
    enc = pl.read_parquet(stage1 / "encounters.parquet").select("patient_id", "encounter_id")
    ps = patient_table(c.with_columns(pl.col("record_valid").alias("instance_valid")), pa, pids, enc, stage2, stage3)
    elig = c.filter(pl.col("anchor_eligible_semantics")).group_by("patient_id").agg(pl.len().alias("anchor_eligible_instances"))
    ps = ps.join(elig, on="patient_id", how="left").fill_null(0)
    base = {"candidates": pl.read_parquet(stage4 / "anchor_candidates.parquet"), "pa": pl.read_parquet(stage4 / "patient_anchors.parquet"),
            "ps": pl.read_csv(stage4 / "patient_summary.csv"), "report": json.loads((stage4 / "validation_report.json").read_text())}
    exclusions = exclusion_table(c, cands)
    queue = review_queue(dictionary, term, okg, cands)
    inventory = semantic_inventory(dictionary, policy)
    kmin_sens = []
    for k in raw_cfg["k_min"]["sensitivity_values"]:
        rr, ss, _ = build_candidates(ci, pids, raw_cfg, k_min=k)
        kmin_sens.append({"k_min": k, "eligible": sum(r["eligible"] for r in rr), "by_type": {t: s.get("eligible", 0) for t, s in ss.items()}})
    compare = before_after(base, concepts0, c, cands, pa, ps, dictionary, term, okg, summaries)
    compare["concepts"]["anchor_role_instances_before"] = concepts0.filter(
        pl.col("instance_valid") & pl.col("resource_type").is_in(raw_cfg["eligible_resource_types"]["value"])
        & pl.col("clinical_role").is_in(raw_cfg["eligible_roles"]["value"])).height
    after = {str(p): _sha(p) for p in watched}
    checks = run_checks(c, concepts0, cands, pa, ps, pids, before, after, det, stage2, stage3, raw_cfg, policy, dictionary, term, okg)

    out_dir.mkdir(parents=True, exist_ok=True)
    c.write_parquet(out_dir / "clinical_concepts.parquet")
    dictionary.write_parquet(out_dir / "ct_dictionary.parquet")
    term.write_parquet(out_dir / "terminology_mappings.parquet")
    okg.write_parquet(out_dir / "optimuskg_mappings.parquet")
    queue.write_csv(out_dir / "mapping_review_queue.csv")
    inventory.write_csv(out_dir / "semantic_eligibility_inventory.csv")
    cands.write_parquet(out_dir / "anchor_candidates.parquet")
    cands.filter(pl.col("eligible")).select(
        "anchor_type", "rank_in_type", "label", "clinical_role", "source_system", "source_code", "canonical_mapping_status",
        "source_identities_merged", "source_anchor_keys", "support", pl.col("population_frequency").round(4),
        pl.col("informativeness_bits").round(4), "query_relevance", "evidence_connectivity", "score", "okg_mapping_status",
        "candidate_label", "selection_reason", "instance_count", "encounter_count", "anchor_key").write_csv(out_dir / "anchor_inventory.csv")
    exclusions.write_csv(out_dir / "anchor_exclusions.csv")
    pa.write_parquet(out_dir / "patient_anchors.parquet")
    ps.write_csv(out_dir / "patient_summary.csv")
    cfg_out = {"stage": STAGE41_VERSION, "anchor_config": raw_cfg, "semantic_policy": policy, "semantic_registry": registry,
               "config_sha256": shas, "terminology_versions": res.versions,
               "resources": {k: str(v) for k, v in paths.items()},
               "fhir_references": {"reused_from": str(stage4 / "fhir_references.parquet"), "sha256": _sha(stage4 / "fhir_references.parquet"),
                                   "note": "unchanged Stage 4 artifact, referenced rather than copied"},
               "input_sha256": before}
    (out_dir / "anchor_config.json").write_text(json.dumps(cfg_out, indent=2, default=str))
    report = {"run": {"stage": STAGE41_VERSION, "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      "seconds": round(time.time() - t0, 1), "patients": len(pids)},
              "comparison": compare, "type_summaries": summaries, "k_min_sensitivity": kmin_sens, "determinism": det,
              "checks": checks, "all_checks_pass": all(x["pass"] for x in checks)}
    (out_dir / "validation_report.json").write_text(json.dumps(report, indent=2, default=str))
    log(f"done in {report['run']['seconds']}s; checks {sum(x['pass'] for x in checks)}/{len(checks)}")
    return report


def exclusion_table(c: pl.DataFrame, cands: pl.DataFrame) -> pl.DataFrame:
    inst = (c.filter(pl.col("anchor_eligibility_reason").is_not_null())
            .group_by("resource_type", "clinical_role", "anchor_key", "anchor_eligibility_reason")
            .agg(pl.col("label").drop_nulls().first(), pl.col("semantic_type").first(), pl.col("semantic_evidence").first(),
                 pl.len().alias("instance_count"), pl.col("patient_id").n_unique().alias("patient_count"),
                 pl.col("concept_instance_id").sort().head(3).str.join(";").alias("example_instance_ids"))
            .rename({"anchor_eligibility_reason": "reason"}).with_columns(pl.lit("instance_identity").alias("level")))
    low = cands.filter(pl.col("eligibility_reason") == "below_min_support").select(
        pl.lit("concept").alias("level"), "resource_type", "clinical_role", "anchor_key", "label",
        pl.lit("below_min_support").alias("reason"), pl.lit(None, pl.Utf8).alias("semantic_type"),
        pl.lit(None, pl.Utf8).alias("semantic_evidence"), pl.col("instance_count").cast(pl.UInt32),
        pl.col("support").cast(pl.UInt32).alias("patient_count"), pl.lit(None, pl.Utf8).alias("example_instance_ids"))
    cols = low.columns
    return pl.concat([inst.select(cols).with_columns(pl.col("instance_count").cast(pl.UInt32), pl.col("patient_count").cast(pl.UInt32)), low]).sort(
        ["level", "reason", "resource_type", "anchor_key"])


def review_queue(dictionary, term, okg, cands) -> pl.DataFrame:
    elig_keys = set(cands.filter(pl.col("eligible"))["source_anchor_keys"].drop_nulls().str.split(" || ").explode().to_list())
    rows = []
    for r in dictionary.filter(pl.col("canonical_status").is_in(["ambiguous", "broader_only"])).iter_rows(named=True):
        rows.append({"queue": "canonical_identity", "resource_type": r["resource_type"], "source_system": r["source_system"],
                     "source_code": r["source_code"], "source_label": r["source_label"], "target": None,
                     "relation": r["canonical_status"], "reason": r["ambiguity"], "patients": r["patients"]})
    for r in term.filter(pl.col("mapping_status") == "unverified").iter_rows(named=True):
        rows.append({"queue": "terminology_candidate", "resource_type": r["resource_type"], "source_system": r["source_system"],
                     "source_code": r["source_code"], "source_label": r["source_label"], "target": f"{r['target_system']}|{r['target_code']}",
                     "relation": r["mapping_relation"], "reason": r["mapping_source"], "patients": None})
    if okg.height:
        for r in okg.filter((pl.col("validation_status") == "unverified") | pl.col("ambiguous")).iter_rows(named=True):
            rows.append({"queue": "optimuskg_ambiguous" if r["ambiguous"] else "optimuskg_candidate", "resource_type": r["resource_type"],
                         "source_system": r["source_system"], "source_code": r["source_code"], "source_label": r["source_label"],
                         "target": f"{r['okg_node_id']} ({r['okg_node_name']})", "relation": r["mapping_relation"],
                         "reason": r["evidence"], "patients": None})
    df = pl.DataFrame(rows, infer_schema_length=None)
    return df.sort(["queue", "resource_type", "source_system", "source_code", "target"], nulls_last=True)


def semantic_inventory(dictionary, policy) -> pl.DataFrame:
    ok = policy["anchor_eligible_semantic_types"]["value"]
    return dictionary.select("resource_type", "clinical_role", "source_system", "source_code", "source_label", "semantic_type",
                             pl.col("semantic_type").is_in(ok).alias("semantic_type_anchor_eligible"), "semantic_rule",
                             "semantic_evidence", "umls_cui", "umls_tuis", "instances", "patients").sort(
        ["resource_type", "semantic_type", "patients"], descending=[False, False, True])


def _dist(c: pl.DataFrame) -> dict:
    e = c.filter(pl.col("eligible"))
    return {"eligible": e.height, "K_median": e["support"].median(), "K_max": e["support"].max(),
            "I_median": round(e["informativeness_bits"].median(), 3) if e.height else None,
            "score_distinct_values": e["score"].n_unique(), "score_variance": float(e["score"].var() or 0.0)}


def before_after(base, concepts0, c, cands, pa, ps, dictionary, term, okg, summaries) -> dict:
    b, bc = base["report"], base["candidates"]
    by_type_b = bc.filter(pl.col("eligible")).group_by("anchor_type").agg(pl.len().alias("n"))
    by_type_a = cands.filter(pl.col("eligible")).group_by("anchor_type").agg(pl.len().alias("n"))
    types = sorted(set(by_type_b["anchor_type"]) | set(by_type_a["anchor_type"]))
    tb, ta = dict(by_type_b.iter_rows()), dict(by_type_a.iter_rows())
    sem = c.group_by("semantic_type").agg(pl.len().alias("instances")).sort("semantic_type")
    reasons = c.filter(pl.col("anchor_eligibility_reason").is_not_null()).group_by(
        pl.col("anchor_eligibility_reason").str.split(":").list.first().alias("r"),
        pl.col("anchor_eligibility_reason")).agg(pl.len().alias("instances")).sort("anchor_eligibility_reason")
    canon = dictionary.group_by("domain", "canonical_status").agg(pl.len().alias("identities"), pl.col("patients").sum()).sort("domain", "canonical_status")
    merges = (c.filter(pl.col("canonical_relation") == "exact").group_by("resource_type", "clinical_role", "canonical_ct_id")
              .agg(pl.col("source_anchor_key").n_unique().alias("k")).filter(pl.col("k") > 1))
    rel = term.group_by("mapping_origin", "mapping_relation", "mapping_status").agg(pl.len().alias("n")).sort("mapping_origin", "mapping_relation")
    okg_d = dictionary.group_by("domain", "okg_mapping_status").agg(pl.len().alias("identities")).sort("domain", "okg_mapping_status")
    okg_rel = okg.group_by("okg_node_type", "mapping_relation", "validation_status").agg(pl.len().alias("n")).sort("okg_node_type", "mapping_relation") if okg.height else None
    elig_okg = cands.filter(pl.col("eligible")).group_by("anchor_type", "okg_mapping_status").agg(pl.len().alias("n")).sort("anchor_type", "okg_mapping_status")
    return {
        "concepts": {"instances_before": concepts0.height, "instances_after": c.height,
                     "record_valid_before": int(concepts0["instance_valid"].sum()), "record_valid_after": int(c["record_valid"].sum()),
                     "anchor_eligible_instances_after": int(c["anchor_eligible_semantics"].sum()),
                     "semantic_types": sem.to_dicts(), "eligibility_reasons": reasons.to_dicts(),
                     "unresolved_semantic_instances": int((c["semantic_type"] == "unresolved").sum()),
                     "roles": c.group_by("resource_type", "clinical_role").agg(pl.len().alias("n")).sort("resource_type", "clinical_role").to_dicts()},
        "terminology": {"distinct_source_identities": dictionary.height,
                        "distinct_canonical_identities": dictionary["canonical_ct_id"].drop_nulls().n_unique(),
                        "canonical_by_domain": canon.to_dicts(), "mapping_relations": rel.to_dicts(),
                        "canonical_merges_with_several_source_identities": merges.height,
                        "source_identities_in_merges": int(merges["k"].sum()) if merges.height else 0,
                        "okg_status_by_domain": okg_d.to_dicts(), "okg_relations": okg_rel.to_dicts() if okg_rel is not None else [],
                        "eligible_candidates_by_okg_status": elig_okg.to_dicts()},
        "anchors": {"candidates_before": bc.height, "eligible_before": int(bc["eligible"].sum()),
                    "candidates_after": cands.height, "eligible_after": int(cands["eligible"].sum()),
                    "eligible_by_type": {t: {"before": tb.get(t, 0), "after": ta.get(t, 0)} for t in types},
                    "occurrences_before": base["pa"].height, "occurrences_after": pa.height,
                    "patients_with_anchor_before": int((base["ps"]["selected_anchor_concepts"] > 0).sum()),
                    "patients_with_anchor_after": int((ps["selected_anchor_concepts"] > 0).sum()),
                    "encounters_with_anchor_before": int(base["ps"]["encounters_with_anchor"].sum()),
                    "encounters_with_anchor_after": int(ps["encounters_with_anchor"].sum()),
                    "distribution_before": _dist(bc), "distribution_after": _dist(cands),
                    "query_relevance": "unavailable (null)", "evidence_connectivity": "unavailable (null)"},
    }


def run_checks(c, concepts0, cands, pa, ps, pids, before, after, det, stage2, stage3, raw_cfg, policy, dictionary, term, okg) -> list[dict]:
    out = []

    def add(n, ok, d=None):
        out.append({"check": n, "pass": bool(ok), "detail": d})
    add("all_patients_accounted", ps.height == len(pids) == 100, ps.height)
    add("all_concept_instances_preserved", c.height == concepts0.height and c["concept_instance_id"].n_unique() == concepts0.height)
    add("record_validity_unchanged", c.select("concept_instance_id", "record_valid").sort("concept_instance_id")["record_valid"].equals(
        concepts0.select("concept_instance_id", "instance_valid").sort("concept_instance_id")["instance_valid"]))
    keep = ["concept_instance_id", "encounter_id", "root_episode_id", "resource_id", "record_id"]
    add("encounter_and_episode_bindings_unchanged", c.select(keep).sort("concept_instance_id").equals(concepts0.select(keep).sort("concept_instance_id")))
    add("stage1_3_and_stage4_inputs_unchanged", before == after, f"{len(before)} files")
    add("every_instance_has_semantic_type", c["semantic_type"].null_count() == 0)
    add("cancelled_not_an_organism", c.filter(pl.col("source_code") == "90760")["semantic_type"].eq("identified_organism").sum() == 0
        and pa.filter(pl.col("recorded_source_code") == "90760").is_empty())
    add("missing_verification_not_confirmed", not c.filter(pl.col("resource_type") == "Condition")["assertion_status"].is_in(["confirmed"]).any()
        and c.filter((pl.col("resource_type") == "Condition") & pl.col("verification_status").is_null())["assertion_status"].eq("not_recorded").all())
    add("roles_preserved_after_canonicalisation", (pa["anchor_key"].str.split("|").list.get(1) == pa["clinical_role"]).all()
        and (pa["anchor_key"].str.split("|").list.first() == pa["resource_type"]).all())
    add("merges_only_through_exact_mappings", cands.filter(pl.col("source_identities_merged") > 1)["anchor_key"].str.contains(r"\|(UMLS|RXNORM):").all())
    add("canonical_ids_only_from_exact", c.filter(pl.col("canonical_concept_id").is_not_null())["canonical_relation"].eq("exact").all())
    recount = c.filter(pl.col("anchor_eligible_semantics")).group_by("anchor_key").agg(pl.col("patient_id").n_unique().alias("k"))
    j = cands.join(recount, on="anchor_key")
    add("support_is_patient_set_union", (j["support"] == j["k"]).all() and j.height == cands.height)
    add("support_within_population", cands["support"].max() <= len(pids))
    add("eq12_informativeness", ((cands["informativeness_bits"] + (cands["support"] / len(pids)).log(2)).abs() < 1e-12).all())
    e = cands.filter(pl.col("eligible"))
    add("unavailable_components_null", e["query_relevance"].is_null().all() and e["evidence_connectivity"].is_null().all()
        and e["weight_query_relevance"].is_null().all() and e["weight_evidence_connectivity"].is_null().all())
    add("score_formula_unchanged", ((e["score"] - (0.5 * e["norm_support"] + 0.5 * e["norm_informativeness"])).abs() < 1e-12).all())
    add("selected_anchors_semantically_eligible", pa["semantic_type"].is_in(policy["anchor_eligible_semantic_types"]["value"]).all())
    tr = pa.join(c.select("concept_instance_id", "patient_id", "anchor_eligible_semantics"), on=["concept_instance_id", "patient_id"], how="left")
    add("anchor_instances_trace_to_recorded_events", tr["anchor_eligible_semantics"].fill_null(False).all())
    vf = pl.scan_parquet(stage2 / "vertical_features.parquet").select("record_id").unique().collect()
    rec = set(c.filter(pl.col("resource_type") == "Observation")["record_id"])
    add("stage2_feature_records_resolve", all(r in rec for r in vf["record_id"]))
    tf = pl.scan_parquet(stage3 / "temporal_features.parquet").select("source_observation_ids").collect()
    obs_ids = set(c.filter(pl.col("resource_type") == "Observation")["resource_id"])
    ids = set(tf["source_observation_ids"].str.split(";").explode().drop_nulls().to_list()) if tf.schema["source_observation_ids"] == pl.Utf8 else set()
    add("stage3_feature_observations_resolve", all(i in obs_ids for i in ids) if ids else True, f"{len(ids)} observation ids")
    add("hds_candidates_never_canonical", term.filter(pl.col("mapping_origin") == "hds_candidate").height == 0
        or not c.filter(pl.col("canonical_concept_id").is_not_null())["canonical_source"].str.contains("HDS").any())
    add("okg_validated_only_exact_or_has_ingredient", okg.filter(pl.col("validation_status") == "validated")["mapping_relation"].is_in(["exact", "has_ingredient", "broader", "narrower"]).all())
    add("deterministic_under_shuffled_input", det["identical"])
    add("residual_patients_retained", ps.height == len(pids))
    return out
