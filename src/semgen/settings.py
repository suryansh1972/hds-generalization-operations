"""Runtime settings: where the input data and the knowledge resources live.

Nothing here is clinical configuration (that is ``resources/motif_policy.json``). Every location can be given
explicitly or through the environment; nothing points into a source checkout:

========================  ==========================================================================================
``SEMGEN_RF2_DIR``        SNOMED CT RF2 release: its root, its ``Snapshot`` or its ``Snapshot/Terminology`` directory
``SEMGEN_CACHE_DIR``      parsed-release cache (default: ``$XDG_CACHE_HOME/semgen`` or ``~/.cache/semgen``)
``SEMGEN_MAYO_DB``        Mayo ``refrange.sqlite`` (optional fallback reference source for normative bucketing)
``SEMGEN_MAYO_TEST_MAP``  reviewed Mayo test map CSV (optional; none exists for MIMIC, so Mayo lookups block)
``SEMGEN_OPTIMUSKG_DIR``  OptimusKG release directory (``edges/`` and ``nodes/`` Parquet files plus ``edges.parquet``)
``SEMGEN_FHIR_RAW_DIR``   raw MIMIC-IV FHIR bundles, one ``<patient>.json.gz`` per patient (the source of truth)
``SEMGEN_FHIR_CODED_DIR`` HDS coded FHIR build root (``bundles/``, ``SHA256SUMS.txt``); a derived terminology layer
``SEMGEN_UMLS_INDEX``     UMLS index directory built by ``semgen umls-index``
========================  ==========================================================================================
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict

ENV = {"rf2_dir": "SEMGEN_RF2_DIR", "cache_dir": "SEMGEN_CACHE_DIR", "mayo_db": "SEMGEN_MAYO_DB",
       "mayo_test_map": "SEMGEN_MAYO_TEST_MAP", "optimuskg_dir": "SEMGEN_OPTIMUSKG_DIR",
       "fhir_raw_dir": "SEMGEN_FHIR_RAW_DIR", "fhir_coded_dir": "SEMGEN_FHIR_CODED_DIR",
       "umls_index_dir": "SEMGEN_UMLS_INDEX"}


class ConfigError(Exception):
    """A configured resource is unusable (wrong content pin, unreadable file)."""


def default_cache_dir(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    if env.get("SEMGEN_CACHE_DIR"):
        return Path(env["SEMGEN_CACHE_DIR"]).expanduser()
    base = env.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base).expanduser() / "semgen"


def env_path(name: str, environ: Mapping[str, str] | None = None) -> Path | None:
    """A path from the environment variable ``name`` (unset or empty: None)."""
    v = (os.environ if environ is None else environ).get(name)
    return Path(v).expanduser() if v else None


class Settings(BaseModel):
    """Resolved runtime locations. ``None`` means "not configured": the dependent stage records the source as
    unavailable (never as "no relation")."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rf2_dir: Path | None = None
    cache_dir: Path | None = None
    mayo_db: Path | None = None
    mayo_test_map: Path | None = None
    optimuskg_dir: Path | None = None
    fhir_raw_dir: Path | None = None
    fhir_coded_dir: Path | None = None
    umls_index_dir: Path | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, **overrides) -> Settings:
        """Settings from ``SEMGEN_*`` variables; keyword ``overrides`` that are not None win."""
        values = {k: env_path(v, environ) for k, v in ENV.items()}
        values["cache_dir"] = default_cache_dir(environ)
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)

    def describe(self) -> dict:
        """JSON-safe view for diagnostics: which locations are configured and whether they exist (no contents)."""
        return {k: {"configured": getattr(self, k) is not None,
                    "exists": bool(getattr(self, k) is not None and Path(getattr(self, k)).exists())} for k in ENV}
