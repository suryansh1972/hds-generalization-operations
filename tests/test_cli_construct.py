"""``semgen construct`` / ``semgen umls-index`` / ``semgen serve``: exit codes, the output contract, determinism, and an
opt-in run on the real MIMIC data."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from semgen import cli
from semgen.settings import environment
from tests.support import motif_data as D

REPO = Path(__file__).resolve().parents[1]
RF2 = REPO / "tests" / "fixtures" / "rf2"
FILES = {"run_header.json", "patients.jsonl", "patient_records.jsonl", "candidates.jsonl", "diagnoses.jsonl",
         "derived_facts.jsonl", "motifs.jsonl", "relations.jsonl", "mappings.jsonl", "references.jsonl", "report.json"}
REAL_ENV = {k: environment().get(k) for k in ("SEMGEN_FHIR_CODED_DIR", "SEMGEN_OPTIMUSKG_DIR",
                                           "SEMGEN_UMLS_INDEX", "SEMGEN_RF2_DIR", "SEMGEN_CACHE_DIR")}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith("SEMGEN_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("SEMGEN_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("SEMGEN_ENV_FILE", "")      # hermetic: a developer's ./.env is not read


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return D.world(tmp_path_factory.mktemp("w"))


def args(w, out, *extra):
    return ["construct", "--fhir-coded", str(w["coded"]), "--optimuskg", str(w["kg"]),
            "--umls-index", str(w["umls"]), "--out", str(out), *extra]


def test_construct_writes_the_contract_files(world, tmp_path, capsys):
    out = tmp_path / "out"
    assert cli.main(args(world, out)) == 0
    assert {p.name for p in out.iterdir()} == FILES
    line = capsys.readouterr().out.strip()
    assert line.startswith("patients=4 anchors=") and "motifs=3" in line and "patients_with_motifs=2" in line
    header = json.loads((out / "run_header.json").read_text())
    assert header["claim"].startswith("research candidates") and header["policy_version"] == "motif-policy-8"
    assert header["stages"] == ["patient_graph_preparation", "concept_resolution", "motif_identification",
                                "motif_construction"]
    assert header["sources"]["relations_available"]["disease_procedure_snomed_has_focus"] is False   # no --rf2
    assert str(tmp_path) not in "".join((out / n).read_text() for n in FILES)                 # no local paths


def test_byte_identical_across_hash_seeds_and_output_parents(world, tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("SEMGEN_")} | {"SEMGEN_CACHE_DIR": str(tmp_path), "SEMGEN_ENV_FILE": ""}
    outs = []
    for seed, parent in (("0", "a"), ("12345", "b/deeper")):
        (tmp_path / parent).mkdir(parents=True)
        out = tmp_path / parent / "out"
        r = subprocess.run([sys.executable, "-m", "semgen", *args(world, out)], capture_output=True, text=True,
                           cwd=REPO, env=env | {"PYTHONHASHSEED": seed})
        assert r.returncode == 0, r.stderr
        outs.append(out)
    for n in FILES:
        assert (outs[0] / n).read_bytes() == (outs[1] / n).read_bytes(), n


def test_patient_filter(world, tmp_path):
    out = tmp_path / "out"
    assert cli.main(args(world, out, "--patient", "SYN-2")) == 0
    assert [json.loads(x)["patient_id"] for x in (out / "patients.jsonl").read_text().splitlines()] == ["SYN-2"]


@pytest.mark.parametrize("extra", [["--patient", "NOPE"], ["--patient", "SYN-1", "--patient", "SYN-1"]])
def test_bad_patient_selection_is_exit_1(world, tmp_path, extra, capsys):
    assert cli.main(args(world, tmp_path / "out", *extra)) == 1
    assert capsys.readouterr().err.startswith("error:") and not (tmp_path / "out").exists()


def test_the_retention_option_is_gone(world, tmp_path):
    with pytest.raises(SystemExit) as e:
        cli.main(args(world, tmp_path / "out", "--retention-reviews", str(tmp_path / "r.json")))
    assert e.value.code == 2


def test_out_not_empty_is_exit_1(world, tmp_path, capsys):
    out = tmp_path / "out"
    out.mkdir()
    (out / "x").write_text("keep")
    assert cli.main(args(world, out)) == 1 and "not an empty directory" in capsys.readouterr().err
    assert [p.name for p in out.iterdir()] == ["x"]


def test_out_cwd_is_exit_1(world, tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    assert cli.main(args(world, ".")) == 1 and list(work.iterdir()) == []


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores permissions")
def test_unwritable_parent_is_exit_1_before_pipeline(world, tmp_path, monkeypatch, capsys):
    parent = tmp_path / "ro"
    parent.mkdir()
    called = []
    monkeypatch.setattr(cli, "run_construct", lambda *a, **k: called.append(1))
    parent.chmod(0o500)
    try:
        code = cli.main(args(world, parent / "out"))
    finally:
        parent.chmod(0o700)
    assert code == 1 and "not writable" in capsys.readouterr().err and called == []


def test_missing_coded_build_is_exit_1(tmp_path, capsys):
    assert cli.main(["construct", "--fhir-coded", str(tmp_path / "nope"), "--out", str(tmp_path / "o")]) == 1
    assert cli.main(["construct", "--out", str(tmp_path / "o")]) == 1            # not configured at all
    assert "SEMGEN_FHIR_CODED_DIR" in capsys.readouterr().err


def test_broken_kg_is_exit_1(world, tmp_path, capsys):
    import shutil
    kg = tmp_path / "kg"
    shutil.copytree(world["kg"], kg)
    (kg / "nodes/drug.parquet").write_bytes(b"x")
    a = args(world, tmp_path / "out")
    a[a.index("--optimuskg") + 1] = str(kg)
    assert cli.main(a) == 1 and "unreadable" in capsys.readouterr().err


def test_umls_index_needs_a_kg(tmp_path):
    assert cli.main(["umls-index", "--umls-dir", str(tmp_path), "--out", str(tmp_path / "i")]) == 2


def test_umls_index_refuses_a_missing_release(world, tmp_path, capsys):
    assert cli.main(["umls-index", "--umls-dir", str(tmp_path), "--optimuskg", str(world["kg"]),
                     "--out", str(tmp_path / "i")]) == 1
    assert "nlm" in capsys.readouterr().err


@pytest.mark.parametrize("cmd", ["serve", "construct", "umls-index"])
def test_commands(cmd):
    with pytest.raises(SystemExit) as e:
        cli.main([cmd, "--help"])
    assert e.value.code == 0
    assert set(cli.COMMANDS) == {"serve", "construct", "umls-index", "annotate"}


@pytest.mark.parametrize("old", ["run", "validate", "lift", "floor-report"])
def test_removed_generalization_commands_are_gone(old):
    with pytest.raises(SystemExit) as e:
        cli.main([old])
    assert e.value.code == 2


def test_cli_and_library_run_the_same_pipeline(world, tmp_path):
    from semgen.pipeline import open_sources, run_construct
    from semgen.reporting.export import construct_documents, construct_header
    out = tmp_path / "out"
    assert cli.main(args(world, out)) == 0
    run = run_construct(open_sources(fhir_coded=world["coded"], optimuskg=world["kg"],
                                     umls_index=world["umls"]))
    docs = construct_documents(run, construct_header(run, patient_filter=None, kg=None))
    assert [json.loads(x) for x in (out / "motifs.jsonl").read_text().splitlines()] == json.loads(
        json.dumps(docs["motifs"]))
    assert json.loads((out / "report.json").read_text()) == json.loads(json.dumps(docs["report"]))


# --- the real MIMIC-IV demo (opt-in; restricted data never in the repository) ------------------------------------
def test_real_mimic_invariants(tmp_path, monkeypatch):
    if not all(REAL_ENV[k] for k in ("SEMGEN_FHIR_CODED_DIR", "SEMGEN_OPTIMUSKG_DIR",
                                     "SEMGEN_UMLS_INDEX")):
        pytest.skip("real data not configured (SEMGEN_FHIR_CODED_DIR, SEMGEN_OPTIMUSKG_DIR, "
                    "SEMGEN_UMLS_INDEX; optional SEMGEN_RF2_DIR)")
    for k, v in REAL_ENV.items():
        if v:
            monkeypatch.setenv(k, v)
    out = tmp_path / "out"
    assert cli.main(["construct", "--out", str(out)]) == 0
    report = json.loads((out / "report.json").read_text())
    motifs = [json.loads(x) for x in (out / "motifs.jsonl").read_text().splitlines()]
    rels = {json.loads(x)["relation_id"]: json.loads(x) for x in (out / "relations.jsonl").read_text().splitlines()}
    assert report["patients"] == 100 and report["motifs"] == len(motifs)
    assert report["motifs"] + report["unmatched_anchors"] == report["candidates"]
    assert report["diagnosis_facts"] == 5051                       # every Condition of the demo is assessed
    assert report["unrecorded_kg_nodes_in_motifs"] == 0
    for m in motifs:                                               # every motif: connected support, typed relations
        attrs = [a for a in m["members"] if a["role"] == "attribute"]
        assert attrs and all(rels[r]["matched"] for a in attrs for r in a["supporting"])
        assert {x["role"] for x in m["members"]} <= {"patient", "diagnosis", "disease_concept", "attribute",
                                                     "observation", "bucket"}
        assert len([x for x in m["members"] if x["role"] == "disease_concept"]) == 1
        assert m["claim"] == "research_candidate"
    assert len({m["motif_id"] for m in motifs}) == len(motifs)
    assert not any(x["relation_type"].endswith(("_broader_parent", "_kg_parent")) for x in rels.values())
    assert all(x["matched"] or x["reason"] for x in rels.values())


def test_annotate_marks_every_item_with_source_and_addition(world, tmp_path, capsys):
    run, ann = tmp_path / "run", tmp_path / "ann"
    assert cli.main(args(world, run)) == 0
    assert cli.main(["annotate", str(run), "--out", str(ann)]) == 0
    assert capsys.readouterr().out.strip().endswith("motifs=3 patients=2")
    motifs = [json.loads(x) for x in (run / "motifs.jsonl").read_text().splitlines()]
    annotated = [json.loads(x) for x in (ann / "motifs_annotated.jsonl").read_text().splitlines()]
    assert [a["motif_id"] for a in annotated] == [m["motif_id"] for m in motifs]
    for m, a in zip(motifs, annotated):
        assert [i["member_id"] for i in a["items"]] == [x["member_id"] for x in m["members"]]
        for i, x in zip(a["items"], m["members"]):
            assert i["is_addition"] == (i["source"] != "patient_record")
            if x["role"] in {"patient", "diagnosis", "observation"}:
                assert i["source"] == "patient_record" and not i["is_addition"]
    assert {"motif_items.tsv", "motif_links.tsv", "summary.json", "readable"} <= {p.name for p in ann.iterdir()}


def test_annotate_refuses_a_non_empty_output_directory(world, tmp_path):
    run, ann = tmp_path / "run", tmp_path / "ann"
    assert cli.main(args(world, run)) == 0
    ann.mkdir()
    (ann / "x").write_text("")
    assert cli.main(["annotate", str(run), "--out", str(ann)]) != 0
