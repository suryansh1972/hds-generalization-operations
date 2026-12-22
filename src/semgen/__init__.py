"""semgen: knowledge-enriched clinical patient motifs from FHIR patient records, followed by attribute removal.

Get the motifs in one call (the CLI ``semgen construct`` and the HTTP API ``POST /v1/construct`` run the same code)::

    import semgen

    motifs = semgen.find_motifs(fhir_coded="HDS_coded_fhir.zip", optimuskg="kg/", umls_index="umls-index/",
                                rf2="SnomedCT_.../")          # omitted sources are read from SEMGEN_* variables
    for motif in motifs.motifs():
        print(motif.patient_id, [d["label"] for d in motif.diseases])
    motifs.write("out/")                                      # run files; ``semgen.load_run("out/")`` reads them back

Layers (each importable on its own): ``semgen.motifs`` (this facade), ``semgen.pipeline`` (the six stages),
``semgen.cli``, ``semgen.api`` (HTTP, needs the ``api`` extra), ``semgen.reporting.export`` (files), ``semgen.settings``.
"""
from __future__ import annotations

from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any

from semgen.settings import ConfigError, Settings

try:
    __version__ = version("semgen")
except PackageNotFoundError:   # imported from a source tree without being installed
    __version__ = "0+unknown"

if TYPE_CHECKING:
    from semgen.motifs import MotifSet, find_motifs, load_run

_LAZY = {"find_motifs": "semgen.motifs", "load_run": "semgen.motifs", "MotifSet": "semgen.motifs"}

__all__ = ["ConfigError", "MotifSet", "Settings", "__version__", "find_motifs", "load_run"]


def __getattr__(name: str) -> Any:     # the pipeline is imported on first use, so `import semgen` stays light
    if name in _LAZY:
        return getattr(import_module(_LAZY[name]), name)
    raise AttributeError(f"module 'semgen' has no attribute {name!r}")
