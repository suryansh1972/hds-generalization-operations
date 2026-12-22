"""Experiment harness: open the same sources as `semgen construct` and yield each patient's IdentificationResult.

Read-only with respect to the pipeline: it calls the production stages 1-4 (load_record, identify) and nothing else.
"""
from __future__ import annotations

from semgen.identification.identify import identify
from semgen.identification.relations import Sources
from semgen.ingestion.fhir import CodedBuild, load_record
from semgen.model import Subject
from semgen.pipeline import _prepare_umls, open_sources
from semgen.settings import Settings
from semgen.terminology.reconciliation import Terminology


def kg_dir():
    """The OptimusKG release of these experiments: ``SEMGEN_OPTIMUSKG_DIR`` (environment or ``.env``), nothing else."""
    d = Settings.from_env().optimuskg_dir
    if d is None:
        raise SystemExit("set SEMGEN_OPTIMUSKG_DIR to the OptimusKG release (see .env.example)")
    return d


def open_all():
    s = Settings.from_env()
    srcs = open_sources(fhir_coded=s.fhir_coded_dir, optimuskg=kg_dir(),
                        umls_index=s.umls_index_dir, rf2=s.rf2_dir)
    terms = Terminology(srcs.policy, srcs.kg, srcs.umls, srcs.hierarchy, srcs.concept_model)
    src = Sources(srcs.policy, srcs.kg, srcs.umls, srcs.hierarchy, srcs.concept_model)
    return srcs, terms, src


def identifications(srcs, terms, src, patients=None):
    build = CodedBuild(srcs.fhir_coded)
    build.verify()
    for pid in (patients or build.patient_ids()):
        record = load_record(build, pid)
        _prepare_umls(terms, record.facts)
        yield identify(record, terms, src, mayo=srcs.mayo, subject=Subject(sex=record.gender))
