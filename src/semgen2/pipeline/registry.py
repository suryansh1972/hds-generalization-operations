"""Stage registry. Built-in stages are always present; plug-ins add or replace stages in three ways:

1. ``register(Stage(...))`` from any imported module;
2. a pipeline config's ``"plugins": ["my_pkg.my_module"]`` (modules imported before the run);
3. an installed distribution exposing the entry-point group ``semgen2.stages`` whose target is a Stage, a list of
   Stages, or a callable returning either.
"""
from __future__ import annotations

import importlib
from importlib.metadata import entry_points

from semgen2.pipeline.stage import Stage

_REGISTRY: dict[str, Stage] = {}
_LOADED = False


def register(stage: Stage, replace: bool = False) -> Stage:
    if stage.name in _REGISTRY and not replace and _REGISTRY[stage.name] is not stage:
        raise ValueError(f"stage '{stage.name}' is already registered (pass replace=True to override)")
    _REGISTRY[stage.name] = stage
    return stage


def _add(obj) -> None:
    obj = obj() if callable(obj) and not isinstance(obj, Stage) else obj
    for s in obj if isinstance(obj, (list, tuple)) else [obj]:
        if not isinstance(s, Stage):
            raise TypeError(f"plug-in returned {type(s).__name__}, expected Stage")
        register(s, replace=True)


def load(plugins: list[str] | None = None) -> dict[str, Stage]:
    global _LOADED
    if not _LOADED:
        from semgen2.pipeline.builtin import BUILTIN_STAGES
        for s in BUILTIN_STAGES:
            register(s, replace=True)
        for ep in entry_points(group="semgen2.stages"):
            _add(ep.load())
        _LOADED = True
    for mod in plugins or []:
        importlib.import_module(mod)
    return dict(_REGISTRY)
