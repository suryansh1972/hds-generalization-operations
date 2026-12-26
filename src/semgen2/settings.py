"""Local data locations, read from the repository's ``.env`` (template ``.env.example``).

Environment variables already set take precedence over the file. Nothing here knows what the data contains.
"""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def setting(name: str, env_file: Path | None = None) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    return _read_env_file(env_file or REPO_ROOT / ".env").get(name)


def data_path(name: str) -> Path:
    value = setting(name)
    if not value:
        raise KeyError(f"{name} is not set (environment or {REPO_ROOT / '.env'})")
    return Path(value)
