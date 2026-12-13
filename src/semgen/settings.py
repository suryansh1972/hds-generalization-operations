"""Runtime settings: where the input data and the knowledge resources live.

Nothing here is clinical configuration (that is ``resources/motif_policy.json``). Every location can be given
explicitly, through the process environment or through a ``.env`` file; nothing points into a source checkout.
Precedence, highest first: an explicit argument (CLI flag, ``Settings(...)``), the process environment, the ``.env``
file. The file is ``$SEMGEN_ENV_FILE`` (it must exist; an empty value disables ``.env`` loading), else ``./.env`` of the
working directory when present. A passed ``environ`` mapping is used as is and never reads a file.

========================  ==========================================================================================
``SEMGEN_RF2_DIR``        SNOMED CT RF2 release: its root, its ``Snapshot`` or its ``Snapshot/Terminology`` directory
``SEMGEN_CACHE_DIR``      parsed-release cache (default: ``$XDG_CACHE_HOME/semgen`` or ``~/.cache/semgen``)
``SEMGEN_MAYO_DB``        Mayo ``refrange.sqlite`` (optional fallback reference source for normative bucketing)
``SEMGEN_MAYO_TEST_MAP``  reviewed Mayo test map CSV (optional; none exists for MIMIC, so Mayo lookups block)
``SEMGEN_OPTIMUSKG_DIR``  OptimusKG release directory (``edges/`` and ``nodes/`` Parquet files plus ``edges.parquet``)
``SEMGEN_FHIR_CODED_DIR`` HDS coded FHIR build root (``bundles/``, ``SHA256SUMS.txt``); a derived terminology layer
``SEMGEN_UMLS_DIR``       UMLS release directory (its three ``.nlm`` files): input of ``semgen umls-index``
``SEMGEN_UMLS_INDEX``     UMLS index directory built by ``semgen umls-index``
``SEMGEN_ENV_FILE``       the ``.env`` file to read (default ``./.env``; empty: read none)
========================  ==========================================================================================
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict

ENV = {"rf2_dir": "SEMGEN_RF2_DIR", "cache_dir": "SEMGEN_CACHE_DIR", "mayo_db": "SEMGEN_MAYO_DB",
       "mayo_test_map": "SEMGEN_MAYO_TEST_MAP", "optimuskg_dir": "SEMGEN_OPTIMUSKG_DIR",
       "fhir_coded_dir": "SEMGEN_FHIR_CODED_DIR",
       "umls_dir": "SEMGEN_UMLS_DIR", "umls_index_dir": "SEMGEN_UMLS_INDEX"}
ENV_FILE = "SEMGEN_ENV_FILE"
_ENV_LINE = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")


class ConfigError(Exception):
    """A configured resource is unusable (wrong content pin, unreadable file)."""


def parse_env_file(text: str, source: str = ".env") -> dict[str, str]:
    """``KEY=VALUE`` lines of a ``.env`` file: ``#`` comments, an optional ``export``, single or double quoted
    values (no escapes, no interpolation). A line that is none of these is a ConfigError, never skipped silently."""
    out: dict[str, str] = {}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _ENV_LINE.fullmatch(line)
        if m is None:
            raise ConfigError(f"{source}:{n}: not a KEY=VALUE line")
        key, value = m.group(1), m.group(2).strip()
        if value[:1] in {"'", '"'}:
            end = value.find(value[0], 1)
            rest = value[end + 1:].strip() if end > 0 else None
            if rest is None or not (rest == "" or rest.startswith("#")):
                raise ConfigError(f"{source}:{n}: unterminated quote or text after a quoted value")
            value = value[1:end]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        out[key] = value
    return out


def read_env_file(path: str | Path) -> dict[str, str]:
    p = Path(path).expanduser()
    try:
        return parse_env_file(p.read_text(encoding="utf-8"), str(p))
    except OSError as e:
        raise ConfigError(f"env file {p}: {e}") from e


def environment(environ: Mapping[str, str] | None = None) -> Mapping[str, str]:
    """The variables settings are read from. An explicit mapping is returned as is. Otherwise: the process environment
    over the values of the ``.env`` file (``$SEMGEN_ENV_FILE``, else ``./.env`` when it exists)."""
    if environ is not None:
        return environ
    named = os.environ.get(ENV_FILE)
    if named is not None and named.strip() == "":
        return os.environ                       # .env loading switched off
    if named:
        return {**read_env_file(named), **os.environ}
    default = Path.cwd() / ".env"
    return {**read_env_file(default), **os.environ} if default.is_file() else os.environ


def default_cache_dir(environ: Mapping[str, str] | None = None) -> Path:
    env = environment(environ)
    if env.get("SEMGEN_CACHE_DIR"):
        return Path(env["SEMGEN_CACHE_DIR"]).expanduser()
    base = env.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base).expanduser() / "semgen"


def env_path(name: str, environ: Mapping[str, str] | None = None) -> Path | None:
    """A path from the variable ``name`` (process environment, then ``.env``; unset or empty: None)."""
    v = environment(environ).get(name)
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
    fhir_coded_dir: Path | None = None
    umls_dir: Path | None = None
    umls_index_dir: Path | None = None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, **overrides) -> Settings:
        """Settings from ``SEMGEN_*`` variables (process environment, then ``.env``); keyword ``overrides`` that are
        not None win."""
        env = environment(environ)           # read the .env file once
        values = {k: env_path(v, env) for k, v in ENV.items()}
        values["cache_dir"] = default_cache_dir(env)
        values.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**values)

    def describe(self) -> dict:
        """JSON-safe view for diagnostics: which locations are configured and whether they exist (no contents)."""
        return {k: {"configured": getattr(self, k) is not None,
                    "exists": bool(getattr(self, k) is not None and Path(getattr(self, k)).exists())} for k in ENV}
