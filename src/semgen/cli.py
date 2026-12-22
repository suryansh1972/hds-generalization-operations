"""Command line interface (``semgen`` / ``python -m semgen``).

    semgen construct --out DIR [--fhir-coded DIR|ZIP] [--optimuskg DIR] [--umls-index DIR] [--rf2 DIR]
                     [--patient ID]...
    semgen umls-index [--umls-dir DIR] [--out DIR] [--optimuskg DIR]
    semgen serve [--host H] [--port P]            (needs the ``api`` extra)

``construct`` runs the one production pipeline (``semgen.pipeline.run_construct``), the same one ``POST
/v1/construct`` runs. Every location option falls back to its ``SEMGEN_*`` variable, from the process environment or the
``.env`` file (``semgen.settings``; ``--env-file`` names another file); the optional Mayo source comes from
``SEMGEN_MAYO_DB`` / ``SEMGEN_MAYO_TEST_MAP`` only.
Exit codes: 0 ok, 1 input/config error, 2 usage error, 3 internal invariant violated.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import pydantic

from semgen.construction.construct import ConstructionError
from semgen.ingestion.fhir import FhirError
from semgen.knowledge.optimuskg import KnowledgeUnavailable, OptimusKG
from semgen.pipeline import ConstructRunError, open_sources, run_construct
from semgen.reporting.export import (
    OutputExistsError,
    check_output_dir,
    construct_header,
    construct_summary,
    write_construct_run,
)
from semgen.reporting.trace import configure
from semgen.settings import ENV_FILE, ConfigError, Settings
from semgen.terminology.snomed import FsnError
from semgen.terminology.umls import UmlsUnavailable, build_index


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="semgen", description="Disease-centred clinical patient motifs from MIMIC "
                                                            "FHIR, built by knowledge-relationship matching.")
    ap.add_argument("-v", "--verbose", action="count", default=0,
                    help="log to stderr: -v stage summaries (counts and runtime only), -vv the per-patient trace "
                         "(patient ids and clinical wording appear only there)")
    ap.add_argument("--env-file", type=Path, default=None,
                    help="`.env` file with the SEMGEN_* locations (default: ./.env if present; the process "
                         "environment wins over it)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    con = sub.add_parser("construct", help="run the motif pipeline over FHIR patient bundles")
    con.add_argument("--fhir-coded", type=Path, default=None,
                     help="HDS coded FHIR build, a directory or .zip: the patient data (default: SEMGEN_FHIR_CODED_DIR)")
    con.add_argument("--out", type=Path, required=True, help="output directory: must be new or empty")
    con.add_argument("--optimuskg", type=Path, default=None,
                     help="OptimusKG release (default: SEMGEN_OPTIMUSKG_DIR; none: KG relations "
                          "unavailable)")
    con.add_argument("--umls-index", type=Path, default=None,
                     help="UMLS index from `semgen umls-index` (default: SEMGEN_UMLS_INDEX)")
    con.add_argument("--rf2", type=Path, default=None,
                     help="SNOMED CT RF2 release (default: SEMGEN_RF2_DIR; none: SNOMED CT relations unavailable)")
    con.add_argument("--patient", action="append", default=None, metavar="ID",
                     help="only this patient id (repeatable)")
    con.add_argument("--trace-patient", action="append", default=None, metavar="ID",
                     help="with -vv: trace only this patient (repeatable): why each disease did or did not become a "
                          "motif and which relations were not matched")

    ui = sub.add_parser("umls-index", help="build the UMLS index the pipeline reads")
    ui.add_argument("--umls-dir", type=Path, default=None,
                    help="directory with the release's three .nlm files, extracted from the UMLS archive "
                         "(default: SEMGEN_UMLS_DIR)")
    ui.add_argument("--optimuskg", type=Path, default=None, help="OptimusKG release (default: SEMGEN_OPTIMUSKG_DIR)")
    ui.add_argument("--out", type=Path, default=None,
                    help="index directory: must be new or empty (default: SEMGEN_UMLS_INDEX)")

    ann = sub.add_parser("annotate", help="annotated export of a construct run: source and addition of every "
                                          "motif item")
    ann.add_argument("run", type=Path, help="output directory of `semgen construct`")
    ann.add_argument("--out", type=Path, required=True, help="output directory: must be new or empty")

    srv = sub.add_parser("serve", help="run the HTTP API (requires: pip install 'semgen[api]')")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8000)
    return ap


def _construct(args: argparse.Namespace) -> int:
    s = Settings.from_env()
    check_output_dir(args.out)   # before anything is read
    sources = open_sources(
        fhir_coded=args.fhir_coded or s.fhir_coded_dir,
        optimuskg=args.optimuskg or s.optimuskg_dir, umls_index=args.umls_index or s.umls_index_dir,
        rf2=args.rf2 or s.rf2_dir, cache_dir=s.cache_dir, mayo_db=s.mayo_db, mayo_test_map=s.mayo_test_map)
    run = run_construct(sources, args.patient, trace=args.trace_patient)
    header = construct_header(run, patient_filter=args.patient, kg=sources.kg.snapshot if sources.kg else None)
    write_construct_run(run, header, args.out)
    print(" ".join(f"{k}={v}" for k, v in construct_summary(run).items()))
    return 0


def _serve(args: argparse.Namespace) -> int:
    try:
        import uvicorn

        from semgen.api import create_app
        from semgen.api.app import is_loopback as _is_loopback
    except ImportError:
        print("error: the HTTP API needs the 'api' extra: pip install 'semgen[api]'", file=sys.stderr)
        return 1
    expose = _is_loopback(args.host)
    if not expose:   # construct is served on loopback only
        print(f"note: --host {args.host} is not a loopback address: POST /v1/construct is not served", file=sys.stderr)
    uvicorn.run(create_app(settings=Settings.from_env(), expose_construct=expose), host=args.host, port=args.port)
    return 0


def _umls_index(args: argparse.Namespace) -> int:
    s = Settings.from_env()
    kg_dir, umls_dir, out = args.optimuskg or s.optimuskg_dir, args.umls_dir or s.umls_dir, args.out or s.umls_index_dir
    for value, what in ((kg_dir, "an OptimusKG release (--optimuskg or SEMGEN_OPTIMUSKG_DIR)"),
                        (umls_dir, "a UMLS release directory (--umls-dir or SEMGEN_UMLS_DIR)"),
                        (out, "an index directory (--out or SEMGEN_UMLS_INDEX)")):
        if value is None:
            print(f"error: umls-index needs {what}", file=sys.stderr)
            return 2
    assert kg_dir is not None and umls_dir is not None and out is not None   # narrowed by the loop above
    kg = OptimusKG.open(Path(kg_dir).resolve())
    manifest = build_index(umls_dir, kg.umls_cuis_of(("disease", "phenotype")), kg.digest, out)
    print(" ".join(f"{k}={v}" for k, v in sorted(manifest["rows"].items())))
    return 0


def _annotate(args: argparse.Namespace) -> int:
    from semgen.reporting.annotate import annotate_run
    check_output_dir(args.out)
    summary = annotate_run(args.run, args.out)
    print(f"motifs={summary['motifs']} patients={summary['patients']}")
    return 0


COMMANDS = {"construct": _construct, "umls-index": _umls_index, "annotate": _annotate, "serve": _serve}


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    configure(args.verbose)
    if args.env_file is not None:       # read by every settings lookup of this process (``semgen.settings.environment``)
        os.environ[ENV_FILE] = str(args.env_file)
    try:
        return COMMANDS[args.cmd](args)
    except (ConfigError, FileNotFoundError, FsnError, KnowledgeUnavailable, FhirError, UmlsUnavailable,
            OutputExistsError, pydantic.ValidationError, json.JSONDecodeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (ConstructionError, ConstructRunError) as e:
        print(f"internal invariant violated: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
