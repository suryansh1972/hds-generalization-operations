"""Built-in SemGen 2.0 stages. Each wraps an existing stage entry point unchanged; data locations come from ``.env``."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from semgen2.pipeline.stage import Stage, StageContext
from semgen2.settings import REPO_ROOT, data_path, setting


def _coded():
    from semgen2.fhir.source import BundleSource
    return BundleSource(data_path("SEMGEN_FHIR_CODED_DIR"), folder="bundles", label="coded build")


def _load(ctx: StageContext, keys: dict[str, tuple[str, str]]) -> tuple[dict, dict]:
    """keys: name -> (param, default resource). Returns (parsed json, sha256) per name."""
    raw = {k: ctx.resource(p, d).read_bytes() for k, (p, d) in keys.items()}
    return {k: json.loads(v) for k, v in raw.items()}, {k: hashlib.sha256(v).hexdigest() for k, v in raw.items()}


# ------------------------------------------------------------------ Stage 1-3: observations and temporal abstraction

def observations(ctx: StageContext) -> dict:
    from semgen2.fhir.source import BundleSource
    from semgen2.observations.pipeline import run_stage1
    original = BundleSource(data_path("SEMGEN_FHIR_ORIGINAL_DIR"), label="original") if ctx.params.get("original_crosscheck") else None
    exp = ctx.params.get("expected")
    exp = (REPO_ROOT / exp) if exp and not Path(exp).is_absolute() else exp
    expected = json.loads(Path(exp).read_text()) if exp and Path(exp).is_file() else None
    return run_stage1(_coded(), ctx.out, original=original, expected=expected, patients=ctx.params.get("patients"))


def vertical(ctx: StageContext) -> dict:
    from semgen2.vertical.pipeline import run_stage2
    from semgen2.vertical.registry import load_registry
    reg = load_registry(ctx.params.get("registry"), dict_dir=data_path("SEMGEN_MIMIC_DICT_DIR"), refrange_db=data_path("SEMGEN_REFRANGE_DB"))
    prev = ctx.params.get("compare")
    return run_stage2(ctx.input("observations"), ctx.out, reg, _coded(), previous_dir=Path(prev) if prev else None)


def temporal(ctx: StageContext) -> dict:
    from semgen2.temporal.pipeline import run_stage3
    from semgen2.vertical.registry import DEFAULT_REGISTRY
    data = DEFAULT_REGISTRY.read_bytes()
    return run_stage3(ctx.input("observations"), ctx.input("vertical"), ctx.out, json.loads(data), hashlib.sha256(data).hexdigest())


# ------------------------------------------------------------------ Stage 4-5: anchors and evidence

def anchors(ctx: StageContext) -> dict:
    from semgen2.anchors.pipeline import run_stage4
    cfg, sha = _load(ctx, {"anchor_config": ("anchor_config", "anchor_config_v1.json")})
    kg = setting("SEMGEN_OPTIMUSKG_DIR")
    return run_stage4(_coded(), ctx.input("observations"), ctx.input("vertical"), ctx.input("temporal"), ctx.out, cfg["anchor_config"],
                      sha["anchor_config"], Path(kg) / "nodes.parquet" if kg else None, ctx.params.get("patients"))


def anchor_correction(ctx: StageContext) -> dict:
    from semgen2.anchors.correction import run_correction
    cfg, sha = _load(ctx, {"anchor_config": ("anchor_config", "anchor_config_v1.json"), "semantic_policy": ("semantic_policy", "semantic_policy_v1.json"),
                           "semantic_registry": ("semantic_registry", "semantic_registry_v1.json")})
    paths = {"umls_index": data_path("SEMGEN_UMLS_INDEX"), "rxnorm_index": data_path("SEMGEN_RXNORM_INDEX"), "rf2": data_path("SEMGEN_RF2_DIR"),
             "optimus_nodes": data_path("SEMGEN_OPTIMUSKG_DIR") / "nodes.parquet", "d_items": data_path("SEMGEN_MIMIC_DICT_DIR") / "d_items.csv.gz"}
    return run_correction(ctx.input("observations"), ctx.input("vertical"), ctx.input("temporal"), ctx.input("anchors"), ctx.out,
                          cfg["anchor_config"], cfg["semantic_policy"], cfg["semantic_registry"], paths, sha)


def evidence(ctx: StageContext) -> dict:
    import polars as pl
    from semgen2.evidence.stage5 import run_stage5
    cfg, sha = _load(ctx, {"anchor_config": ("anchor_config", "anchor_config_v1.json"), "semantic_policy": ("semantic_policy", "semantic_policy_v1.json"),
                           "evidence_config": ("evidence_config", "evidence_config_v1.json"), "relation_registry": ("relation_registry", "relation_registry_v1.json")})
    okg = data_path("SEMGEN_OPTIMUSKG_DIR")
    paths = {"umls_index": data_path("SEMGEN_UMLS_INDEX"), "optimus_nodes": okg / "nodes.parquet", "optimus_edges": okg / "edges.parquet"}
    ctx.out.mkdir(parents=True, exist_ok=True)
    atoms = ctx.out / "ht_umls_atoms.parquet"
    given = ctx.params.get("ht_atoms")
    zipf = ctx.params.get("umls_zip") or os.environ.get("SEMGEN_UMLS_ZIP") or setting("SEMGEN_UMLS_ZIP")
    if not atoms.exists() and given and Path(given).is_file():
        atoms.write_bytes(Path(given).read_bytes())
    elif not atoms.exists() and zipf:
        from semgen2.terminology.umls_atoms import extract
        d = pl.read_parquet(ctx.input("anchor_correction") / "ct_dictionary.parquet").filter(
            pl.col("canonical_source").str.contains("hierarchical term", literal=True))
        extract(Path(zipf), set(d["umls_cui"]), set(d["source_code"]), atoms)
    return run_stage5(ctx.input("observations"), ctx.input("vertical"), ctx.input("temporal"), ctx.input("anchors"), ctx.input("anchor_correction"),
                      ctx.out, cfg["anchor_config"], cfg["semantic_policy"], cfg["evidence_config"], cfg["relation_registry"], paths, sha,
                      ht_atoms=atoms if atoms.exists() else None)


def evidence_final(ctx: StageContext) -> dict:
    from semgen2.evidence.stage5c import run_stage5_corrected
    cfg, sha = _load(ctx, {"anchor_config": ("anchor_config", "anchor_config_v1.json"), "semantic_policy": ("semantic_policy", "semantic_policy_v1.json"),
                           "evidence_config": ("evidence_config", "evidence_config_v3.json"), "relation_registry": ("relation_registry", "relation_registry_v2.json")})
    okg = data_path("SEMGEN_OPTIMUSKG_DIR")
    paths = {"umls_index": data_path("SEMGEN_UMLS_INDEX"), "rxnorm_index": data_path("SEMGEN_RXNORM_INDEX"), "rf2": data_path("SEMGEN_RF2_DIR"),
             "optimus_nodes": okg / "nodes.parquet", "optimus_edges": okg / "edges.parquet", "d_items": data_path("SEMGEN_MIMIC_DICT_DIR") / "d_items.csv.gz"}
    prev = ctx.params.get("prev")
    return run_stage5_corrected(ctx.input("observations"), ctx.input("vertical"), ctx.input("temporal"), ctx.input("anchors"), ctx.input("anchor_correction"),
                                ctx.input("evidence"), ctx.out, cfg["anchor_config"], cfg["semantic_policy"], cfg["evidence_config"], cfg["relation_registry"],
                                paths, sha, source=_coded(), prev=Path(prev) if prev else None)


# ------------------------------------------------------------------ Stage 6-7: motifs and physiological profiles

def motifs(ctx: StageContext) -> dict:
    from semgen2.motifs.stage6 import run_stage6
    cfg, sha = _load(ctx, {"motif_config": ("motif_config", "motif_config_v2.json")})
    base = ctx.params.get("baseline")
    return run_stage6(ctx.input("observations"), ctx.input("vertical"), ctx.input("temporal"), ctx.input("anchors"), ctx.input("anchor_correction"),
                      ctx.input("evidence_final"), ctx.out, cfg["motif_config"], sha, baseline=Path(base) if base else None)


def physio(ctx: StageContext) -> dict:
    from semgen2.physio.stage7 import run_stage7
    return run_stage7(ctx.input("observations"), ctx.input("vertical"), ctx.input("temporal"), ctx.input("anchors"), ctx.input("anchor_correction"),
                      ctx.input("evidence_final"), ctx.input("motifs"), ctx.out)


def anchor_profiles(ctx: StageContext) -> dict:
    from semgen2.physio.stage7_1 import run_stage7_1
    return run_stage7_1(ctx.input("observations"), ctx.input("vertical"), ctx.input("temporal"), ctx.input("anchors"), ctx.input("anchor_correction"),
                        ctx.input("evidence_final"), ctx.input("motifs"), ctx.input("physio"), ctx.out)


S1_3 = ("observations", "vertical", "temporal")
BUILTIN_STAGES = [
    Stage("observations", "Stage 1: observation preparation", observations, defaults={"original_crosscheck": True, "patients": None, "expected": None}),
    Stage("vertical", "Stage 2: normative states and magnitude buckets", vertical, requires=("observations",), defaults={"registry": None}),
    Stage("temporal", "Stage 3: knowledge-based temporal abstraction", temporal, requires=("observations", "vertical")),
    Stage("anchors", "Stage 4: clinical anchor identification", anchors, requires=S1_3, defaults={"anchor_config": "anchor_config_v1.json", "patients": None}),
    Stage("anchor_correction", "Stage 4.1: semantic eligibility, CT dictionary, OptimusKG mappings", anchor_correction, requires=S1_3 + ("anchors",)),
    Stage("evidence", "Stage 5: typed OptimusKG evidence (baseline)", evidence, requires=S1_3 + ("anchors", "anchor_correction"),
          defaults={"ht_atoms": None, "umls_zip": None}),
    Stage("evidence_final", "Stage 5 final: empirical + KG relevance, anchor selection", evidence_final,
          requires=S1_3 + ("anchors", "anchor_correction", "evidence"), defaults={"evidence_config": "evidence_config_v3.json", "prev": None}),
    Stage("motifs", "Stage 6: motif construction (configuration F)", motifs, requires=S1_3 + ("anchors", "anchor_correction", "evidence_final"),
          defaults={"motif_config": "motif_config_v2.json", "baseline": None}),
    Stage("physio", "Stage 7: physiological feature association", physio,
          requires=S1_3 + ("anchors", "anchor_correction", "evidence_final", "motifs")),
    Stage("anchor_profiles", "Stage 7.1: disease anchor profiles", anchor_profiles,
          requires=S1_3 + ("anchors", "anchor_correction", "evidence_final", "motifs", "physio")),
]
