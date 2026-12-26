"""Pluggable end-to-end pipeline. See ``docs/architecture.md``.

    from semgen2.pipeline import Stage, register, run, load_config
"""
from semgen2.pipeline.registry import load as load_stages, register
from semgen2.pipeline.runner import load_config, plan, run
from semgen2.pipeline.stage import Stage, StageContext

__all__ = ["Stage", "StageContext", "register", "load_stages", "load_config", "plan", "run"]
