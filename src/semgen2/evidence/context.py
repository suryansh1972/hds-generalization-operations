"""Context-conditioned candidate discovery (corrected Stage 5, increment 1).

A candidate is a distinct pair of clinically eligible items recorded for the same patient inside one compatible
context. Items are recorded clinical concepts (eligible anchors, by anchor key) and native KBTA feature identities
(observable | abstraction type | value). The context is the root episode of an explicitly resolved Encounter.partOf
hierarchy (Stage 1 ``encounters.root_id``); the original encounter of every instance is kept. Instances without an
encounter take part only in the patient-level count. Nothing here creates a patient graph node or edge: rows reference
existing ``concept_instance_id`` / ``temporal_occurrence_id`` values and never copy clinical content.
"""
from __future__ import annotations

import polars as pl

CONDITION_TYPES = ("disease_or_condition", "clinical_finding")


def item_kind(resource_type: str, semantic_type: str | None) -> str:
    if resource_type == "Condition":
        return "condition"
    if resource_type == "MedicationRequest":
        return "medication_request"
    if resource_type == "MedicationAdministration":
        return "medication_administration"
    if resource_type == "MedicationDispense":
        return "medication_dispense"
    if resource_type == "MedicationStatement":
        return "medication_statement"
    if resource_type == "Procedure":
        return "procedure"
    if resource_type == "Observation" and semantic_type == "identified_organism":
        return "organism"
    return "other"


def recorded_items(ci: pl.DataFrame, eligible_keys: set[str]) -> pl.DataFrame:
    """One row per valid, anchor-eligible recorded instance whose anchor key is an eligible anchor."""
    x = ci.filter(pl.col("instance_valid") & pl.col("anchor_key").is_in(list(eligible_keys)))
    x = x.with_columns(pl.struct("resource_type", "semantic_type").map_elements(
        lambda s: item_kind(s["resource_type"], s["semantic_type"]), return_dtype=pl.Utf8).alias("item_kind"))
    return x.select("patient_id", pl.col("anchor_key").alias("item_key"), "item_kind", "encounter_id", "root_episode_id",
                    pl.col("concept_instance_id").alias("source_instance_id"), pl.lit("recorded_concept").alias("item_source"))


def kbta_items(tf: pl.DataFrame, policy: dict) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Native KBTA feature identities. Returns (items, exclusion counts). The identity is the existing observable key,
    abstraction type and value (Stage 3 ``temporal_feature_id`` = observable_key::type::value, prefixed ``KBTA::``);
    no phenotype is attached."""
    types = policy["abstraction_types"]
    abn = set(policy["abnormal_states"])
    t = tf.with_columns(pl.col("abstraction_type").is_in(list(types)).alias("_type_ok"))
    state_types = set(policy["state_abstractions_require_abnormal"])
    trans = pl.col("abstraction_value").str.split(" -> ")
    abnormal = (pl.when(pl.col("abstraction_type").is_in(list(state_types))).then(pl.col("abstraction_value").is_in(list(abn)))
                .when(pl.col("abstraction_type") == "observed_normative_transition").then(trans.list.eval(pl.element().is_in(list(abn))).list.any())
                .otherwise(pl.lit(True)))
    t = t.with_columns(abnormal.alias("_abn"))
    reason = (pl.when(pl.col("classification_status") != "definitive").then(pl.lit("classification_not_definitive"))
              .when(~pl.col("_type_ok")).then(pl.lit("abstraction_type_not_in_policy"))
              .when(~pl.col("_abn")).then(pl.lit("normal_state_only"))
              .when(pl.col("encounter_id").is_null()).then(pl.lit("no_encounter")))
    t = t.with_columns(reason.alias("exclusion_reason"))
    excl = t.group_by("exclusion_reason").agg(pl.len().alias("occurrences"), pl.col("temporal_feature_id").n_unique().alias("features")).sort("exclusion_reason")
    ok = t.filter(pl.col("exclusion_reason").is_null())
    items = ok.select("patient_id", pl.concat_str([pl.lit("KBTA::"), pl.col("temporal_feature_id")]).alias("item_key"),
                      pl.lit("kbta_feature").alias("item_kind"), "encounter_id", pl.col("episode_id").alias("root_episode_id"),
                      pl.col("temporal_occurrence_id").alias("source_instance_id"), pl.lit("kbta_feature").alias("item_source"))
    return items, excl


def kind_pair_ok(k1: str, k2: str, allowed: set[tuple[str, str]]) -> bool:
    return (k1, k2) in allowed or (k2, k1) in allowed


def co_recorded(items: pl.DataFrame, allowed_kind_pairs: list[list[str]], self_equivalent: dict[str, str] | None = None) -> pl.DataFrame:
    """Distinct (a, b) item pairs (a < b) co-recorded in one root episode of one patient, with bindings.

    Returns one row per (a, b, patient, root episode): ``encounters_both`` lists the original encounters that record
    both items. ``self_equivalent`` maps an item to an equivalence class (canonical identity); pairs inside one class
    are dropped as self-comparisons."""
    allowed = {tuple(p) for p in allowed_kind_pairs}
    ep = items.filter(pl.col("root_episode_id").is_not_null()).select("patient_id", "root_episode_id", "encounter_id", "item_key", "item_kind").unique()
    per_ep = ep.group_by("patient_id", "root_episode_id", "item_key", "item_kind").agg(pl.col("encounter_id").unique().sort().alias("encs"))
    out = []
    kinds = sorted(set(per_ep["item_kind"]))
    for i, k1 in enumerate(kinds):
        for k2 in kinds[i:]:
            if not kind_pair_ok(k1, k2, allowed):
                continue
            a = per_ep.filter(pl.col("item_kind") == k1).rename({"item_key": "a", "item_kind": "a_kind", "encs": "a_encs"})
            b = per_ep.filter(pl.col("item_kind") == k2).rename({"item_key": "b", "item_kind": "b_kind", "encs": "b_encs"})
            j = a.join(b, on=["patient_id", "root_episode_id"])
            j = j.filter(pl.col("a") < pl.col("b")) if k1 == k2 else j
            # canonical order a < b regardless of kind
            j = j.with_columns(
                pl.when(pl.col("a") < pl.col("b")).then(pl.col("a")).otherwise(pl.col("b")).alias("x"),
                pl.when(pl.col("a") < pl.col("b")).then(pl.col("b")).otherwise(pl.col("a")).alias("y"),
                pl.when(pl.col("a") < pl.col("b")).then(pl.col("a_kind")).otherwise(pl.col("b_kind")).alias("x_kind"),
                pl.when(pl.col("a") < pl.col("b")).then(pl.col("b_kind")).otherwise(pl.col("a_kind")).alias("y_kind"),
                pl.col("a_encs").list.set_intersection(pl.col("b_encs")).alias("encounters_both"))
            out.append(j.select(pl.col("x").alias("a"), pl.col("y").alias("b"), pl.col("x_kind").alias("a_kind"), pl.col("y_kind").alias("b_kind"),
                                "patient_id", "root_episode_id", "encounters_both"))
    if not out:
        return pl.DataFrame(schema={"a": pl.Utf8, "b": pl.Utf8, "a_kind": pl.Utf8, "b_kind": pl.Utf8, "patient_id": pl.Utf8,
                                    "root_episode_id": pl.Utf8, "encounters_both": pl.List(pl.Utf8)})
    occ = pl.concat(out)
    if self_equivalent:
        eq = pl.DataFrame({"k": list(self_equivalent), "cls": list(self_equivalent.values())})
        occ = (occ.join(eq.rename({"k": "a", "cls": "_ca"}), on="a", how="left").join(eq.rename({"k": "b", "cls": "_cb"}), on="b", how="left")
               .filter(pl.col("_ca").is_null() | pl.col("_cb").is_null() | (pl.col("_ca") != pl.col("_cb"))).drop("_ca", "_cb"))
    return occ


def candidate_summary(occ: pl.DataFrame) -> pl.DataFrame:
    """Vocabulary-level candidate pairs with distinct patient / root-episode / original-encounter support."""
    return occ.group_by("a", "b", "a_kind", "b_kind").agg(
        pl.col("patient_id").n_unique().alias("patients_root_episode"),
        pl.col("root_episode_id").n_unique().alias("root_episodes"),
        pl.col("encounters_both").list.len().gt(0).sum().alias("root_episodes_with_same_encounter"),
        pl.col("patient_id").filter(pl.col("encounters_both").list.len() > 0).n_unique().alias("patients_same_encounter"),
        pl.col("encounters_both").list.explode(keep_nulls=False, empty_as_null=False).n_unique().alias("encounters_same")).sort("a", "b")


def patient_level_pairs(items: pl.DataFrame, pairs: pl.DataFrame) -> pl.DataFrame:
    """For given vocabulary pairs (a, b): distinct patients recording both anywhere (encounterless instances included)."""
    pi = items.select("patient_id", "item_key").unique()
    j = pairs.select("a", "b").join(pi.rename({"item_key": "a"}), on="a").join(pi.rename({"item_key": "b"}), on=["b", "patient_id"])
    return j.group_by("a", "b").agg(pl.col("patient_id").n_unique().alias("patients_any_context"))
