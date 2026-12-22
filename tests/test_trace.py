"""Run logging (``semgen.reporting.trace``): stage lines carry counts only, the patient trace appears only at DEBUG and
only for the traced patient, and logging never changes the written run."""
import logging
import os

import pytest

from semgen import cli
from semgen.reporting import trace
from tests.support import motif_data as D


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith("SEMGEN_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("SEMGEN_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("SEMGEN_ENV_FILE", "")
    yield
    trace.LOG.setLevel(logging.WARNING)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return D.world(tmp_path_factory.mktemp("w"))


def run(world, out, *flags, patient=()):
    argv = [*flags, "construct", "--fhir-coded", str(world["coded"]), "--optimuskg", str(world["kg"]),
            "--umls-index", str(world["umls"]), "--out", str(out)]
    for p in patient:
        argv += ["--patient", p]
    return cli.main(argv)


def test_info_has_stage_counts_and_no_patient_id(world, tmp_path, capsys):
    assert run(world, tmp_path / "o", "-v") == 0
    err = capsys.readouterr().err
    stages = [line for line in err.splitlines() if " stage=" in line]
    assert {s.split("stage=")[1].split()[0] for s in stages} == {
        "patient_graph_preparation", "concept_resolution..motif_identification", "motif_construction"}
    assert all("patients=4" in s and " in=" in s and " out=" in s and "seconds=" in s for s in stages)
    assert "DEBUG" not in err and "SYN-" not in err and "disease " not in err      # no patient id, no clinical wording


def test_default_is_quiet_about_stages(world, tmp_path, capsys):
    assert run(world, tmp_path / "o") == 0
    assert "stage=" not in capsys.readouterr().err


def test_debug_trace_only_for_the_named_patient(world, tmp_path, capsys):
    assert run(world, tmp_path / "all", "-vv") == 0                    # no --trace-patient: every patient
    err = capsys.readouterr().err
    assert "patient SYN-1:" in err and "patient SYN-2:" in err and "  disease " in err
    base = ["-vv", "construct", "--fhir-coded", str(world["coded"]), "--optimuskg", str(world["kg"]),
            "--umls-index", str(world["umls"])]
    assert cli.main([*base, "--out", str(tmp_path / "one"), "--trace-patient", "SYN-2"]) == 0
    err = capsys.readouterr().err
    assert "patient SYN-2:" in err and "patient SYN-1:" not in err
    assert cli.main([*base, "--out", str(tmp_path / "none"), "--trace-patient", "NOPE"]) == 0
    assert "patient SYN-" not in capsys.readouterr().err               # a patient not in the run: nothing traced


def test_logging_never_changes_the_run(world, tmp_path):
    assert run(world, tmp_path / "quiet") == 0
    assert run(world, tmp_path / "loud", "-vv") == 0
    for f in sorted((tmp_path / "quiet").iterdir()):
        assert f.read_bytes() == (tmp_path / "loud" / f.name).read_bytes(), f.name
