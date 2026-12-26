"""Stage 4 run: recorded clinical concept instances -> anchor candidates -> scores -> selection -> patient bindings.

Reads the coded FHIR bundles and the Stage 1-3 run directories read-only; writes runs/stage4/. Every numerical
parameter comes from the anchor config (resources/anchor_config_v1.json).
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

from semgen2.anchors import STAGE4_VERSION
from semgen2.anchors.concepts import Config, event_instances, observations_from_stage1, references
from semgen2.anchors.scoring import (COMPONENTS, Scored, informativeness, rank_and_select,
                                     score_type, support, support_bitsets)
from semgen2.fhir.bundle import index_bundle
from semgen2.fhir.source import BundleSource
from semgen2.observations.context import resolve_encounters

CONCEPT_SCHEMA = {
    "concept_instance_id": pl.Utf8, "patient_id": pl.Utf8, "patient_resource_id": pl.Utf8, "resource_type": pl.Utf8,
    "resource_id": pl.Utf8, "component_index": pl.Int32, "record_id": pl.Utf8, "profile": pl.Utf8,
    "clinical_semantic_type": pl.Utf8, "clinical_role": pl.Utf8, "source_system": pl.Utf8, "source_code": pl.Utf8,
    "source_display": pl.Utf8, "source_identity_key": pl.Utf8, "anchor_key": pl.Utf8, "label": pl.Utf8,
    "source_codings_json": pl.Utf8, "canonical_concept_id": pl.Utf8, "canonical_label": pl.Utf8,
    "canonical_mapping_status": pl.Utf8, "mapping_relation": pl.Utf8, "hds_candidate_codings_json": pl.Utf8,
    "mapping_provenance": pl.Utf8, "mapping_version": pl.Utf8, "hds_stage1_ids_json": pl.Utf8,
    "optimuskg_candidate_ids_json": pl.Utf8, "optimuskg_mapping_status": pl.Utf8, "status": pl.Utf8,
    "clinical_status": pl.Utf8, "verification_status": pl.Utf8, "intent": pl.Utf8, "category_codes": pl.Utf8,
    "event_time_field": pl.Utf8, "event_time_raw": pl.Utf8, "event_time_utc": pl.Datetime("us", "UTC"),
    "encounter_reference_path": pl.Utf8, "encounter_id": pl.Utf8, "encounter_ref_status": pl.Utf8,
    "root_episode_id": pl.Utf8, "medication_resource_id": pl.Utf8, "request_id": pl.Utf8,
    "instance_valid": pl.Boolean, "instance_exclusion_reason": pl.Utf8, "source_member": pl.Utf8, "source_sha256": pl.Utf8,
}
REF_SCHEMA = {"patient_id": pl.Utf8, "source_type": pl.Utf8, "source_id": pl.Utf8, "path": pl.Utf8,
              "target_reference": pl.Utf8, "target_type": pl.Utf8, "target_id": pl.Utf8, "resolved": pl.Boolean,
              "allow_listed": pl.Boolean}
CONCEPT_SORT = ["patient_id", "resource_type", "resource_id", "component_index"]

EXCLUSION_REASONS = {
    "connector_type": "Patient/Encounter are structural connectors, never clinical anchors (spec 2.3, 4.1)",
    "non_event_type": "a definition or material referenced by events, not a recorded clinical event",
    "resource_type_not_enabled": "resource type outside the configured eligible types (spec 2.3 allow-list)",
    "role_not_enabled": "clinical role not enabled as an anchor role (see anchor_config eligible_roles)",
    "below_min_support": "K(a) < k_min (Eq. 11 discovery-support threshold)",
    "subject_not_bundle_patient": "the resource's subject is not the bundle's Patient",
    "no_source_identity": "no source coding: no stable namespaced identity",
    "encounter_reference_unresolved": "the recorded encounter reference does not resolve in the bundle",
    "invalid_status": "a FHIR status that voids or negates the recorded event",
    "invalid_verification_status": "Condition verificationStatus refuted / entered-in-error",
    "invalid_clinical_status": "Condition clinicalStatus configured as invalid",
    "request_intent_not_order": "MedicationRequest intent is not an order",
    "administrative_category": "Procedure.category configured as administrative (not a clinical procedure)",
}


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _frame_hash(*frames: pl.DataFrame) -> str:
    h = hashlib.sha256()
    for df in frames:
        h.update(df.write_csv().encode())
    return h.hexdigest()


def watched_inputs(stage1: Path, stage2: Path, stage3: Path) -> list[Path]:
    return sorted(p for d in (stage1, stage2, stage3) for p in d.iterdir() if p.is_file())


# ---------------------------------------------------------------- extraction

def extract(source: BundleSource, stage1: Path, cfg: Config, optimus_ids: set[str], mapping_version: str,
            patients: list[str] | None = None, log=print):
    rows, refs, types, enc_rows = [], [], Counter(), []
    pids = patients or source.patient_ids()
    for n, pid in enumerate(pids, 1):
        bundle, sha = source.load(pid)
        idx = index_bundle(pid, bundle)
        encs = resolve_encounters(idx)
        for rt, lst in idx.by_type.items():
            types[rt] += len(lst)
        for e in encs.values():
            enc_rows.append({"patient_id": pid, "encounter_id": e.encounter_id, "root_id": e.root_id,
                             "hierarchy_issue": e.hierarchy_issue})
        rows += event_instances(idx, encs, cfg, optimus_ids, source.member(pid), sha, mapping_version)
        refs += references(idx, cfg)
        if n % 25 == 0:
            log(f"  read {n}/{len(pids)} bundles")
    ev = pl.DataFrame(rows, schema=CONCEPT_SCHEMA, orient="row") if rows else pl.DataFrame(schema=CONCEPT_SCHEMA)
    obs = pl.read_parquet(stage1 / "observations.parquet")
    if patients:
        obs = obs.filter(pl.col("patient_id").is_in(patients))
    ob = observations_from_stage1(obs, cfg, optimus_ids, mapping_version)
    ob = ob.select([pl.col(c).cast(t) if c in ob.columns else pl.lit(None, t).alias(c) for c, t in CONCEPT_SCHEMA.items()])
    concepts = pl.concat([ev, ob]).sort(CONCEPT_SORT, nulls_last=True)
    ref_df = pl.DataFrame(refs, schema=REF_SCHEMA, orient="row").sort(["patient_id", "source_type", "source_id", "path", "target_reference"])
    return concepts, ref_df, dict(sorted(types.items())), pl.DataFrame(enc_rows), pids


# ---------------------------------------------------------------- anchors

def anchor_type(rt: str, role: str) -> str:
    return f"{rt}:{role}"


def build_candidates(concepts: pl.DataFrame, patients: list[str], raw_cfg: dict, k_min: int | None = None,
                     quota: dict | None = None):
    """(candidates, type summaries, concept-level exclusions). Deterministic in the order of ``concepts``' rows."""
    k_min = raw_cfg["k_min"]["value"] if k_min is None else k_min
    q = raw_cfg["type_quota"] if quota is None else quota
    types_ok = set(raw_cfg["eligible_resource_types"]["value"])
    roles_ok = set(raw_cfg["eligible_roles"]["value"])
    n = len(patients)
    pindex = {p: i for i, p in enumerate(sorted(patients))}
    valid = concepts.filter(pl.col("instance_valid"))
    grp = (valid.group_by("anchor_key").agg(
        pl.col("resource_type").first(), pl.col("clinical_role").first(), pl.col("clinical_semantic_type").first(),
        pl.col("source_system").first(), pl.col("source_code").first(), pl.col("source_identity_key").first(),
        pl.col("label").drop_nulls().mode().sort().first().alias("label"),
        pl.len().alias("instance_count"), pl.col("encounter_id").drop_nulls().n_unique().alias("encounter_count"),
        pl.col("encounter_id").is_null().sum().alias("unbound_instance_count"),
        pl.col("canonical_mapping_status").unique().sort().str.join("|").alias("canonical_mapping_status"),
        pl.col("canonical_concept_id").drop_nulls().first().alias("canonical_concept_id"),
        pl.col("hds_candidate_codings_json").drop_nulls().unique().sort().first().alias("hds_candidate_example"),
        pl.col("optimuskg_candidate_ids_json").drop_nulls().unique().sort().str.join(";").alias("optimuskg_candidate_ids"),
        pl.col("patient_id").unique().sort().alias("_patients"),
    ).sort("anchor_key"))
    cand_rows, excl = [], []
    pairs = [(a, p) for a, ps in zip(grp["anchor_key"], grp["_patients"]) for p in ps]
    bits = support_bitsets(pairs, pindex)
    for r in grp.drop("_patients").to_dicts():
        r["support"] = support(bits[r["anchor_key"]])
        r["population_frequency"] = r["support"] / n
        r["informativeness_bits"] = informativeness(r["support"], n)
        r["anchor_type"] = anchor_type(r["resource_type"], r["clinical_role"])
        if r["resource_type"] not in types_ok:
            reason = "resource_type_not_enabled"
        elif r["clinical_role"] not in roles_ok:
            reason = "role_not_enabled"
        elif r["support"] < k_min:
            reason = "below_min_support"
        else:
            reason = None
        r["eligible"] = reason is None
        r["eligibility_reason"] = reason
        if reason in ("resource_type_not_enabled", "role_not_enabled"):
            excl.append(r)
        else:
            cand_rows.append(r)
    unavailable = {"query_relevance": raw_cfg["query_workload"]["note"],
                   "evidence_connectivity": raw_cfg["evidence_connectivity"]["unavailable_reason"]}
    summaries, out = {}, []
    for t in sorted({r["anchor_type"] for r in cand_rows}):
        elig = [r for r in cand_rows if r["anchor_type"] == t and r["eligible"]]
        rest = [r for r in cand_rows if r["anchor_type"] == t and not r["eligible"]]
        scored = [Scored(r["anchor_key"], {"informativeness": r["informativeness_bits"], "support": float(r["support"]),
                                           "query_relevance": None, "evidence_connectivity": None}) for r in elig]
        summ = score_type(scored, unavailable) if scored else {"n": 0}
        for r, s in zip(elig, scored):
            r["score"] = s.score
            for c in COMPONENTS:
                r[f"norm_{c}"] = s.normalized[c]
                r[f"status_{c}"] = s.status[c]
                r[f"weight_{c}"] = s.weights[c]
        k_t = q["per_type"].get(t, q["default_k_t"])
        ranked = rank_and_select(elig, k_t, raw_cfg["tie_break"]["order"])
        for r in ranked:
            r["k_t"] = k_t
            r["selection_status"] = "selected" if r["selected"] else "not_selected_outside_quota"
            r["selection_reason"] = (("all eligible selected (k_t unbounded)" if k_t is None else
                                      f"rank {r['rank_in_type']} <= k_t {k_t}") if r["selected"] else
                                     f"rank {r['rank_in_type']} > k_t {k_t}")
        for r in rest:
            r.update(score=None, rank_in_type=None, selected=False, k_t=k_t, selection_status="excluded_below_min_support",
                     selection_reason=f"K={r['support']} < k_min={k_min}")
            for c in COMPONENTS:
                r[f"norm_{c}"], r[f"status_{c}"], r[f"weight_{c}"] = None, "not_scored", None
        summ.update(eligible=len(elig), below_min_support=len(rest), selected=sum(r["selected"] for r in ranked), k_t=k_t)
        summaries[t] = summ
        out += ranked + rest
    for r in out:
        r["query_relevance"] = None
        r["evidence_connectivity"] = None
        r["score_kind"] = "partial: support + informativeness (Q_A and C_KG unavailable)" if r["eligible"] else None
    return out, summaries, excl


CAND_COLS = ["anchor_type", "resource_type", "clinical_role", "clinical_semantic_type", "anchor_key", "label",
             "source_system", "source_code", "source_identity_key", "canonical_concept_id", "canonical_mapping_status",
             "hds_candidate_example", "optimuskg_candidate_ids", "support", "population_frequency",
             "informativeness_bits", "query_relevance", "evidence_connectivity",
             "norm_informativeness", "norm_support", "norm_query_relevance", "norm_evidence_connectivity",
             "status_informativeness", "status_support", "status_query_relevance", "status_evidence_connectivity",
             "weight_informativeness", "weight_support", "weight_query_relevance", "weight_evidence_connectivity",
             "score", "score_kind", "rank_in_type", "k_t", "eligible", "eligibility_reason", "selected",
             "selection_status", "selection_reason", "instance_count", "encounter_count", "unbound_instance_count"]


def candidates_frame(rows: list[dict]) -> pl.DataFrame:
    df = pl.DataFrame([{c: r.get(c) for c in CAND_COLS} for r in rows], infer_schema_length=None)
    f64 = ["query_relevance", "evidence_connectivity", "score", "population_frequency", "informativeness_bits"] + \
          [f"{p}_{c}" for p in ("norm", "weight") for c in COMPONENTS]
    i64 = ["support", "rank_in_type", "k_t", "instance_count", "encounter_count", "unbound_instance_count"]
    df = df.with_columns([pl.col(c).cast(pl.Float64) for c in f64] + [pl.col(c).cast(pl.Int64) for c in i64]
                         + [pl.col(c).cast(pl.Utf8) for c in ("canonical_concept_id", "eligibility_reason", "score_kind",
                                                               "hds_candidate_example", "optimuskg_candidate_ids")])
    return df.sort(["anchor_type", "rank_in_type", "anchor_key"], nulls_last=True)


def bind(concepts: pl.DataFrame, cands: pl.DataFrame) -> pl.DataFrame:
    sel = cands.filter(pl.col("selected")).select("anchor_key", "anchor_type", "score", "support",
                                                  "population_frequency", "informativeness_bits", "rank_in_type")
    pa = concepts.filter(pl.col("instance_valid")).join(sel, on="anchor_key", how="inner")
    return pa.select(
        "patient_id", "anchor_key", "anchor_type", "resource_type", "clinical_role", "clinical_semantic_type", "label",
        "source_system", "source_code", "canonical_concept_id", "canonical_mapping_status", "mapping_relation",
        "mapping_provenance", "hds_candidate_codings_json", "score", "support", "population_frequency",
        "informativeness_bits", "rank_in_type", "concept_instance_id", "resource_id", "record_id",
        "encounter_id", "root_episode_id", "encounter_ref_status", "event_time_field", "event_time_raw",
        "event_time_utc", "status", "verification_status", "source_member",
    ).sort(["patient_id", "anchor_type", "anchor_key", "concept_instance_id"])


def selection_content_hash(concepts: pl.DataFrame, patients: list[str], raw_cfg: dict) -> str:
    rows, _, _ = build_candidates(concepts, patients, raw_cfg)
    c = candidates_frame(rows)
    return _frame_hash(c, bind(concepts, c))


# ---------------------------------------------------------------- reports

def exclusions_frame(concepts, cands, type_excl, types_seen, raw_cfg) -> pl.DataFrame:
    out = []
    for rt in raw_cfg["connector_types"]["value"]:
        out.append({"level": "resource_type", "resource_type": rt, "reason": "connector_type", "instance_count": types_seen.get(rt, 0)})
    for rt in raw_cfg["non_event_types"]["value"]:
        if types_seen.get(rt):
            out.append({"level": "resource_type", "resource_type": rt, "reason": "non_event_type", "instance_count": types_seen[rt]})
    for r in type_excl + [r for r in cands.to_dicts() if r["eligibility_reason"] == "below_min_support"]:
        out.append({"level": "concept", "resource_type": r["resource_type"], "clinical_role": r["clinical_role"],
                    "anchor_key": r["anchor_key"], "label": r["label"], "reason": r["eligibility_reason"],
                    "support": r["support"], "instance_count": r["instance_count"]})
    inst = (concepts.filter(~pl.col("instance_valid"))
            .group_by("resource_type", "clinical_role", "anchor_key", "instance_exclusion_reason")
            .agg(pl.col("label").drop_nulls().first(), pl.len().alias("instance_count"),
                 pl.col("patient_id").n_unique().alias("patient_count"),
                 pl.col("concept_instance_id").sort().head(3).str.join(";").alias("example_instance_ids")))
    for r in inst.to_dicts():
        out.append({"level": "instance", "resource_type": r["resource_type"], "clinical_role": r["clinical_role"],
                    "anchor_key": r["anchor_key"], "label": r["label"], "reason": r["instance_exclusion_reason"],
                    "instance_count": r["instance_count"], "patient_count": r["patient_count"],
                    "example_instance_ids": r["example_instance_ids"]})
    df = pl.DataFrame(out, infer_schema_length=None)
    df = df.with_columns(pl.col("reason").replace_strict(EXCLUSION_REASONS, default=None).alias("reason_detail"))
    cols = ["level", "resource_type", "clinical_role", "anchor_key", "label", "reason", "reason_detail", "support",
            "instance_count", "patient_count", "example_instance_ids"]
    return df.select([c if c in df.columns else pl.lit(None).alias(c) for c in cols]).sort(
        ["level", "reason", "resource_type", "anchor_key"], nulls_last=True)


def patient_table(concepts, pa, patients, enc_df, stage2: Path, stage3: Path) -> pl.DataFrame:
    base = pl.DataFrame({"patient_id": sorted(patients)})
    enc = enc_df.group_by("patient_id").agg(pl.len().alias("encounters"))
    c = concepts.group_by("patient_id").agg(
        pl.len().alias("concept_instances"), pl.col("instance_valid").sum().alias("valid_instances"),
        pl.col("anchor_key").filter(pl.col("instance_valid")).n_unique().alias("distinct_valid_concepts"),
        *[(pl.col("resource_type") == t).sum().alias(f"n_{t}") for t in
          ("Condition", "Procedure", "MedicationRequest", "MedicationAdministration", "MedicationDispense",
           "MedicationStatement", "Observation")])
    a = pa.group_by("patient_id").agg(
        pl.col("anchor_key").n_unique().alias("selected_anchor_concepts"), pl.len().alias("anchor_occurrences"),
        pl.col("encounter_id").drop_nulls().n_unique().alias("encounters_with_anchor"),
        pl.col("encounter_id").is_null().sum().alias("unbound_anchor_occurrences"),
        *[(pl.col("resource_type") == t).sum().alias(f"anchors_{t}") for t in
          ("Condition", "Procedure", "MedicationRequest", "MedicationAdministration", "Observation")])
    vf = pl.scan_parquet(stage2 / "vertical_features.parquet").group_by("patient_id").agg(pl.len().alias("vertical_feature_occurrences")).collect()
    tf = pl.scan_parquet(stage3 / "temporal_features.parquet").group_by("patient_id").agg(pl.len().alias("temporal_feature_occurrences")).collect()
    df = base.join(enc, on="patient_id", how="left").join(c, on="patient_id", how="left").join(a, on="patient_id", how="left") \
        .join(vf, on="patient_id", how="left").join(tf, on="patient_id", how="left").fill_null(0)
    return df.with_columns((pl.col("selected_anchor_concepts") == 0).alias("residual_no_anchor"),
                           (pl.col("encounters_with_anchor") / pl.col("encounters")).round(4).alias("encounter_anchor_coverage"))


def sensitivity(concepts, patients, raw_cfg) -> dict:
    out = {"k_min": [], "k_t": []}
    for k in raw_cfg["k_min"]["sensitivity_values"]:
        rows, summ, _ = build_candidates(concepts, patients, raw_cfg, k_min=k)
        sel = {r["anchor_key"] for r in rows if r["selected"]}
        pts = concepts.filter(pl.col("instance_valid") & pl.col("anchor_key").is_in(sorted(sel)))["patient_id"].n_unique()
        out["k_min"].append({"k_min": k, "eligible_candidates": sum(r["eligible"] for r in rows),
                             "by_type": {t: s.get("eligible", 0) for t, s in summ.items()},
                             "patients_with_anchor": pts})
    for kt in raw_cfg["type_quota"]["sensitivity_values"]:
        rows, summ, _ = build_candidates(concepts, patients, raw_cfg, quota={"default_k_t": kt, "per_type": {}})
        sel = {r["anchor_key"] for r in rows if r["selected"]}
        pts = concepts.filter(pl.col("instance_valid") & pl.col("anchor_key").is_in(sorted(sel)))["patient_id"].n_unique()
        out["k_t"].append({"k_t": kt, "selected_concepts": len(sel), "patients_with_anchor": pts,
                           "note": "finite k_t is decided by the tie-break while the score is non-discriminative" if kt else None})
    enable_obs = json.loads(json.dumps(raw_cfg))
    enable_obs["eligible_roles"]["value"].append("observable_recorded")
    rows, summ, _ = build_candidates(concepts, patients, enable_obs)
    out["if_observable_recorded_enabled"] = {"eligible_candidates_added": summ.get("Observation:observable_recorded", {}).get("eligible", 0)}
    return out


def graph_report(concepts, refs, types_seen, enc_df, stage1: Path) -> dict:
    s1_enc = pl.read_parquet(stage1 / "encounters.parquet")
    by_path = (refs.group_by("source_type", "path", "target_type", "allow_listed")
               .agg(pl.len().alias("n"), pl.col("resolved").sum().alias("resolved")).sort("source_type", "path"))
    unresolved = refs.filter(~pl.col("resolved")).group_by("source_type", "path", "allow_listed").agg(pl.len().alias("n")).sort("n", descending=True)
    al = refs.filter(pl.col("allow_listed"))
    bind_ = concepts.group_by("resource_type", "encounter_ref_status").agg(pl.len().alias("n")).sort("resource_type", "encounter_ref_status")
    enc_keys = set(zip(enc_df["patient_id"], enc_df["encounter_id"]))
    bound = concepts.filter(pl.col("encounter_id").is_not_null())
    bad_bind = sum(1 for p, e in zip(bound["patient_id"], bound["encounter_id"]) if (p, e) not in enc_keys)
    return {
        "resource_counts": types_seen,
        "encounters_in_bundles": enc_df.height, "encounters_in_stage1": s1_enc.height,
        "encounter_hierarchy_issues": enc_df.filter(pl.col("hierarchy_issue").is_not_null()).height,
        "references_total": refs.height, "references_resolved": int(refs["resolved"].sum()),
        "allow_listed_edges": al.height, "allow_listed_resolved": int(al["resolved"].sum()),
        "not_allow_listed_references": refs.filter(~pl.col("allow_listed")).height,
        "unresolved_references": unresolved.to_dicts(),
        "references_by_path": by_path.to_dicts(),
        "encounter_binding_by_type": bind_.to_dicts(),
        "bound_instances_with_encounter_outside_patient": bad_bind,
        "edges_generated_by_inference": 0,
        "diagnosticreport_present": types_seen.get("DiagnosticReport", 0) > 0,
    }


def mapping_report(concepts, cands) -> dict:
    v = concepts.filter(pl.col("instance_valid"))
    inst = v.group_by("resource_type", "canonical_mapping_status").agg(pl.len().alias("n")).sort("resource_type", "canonical_mapping_status")
    kg = v.group_by("resource_type", "optimuskg_mapping_status").agg(pl.len().alias("n")).sort("resource_type", "optimuskg_mapping_status")
    el = cands.filter(pl.col("eligible"))
    kg_c = el.group_by("anchor_type").agg(pl.len().alias("eligible"),
                                          (pl.col("optimuskg_candidate_ids").fill_null("") != "").sum().alias("with_hds_kg_candidate")).sort("anchor_type")
    # support fragmentation: one HDS candidate code shared by several source identities of the same type and role
    frag = (v.filter(pl.col("hds_candidate_codings_json").is_not_null())
            .group_by("resource_type", "clinical_role", "hds_candidate_codings_json")
            .agg(pl.col("anchor_key").n_unique().alias("identities"))
            .filter(pl.col("identities") > 1).group_by("resource_type", "clinical_role")
            .agg(pl.len().alias("hds_codes_spanning_several_identities"), pl.col("identities").sum().alias("identities_involved"))
            .sort("resource_type"))
    return {"canonical_by_type": inst.to_dicts(), "optimuskg_by_type": kg.to_dicts(),
            "eligible_candidates_with_hds_optimuskg_candidate": kg_c.to_dicts(),
            "exact_canonical_ids_assigned": int(concepts["canonical_concept_id"].is_not_null().sum()),
            "potential_support_fragmentation": frag.to_dicts()}


def reconciliation(stage1: Path, stage2: Path, stage3: Path, concepts, patients, enc_df) -> dict:
    obs = pl.scan_parquet(stage1 / "observations.parquet")
    act = {
        "patients": len(patients), "encounters": enc_df.height,
        "observation_resources": obs.filter(pl.col("record_kind") == "observation").select(pl.len()).collect().item(),
        "observation_records": obs.select(pl.len()).collect().item(),
        "numerical_records": pl.scan_parquet(stage2 / "measurement_buckets.parquet").select(pl.len()).collect().item(),
        "observation_series": pl.scan_parquet(stage1 / "observation_series.parquet").select(pl.col("series_id").n_unique()).collect().item(),
        "vertical_feature_occurrences": pl.scan_parquet(stage2 / "vertical_features.parquet").select(pl.len()).collect().item(),
        "temporal_feature_occurrences": pl.scan_parquet(stage3 / "temporal_features.parquet").select(pl.len()).collect().item(),
        "descriptive_slopes": pl.scan_parquet(stage3 / "series_evaluation.parquet").filter(pl.col("slope_per_day").is_not_null()).select(pl.len()).collect().item(),
    }
    exp = {"patients": 100, "encounters": 637, "observation_resources": 813540, "observation_records": 816060,
           "numerical_records": 368827, "observation_series": 36506, "vertical_feature_occurrences": 123363,
           "temporal_feature_occurrences": 61214, "descriptive_slopes": 17247}
    return {"actual": act, "expected_from_prompt": exp, "all_match": all(act[k] == exp[k] for k in exp),
            "observation_concept_instances": concepts.filter(pl.col("resource_type") == "Observation").height}


def run_checks(concepts, cands, pa, ps, refs, patients, raw_cfg, stage2, stage3, before, after, det, recon) -> list[dict]:
    n = len(patients)
    el = cands.filter(pl.col("eligible"))
    sel = cands.filter(pl.col("selected"))
    k_min = raw_cfg["k_min"]["value"]
    checks = []

    def add(name, ok, detail=None):
        checks.append({"check": name, "pass": bool(ok), "detail": detail})
    add("all_input_patients_accounted", ps.height == n and set(ps["patient_id"]) == set(patients), f"{ps.height}/{n}")
    add("stage1_3_artifacts_unchanged", before == after, f"{len(before)} files hashed before and after")
    add("support_within_population", cands.filter((pl.col("support") < 1) | (pl.col("support") > n)).is_empty())
    recount = concepts.filter(pl.col("instance_valid")).group_by("anchor_key").agg(pl.col("patient_id").n_unique().alias("k"))
    j = cands.join(recount, on="anchor_key")
    add("bitset_support_equals_distinct_patients", (j["support"] == j["k"]).all() and j.height == cands.height)
    pk = pa.group_by("anchor_key").agg(pl.col("patient_id").n_unique().alias("k"), pl.col("support").first())
    add("bound_patients_equal_support_no_duplicate_support", (pk["k"] == pk["support"]).all())
    exp_i = el.with_columns((-(pl.col("support") / n).log(2)).alias("e"))
    add("eq12_informativeness_exact", ((exp_i["informativeness_bits"] - exp_i["e"]).abs() < 1e-12).all())
    add("eligible_meet_k_min", (el["support"] >= k_min).all()
        and (cands.filter(~pl.col("eligible"))["support"] < k_min).all())
    normc = [f"norm_{c}" for c in COMPONENTS]
    rng = all(((el[c].drop_nulls() >= 0) & (el[c].drop_nulls() <= 1)).all() for c in normc + ["score"])
    add("scores_and_components_in_unit_interval", rng)
    wsum = el.select(sum(pl.col(f"weight_{c}").fill_null(0) for c in COMPONENTS).alias("w"), "score")
    add("weights_sum_to_one_over_available", ((wsum.filter(pl.col("score").is_not_null())["w"] - 1).abs() < 1e-12).all())
    add("unavailable_components_never_zero", el["query_relevance"].is_null().all() and el["evidence_connectivity"].is_null().all()
        and el["norm_query_relevance"].is_null().all() and el["norm_evidence_connectivity"].is_null().all()
        and el["weight_query_relevance"].is_null().all() and el["weight_evidence_connectivity"].is_null().all())
    add("selected_anchors_eligible", sel["eligible"].all())
    add("no_connector_anchor", not set(sel["resource_type"]) & set(raw_cfg["connector_types"]["value"]))
    add("selected_types_and_roles_enabled", set(sel["resource_type"]) <= set(raw_cfg["eligible_resource_types"]["value"])
        and set(sel["clinical_role"]) <= set(raw_cfg["eligible_roles"]["value"]))
    tr = pa.join(concepts.select("concept_instance_id", "patient_id", "anchor_key", "instance_valid"),
                 on=["concept_instance_id", "patient_id", "anchor_key"], how="left")
    add("bound_anchors_are_recorded_valid_instances", tr["instance_valid"].fill_null(False).all())
    add("no_anchor_from_observation_abstraction", pa.filter(pl.col("resource_type") == "Observation")["clinical_role"].is_in(raw_cfg["eligible_roles"]["value"]).all()
        and not pa["anchor_key"].str.contains("::").any())
    add("no_unverified_mapping_promoted_to_canonical", concepts["canonical_concept_id"].is_null().all()
        and concepts.filter(pl.col("canonical_mapping_status").str.starts_with("unresolved"))["canonical_concept_id"].is_null().all())
    add("encounter_binding_preserved", pa.join(concepts.select("concept_instance_id", pl.col("encounter_id").alias("e2")), on="concept_instance_id")
        .filter(pl.col("encounter_id").fill_null("") != pl.col("e2").fill_null("")).is_empty())
    vf = pl.scan_parquet(stage2 / "vertical_features.parquet").select("record_id").unique().collect()
    rec = set(concepts.filter(pl.col("resource_type") == "Observation")["record_id"])
    add("vertical_features_traceable_to_concept_instances", all(r in rec for r in vf["record_id"]))
    add("observation_instances_equal_stage1_records", recon["observation_concept_instances"] == recon["actual"]["observation_records"])
    add("no_edges_created_by_inference", refs.filter(pl.col("target_reference").is_null()).is_empty(), "every edge row is a recorded reference")
    add("deterministic_under_shuffled_input", det["identical"], det)
    add("residual_patients_retained", ps.filter(pl.col("residual_no_anchor")).height + ps.filter(~pl.col("residual_no_anchor")).height == n)
    return checks


# ---------------------------------------------------------------- run

def run_stage4(source: BundleSource, stage1: Path, stage2: Path, stage3: Path, out_dir: Path, raw_cfg: dict,
               cfg_sha: str, optimus_nodes: Path | None, patients: list[str] | None = None, log=print) -> dict:
    t0 = time.time()
    cfg = Config.from_json(raw_cfg)
    watched = watched_inputs(stage1, stage2, stage3)
    before = {str(p): _sha(p) for p in watched}
    integrity = source.verify_checksums() if patients is None else {"skipped": "patient subset"}
    mapping_version = f"{source.name}#SHA256SUMS:{integrity.get('sha256sums_sha256', 'n/a')}"
    optimus_ids: set[str] = set()
    kg_info = {"path": str(optimus_nodes) if optimus_nodes else None}
    if optimus_nodes and optimus_nodes.is_file():
        optimus_ids = set(pl.read_parquet(optimus_nodes, columns=["id"])["id"].to_list())
        kg_info.update(nodes=len(optimus_ids), sha256=_sha(optimus_nodes))
    log("extracting clinical concept instances and references ...")
    concepts, refs, types_seen, enc_df, pids = extract(source, stage1, cfg, optimus_ids, mapping_version, patients, log)
    log(f"  {concepts.height:,} concept instances, {refs.height:,} references")
    rows, summaries, type_excl = build_candidates(concepts, pids, raw_cfg)
    cands = candidates_frame(rows)
    pa = bind(concepts, cands)
    det = {"content_hash_run1": _frame_hash(cands, pa),
           "content_hash_run2_shuffled_input": selection_content_hash(concepts.sample(fraction=1.0, shuffle=True, seed=20261226), pids, raw_cfg)}
    det["identical"] = det["content_hash_run1"] == det["content_hash_run2_shuffled_input"]
    ps = patient_table(concepts, pa, pids, enc_df, stage2, stage3)
    excl = exclusions_frame(concepts, cands, type_excl, types_seen, raw_cfg)
    log("sensitivity ...")
    sens = sensitivity(concepts, pids, raw_cfg)
    recon = reconciliation(stage1, stage2, stage3, concepts, pids, enc_df)
    graph = graph_report(concepts, refs, types_seen, enc_df, stage1)
    mapping = mapping_report(concepts, cands)
    after = {str(p): _sha(p) for p in watched}
    checks = run_checks(concepts, cands, pa, ps, refs, pids, raw_cfg, stage2, stage3, before, after, det, recon)

    out_dir.mkdir(parents=True, exist_ok=True)
    concepts.write_parquet(out_dir / "clinical_concepts.parquet")
    refs.write_parquet(out_dir / "fhir_references.parquet")
    cands.write_parquet(out_dir / "anchor_candidates.parquet")
    pa.write_parquet(out_dir / "patient_anchors.parquet")
    inv = cands.filter(pl.col("eligible")).select(
        "anchor_type", "rank_in_type", "label", "clinical_role", "source_system", "source_code", "canonical_concept_id",
        "canonical_mapping_status", "support", pl.col("population_frequency").round(4), pl.col("informativeness_bits").round(4),
        "query_relevance", "evidence_connectivity", pl.col("norm_support").round(4), pl.col("norm_informativeness").round(4),
        "score", "selected", "selection_reason", "instance_count", "encounter_count", "anchor_key")
    inv.write_csv(out_dir / "anchor_inventory.csv")
    excl.write_csv(out_dir / "anchor_exclusions.csv")
    ps.write_csv(out_dir / "patient_summary.csv")
    config_out = {"stage": STAGE4_VERSION, "config": raw_cfg, "config_sha256": cfg_sha,
                  "cohort": {"N": len(pids), "context_id": raw_cfg["context"]["context_id"]},
                  "inputs": {"coded_build": source.name, "coded_integrity": integrity, "mapping_version": mapping_version,
                             "optimuskg_nodes": kg_info, "stage_artifact_sha256": before}}
    (out_dir / "anchor_config.json").write_text(json.dumps(config_out, indent=2, default=str))
    report = build_report(concepts, cands, pa, ps, excl, summaries, sens, recon, graph, mapping, checks, det,
                          types_seen, pids, raw_cfg, round(time.time() - t0, 1))
    (out_dir / "validation_report.json").write_text(json.dumps(report, indent=2, default=str))
    log(f"done in {report['run']['seconds']}s; checks {sum(c['pass'] for c in checks)}/{len(checks)} pass")
    return report


def build_report(concepts, cands, pa, ps, excl, summaries, sens, recon, graph, mapping, checks, det, types_seen,
                 pids, raw_cfg, seconds) -> dict:
    el = cands.filter(pl.col("eligible"))
    by_type = concepts.group_by("resource_type").agg(
        pl.len().alias("instances"), pl.col("instance_valid").sum().alias("valid"),
        (~pl.col("instance_valid")).sum().alias("invalid"),
        pl.col("anchor_key").n_unique().alias("distinct_identities")).sort("resource_type")
    inv_reasons = concepts.filter(~pl.col("instance_valid")).group_by("resource_type", "instance_exclusion_reason").agg(pl.len().alias("n")).sort("resource_type")
    roles = concepts.group_by("resource_type", "clinical_role").agg(
        pl.len().alias("instances"), pl.col("anchor_key").n_unique().alias("identities"),
        pl.col("patient_id").n_unique().alias("patients")).sort("resource_type", "clinical_role")
    dist = el.group_by("anchor_type").agg(
        pl.len().alias("eligible"), pl.col("support").min().alias("K_min"), pl.col("support").median().alias("K_median"),
        pl.col("support").max().alias("K_max"), pl.col("informativeness_bits").min().round(3).alias("I_min"),
        pl.col("informativeness_bits").median().round(3).alias("I_median"), pl.col("informativeness_bits").max().round(3).alias("I_max"),
        pl.col("selected").sum().alias("selected")).sort("anchor_type")
    excl_c = excl.group_by("level", "reason").agg(pl.len().alias("rows"), pl.col("instance_count").sum().alias("instances")).sort("level", "reason")
    return {
        "run": {"stage": STAGE4_VERSION, "run_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "seconds": seconds,
                "patients": len(pids)},
        "reconciliation": recon, "graph": graph, "mapping": mapping,
        "concepts": {"by_type": by_type.to_dicts(), "by_role": roles.to_dicts(), "invalid_reasons": inv_reasons.to_dicts()},
        "candidates": {"total_identities_in_enabled_roles": cands.height, "eligible": el.height,
                       "below_min_support": cands.filter(pl.col("eligibility_reason") == "below_min_support").height,
                       "distribution_by_type": dist.to_dicts(), "type_summaries": summaries},
        "components": {"support": "available", "informativeness": "available",
                       "query_relevance": "unavailable: " + raw_cfg["query_workload"]["note"],
                       "evidence_connectivity": "unavailable: " + raw_cfg["evidence_connectivity"]["unavailable_reason"],
                       "score_kind": "partial (support + informativeness); not evidence-guided"},
        "selection": {"selected_concepts": int(cands["selected"].sum()), "anchor_occurrences": pa.height,
                      "patients_with_anchor": int((~ps["residual_no_anchor"]).sum()),
                      "patients_without_anchor": ps.filter(pl.col("residual_no_anchor"))["patient_id"].to_list(),
                      "selected_by_type": cands.filter(pl.col("selected")).group_by("anchor_type").agg(pl.len().alias("n")).sort("anchor_type").to_dicts()},
        "exclusions": excl_c.to_dicts(), "sensitivity": sens, "determinism": det, "checks": checks,
        "all_checks_pass": all(c["pass"] for c in checks), "resource_counts": types_seen,
    }
