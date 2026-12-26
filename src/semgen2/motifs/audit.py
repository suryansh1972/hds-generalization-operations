"""Stage 6 increment audits: 6.1 candidate generation and FHIR paths, 6.2 decision examples, 6.3 expansion traces,
review sample. Read-only over the run results."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict

import polars as pl


def audit_61(eps: dict, graph: dict, pa: pl.DataFrame, stage5f, budgets: dict) -> dict:
    nodes = graph["nodes"]
    bound = pa.filter(pl.col("concept_instance_id").is_in(list(nodes)))
    st = Counter()
    for r in pa.iter_rows(named=True):
        n = nodes.get(r["concept_instance_id"])
        st["unbound_no_instance" if n is None else "bound_no_episode" if n["root"] is None else "bound_in_episode"] += 1
    by_kind, per_ep, per_pat = Counter(), [], defaultdict(int)
    for (p, root), ep in eps.items():
        k = sum(len(v) for v in ep.by_role.values())
        per_ep.append(len(ep.by_role))
        per_pat[p] += len(ep.by_role)
        for role, lst in ep.by_role.items():
            by_kind[lst[0]["kind"]] += 1
    # path validity over every instance pair class represented by Stage 5 contextual bindings
    cpb = pl.read_parquet(stage5f / "context_pair_bindings.parquet").filter(pl.col("a_kind").ne("kbta_feature") & pl.col("b_kind").ne("kbta_feature"))
    lens, missing, outside, ex_missing = Counter(), 0, 0, []
    for a, b, p, root in cpb.select("a", "b", "patient_id", "root_episode_id").iter_rows():
        ep = eps.get((p, root))
        if ep is None or a not in ep.by_role or b not in ep.by_role:
            missing += 1
            if len(ex_missing) < 5:
                ex_missing.append({"a": a, "b": b, "patient": p, "root": root, "why": "role has no valid eligible instance in episode"})
            continue
        best = min((len(ep.path(x, y)) for x in ep.by_role[a][:20] for y in ep.by_role[b][:20] if ep.path(x, y) is not None), default=None)
        if best is None:
            missing += 1
            if len(ex_missing) < 5:
                ex_missing.append({"a": a, "b": b, "patient": p, "root": root, "why": "no recorded path"})
            continue
        lens[best] += 1
        if best > budgets["max_radius"]:
            outside += 1
    return {"selected_occurrences": pa.height, "anchor_binding": dict(st), "bound_fraction": bound.height / pa.height,
            "candidate_roles_by_kind": dict(by_kind), "roles_per_episode": _dist(per_ep), "roles_per_patient": _dist(list(per_pat.values())),
            "root_episodes": len(eps), "patients_with_episode_graph": len(per_pat),
            "stage5_contextual_concept_pairs": cpb.height, "stage5_pairs_shortest_fhir_path_length": dict(sorted(lens.items())),
            "stage5_pairs_without_fhir_path": missing, "stage5_pairs_beyond_radius": outside, "examples_without_path": ex_missing,
            "cross_episode_request_references_excluded": len(graph["cross_episode_request_refs"]),
            "cross_episode_request_examples": graph["cross_episode_request_refs"][:5]}


def _dist(xs):
    xs = sorted(xs)
    return {"n": len(xs), "min": xs[0], "median": xs[len(xs) // 2], "max": xs[-1], "mean": round(sum(xs) / len(xs), 2)} if xs else None


def examples_61(eps: dict, pa: pl.DataFrame, nodes: dict, anchor_info: dict) -> list[dict]:
    """One seed per requested type, chosen deterministically (smallest patient id), with its reachable candidate roles and
    the actual FHIR path to the nearest instance of each."""
    want = [("condition anchor", lambda r: r["resource_type"] == "Condition" and r["occurrence_evidence_status"].startswith("contextually_supported_kg")),
            ("medication administration anchor", lambda r: r["resource_type"] == "MedicationAdministration" and r["occurrence_evidence_status"].startswith("contextually_supported_kg")),
            ("medication request anchor", lambda r: r["resource_type"] == "MedicationRequest" and r["occurrence_evidence_status"].startswith("contextually_supported_kg")),
            ("procedure / empirical-provisional anchor", lambda r: r["occurrence_evidence_status"] == "contextually_supported_empirical_provisional"),
            ("unresolved anchor", lambda r: r["occurrence_evidence_status"] == "unresolved_seed"),
            ("anchor without episode", lambda r: r["occurrence_evidence_status"] == "unresolved_seed_no_episode")]
    multi_enc = {k for k, ep in eps.items() if len({i["enc"] for lst in ep.by_role.values() for i in lst}) >= 3}
    want.append(("patient with several encounters in one episode", lambda r: (r["patient_id"], r["root_episode_id"]) in multi_enc))
    out, used = [], set()
    rows = sorted(pa.iter_rows(named=True), key=lambda r: (r["patient_id"], r["concept_instance_id"]))
    for name, f in want:
        r = next((r for r in rows if f(r) and r["patient_id"] not in used), None) or next((r for r in rows if f(r)), None)
        if r is None:
            out.append({"example": name, "found": False})
            continue
        used.add(r["patient_id"])
        n = nodes.get(r["concept_instance_id"])
        ep = eps.get((r["patient_id"], r["root_episode_id"]))
        cands = []
        if n is not None and ep is not None:
            for role in sorted(ep.by_role):
                if role == n["role"]:
                    continue
                best = min(((ep.path(n, c), c) for c in ep.by_role[role] if ep.path(n, c) is not None), key=lambda x: (len(x[0]), x[1]["id"]), default=None)
                if best:
                    cands.append({"role": role, "label": anchor_info.get(role, {}).get("label"), "instances": len(ep.by_role[role]), "path_length": len(best[0]),
                                  "path": " ; ".join(f"{s} -{p}-> {d}" for s, p, d in best[0])})
            cands.sort(key=lambda c: (c["path_length"], c["role"]))
        out.append({"example": name, "found": True, "patient_id": r["patient_id"], "seed": r["concept_instance_id"], "anchor": r["anchor_key"], "label": r["label"],
                    "stage5_status": r["occurrence_evidence_status"], "encounter": r["encounter_id"], "root_episode": r["root_episode_id"],
                    "episode_encounters": len({i["enc"] for lst in ep.by_role.values() for i in lst}) if ep else 0,
                    "reachable_candidate_roles": len(cands), "path_length_counts": dict(Counter(c["path_length"] for c in cands)), "candidates_first_8": cands[:8]})
    return out


def decision_examples(dec: pl.DataFrame, config: str) -> dict:
    d = dec.filter(pl.col("config") == config).sort("seed_key", "candidate_role")
    cases = {
        "kg_positive_accepted": (pl.col("decision") == "accepted") & (pl.col("basis") == "kg"),
        "documented_reference_accepted": (pl.col("decision") == "accepted") & (pl.col("basis") == "documented_reference"),
        "empirical_only_rejected": pl.col("reason").str.contains("empirical_only_association").fill_null(False),
        "broader_only_rejected": pl.col("reason").str.starts_with("evaluated_not_admitted:contextual_broader_only").fill_null(False),
        "missing_mapping_or_unavailable": pl.col("reason").str.starts_with("evidence_unavailable").fill_null(False)
        & pl.col("pair_detail_json").str.contains("mapping_unavailable"),
        "no_admissible_evidence": pl.col("reason").str.starts_with("evaluated_not_admitted:no_admissible_path").fill_null(False),
        "incompatible_role": pl.col("reason") == "no_compatible_comparison_role",
        "partial_coverage_accepted": (pl.col("decision") == "accepted") & (pl.col("evidence_coverage") < 1),
        "admissible_but_not_added": pl.col("decision") == "admissible_not_added",
        "kbta_annotation_only": pl.col("decision") == "kbta_annotation",
    }
    out = {}
    for k, f in cases.items():
        x = d.filter(f)
        out[k] = {"count": x.height, "example": _row(x.head(1).to_dicts()[0]) if x.height else None}
    return out


def _row(r):
    keep = ("seed_key", "decision", "step", "candidate_role", "candidate_instance", "basis", "relevance_source", "reason", "path", "pairs_eligible", "pairs_evaluated",
            "pairs_admitted", "pairs_unavailable", "pairs_incompatible", "admitted_fraction_evaluated", "evidence_coverage", "admitted_fraction_all_eligible")
    o = {k: r.get(k) for k in keep}
    o["pair_detail"] = json.loads(r["pair_detail_json"]) if r.get("pair_detail_json") else None
    o["evidence"] = json.loads(r["evidence_json"]) if r.get("evidence_json") else None
    return o


def expansion_traces(dec: pl.DataFrame, seeds: pl.DataFrame, config: str, anchor_info: dict) -> list[dict]:
    s = seeds.filter(pl.col("config") == config)
    picks = []
    for name, f in [("multi-step growth (>=3 accepted steps)", pl.col("accepted_steps") >= 3), ("stopped at max_roles", pl.col("stop") == "max_roles"),
                    ("secondary anchor used", pl.col("secondary_anchors") >= 1), ("singleton (no admissible extension)", pl.col("category") == "singleton_anchor_pattern"),
                    ("unresolved selected anchor", pl.col("category") == "unresolved_selected_anchor"), ("budget truncation", pl.col("truncated").fill_null(False))]:
        x = s.filter(f).sort("seed_key")
        if x.height == 0:
            picks.append({"trace": name, "found": False})
            continue
        sk = x["seed_key"][x.height // 2]
        acc = dec.filter((pl.col("config") == config) & (pl.col("seed_key") == sk) & (pl.col("decision") == "accepted")).sort("step")
        rej = dec.filter((pl.col("config") == config) & (pl.col("seed_key") == sk) & (pl.col("decision") == "rejected"))
        picks.append({"trace": name, "found": True, "seed_key": sk, "seed_label": anchor_info.get(x.filter(pl.col("seed_key") == sk)["seed_role"][0], {}).get("label"),
                      "seed_stage5_statuses": x.filter(pl.col("seed_key") == sk)["stage5_statuses"][0].to_list(),
                      "stop": x.filter(pl.col("seed_key") == sk)["stop"][0], "candidates_considered": x.filter(pl.col("seed_key") == sk)["candidate_roles"][0],
                      "steps": [{"step": r["step"], "role": r["candidate_role"], "label": anchor_info.get(r["candidate_role"], {}).get("label"), "basis": r["basis"],
                                 "via": r["relevance_source"], "path_length": r["path_length"], "admitted/eligible": f"{r['pairs_admitted']}/{r['pairs_eligible']}",
                                 "coverage": r["evidence_coverage"]} for r in acc.iter_rows(named=True)],
                      "rejected_by_reason": dict(Counter((r or "").split(";")[0] for r in rej["reason"]))})
    return picks


def review_sample(motifs: pl.DataFrame, occ: pl.DataFrame, config: str, per_stratum: int = 4) -> pl.DataFrame:
    """Deterministic stratified sample (hash order within stratum) for clinical review; review fields empty."""
    o = occ.filter(pl.col("config") == config).with_columns(
        stratum=pl.when(pl.col("category") != "multi_role").then(pl.col("category"))
        .when(pl.col("extension_bases").list.contains("documented_reference") & ~pl.col("extension_bases").list.contains("kg")).then(pl.lit("documented_reference_only"))
        .when(pl.col("n_roles") >= 4).then(pl.lit("kg_large_4plus"))
        .when(pl.col("n_anchor_roles") >= 2).then(pl.lit("kg_multi_anchor_2_3"))
        .otherwise(pl.lit("kg_single_anchor_2_3")),
        h=pl.col("occurrence_id").map_elements(lambda s: hashlib.sha256(s.encode()).hexdigest(), return_dtype=pl.Utf8))
    o = o.sort("stratum", "h").group_by("stratum", maintain_order=True).head(per_stratum)
    o = o.join(motifs.select("pattern_id", "role_labels", "structural_signature"), on="pattern_id", how="left")
    return o.select("stratum", "occurrence_id", "pattern_id", "patient_id", "root_episode_id", "roles", "role_labels", "structural_signature", "extension_bases",
                    "admitted_families", "group_evidence_coverage", "bindings").with_columns(
        [pl.lit(None, dtype=pl.Utf8).alias(c) for c in ("reviewer", "clinically_coherent", "members_relevant", "missing_members", "spurious_members", "comment")])
