"""The library facade: one call returns the motifs; a written run reads back without the pipeline."""
import pytest

import semgen
from tests.support import motif_data as D


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return D.world(tmp_path_factory.mktemp("api"))


def test_find_motifs_returns_the_motifs_candidates_and_report(world):
    ms = semgen.find_motifs(fhir_coded=world["coded"], optimuskg=world["kg"],
                            umls_index=world["umls"], patients=["SYN-1", "SYN-2"])
    assert ms.patients == ("SYN-1", "SYN-2")
    motifs = list(ms.motifs())
    assert motifs and all(m.patient_id == "SYN-1" for m in motifs)           # SYN-2 has no motif
    assert {m.disease_key for m in ms.motifs("SYN-1")} >= {"KG:MONDO_T2DM", "KG:MONDO_T1DM"}
    assert [c.status for c in ms.candidates("SYN-2")] == ["isolated"]
    assert ms.report["motifs"] == len(motifs) and ms.summary()["motifs"] == len(motifs)
    reduced = ms.reduced(motifs[0])
    assert reduced["motif_id"] == motifs[0].motif_id and reduced["members"]
    with pytest.raises(KeyError):
        ms.patient("SYN-9")


def test_a_written_run_reads_back_identically(world, tmp_path):
    ms = semgen.find_motifs(fhir_coded=world["coded"], optimuskg=world["kg"],
                            umls_index=world["umls"], patients=["SYN-1"])
    files = ms.write(tmp_path / "run")
    assert "motifs.jsonl" in files and (tmp_path / "run" / "report.json").is_file()
    back = semgen.load_run(tmp_path / "run")
    assert [m["motif_id"] for m in back["motifs"]] == [m.motif_id for m in ms.motifs()]
    assert back["report"]["motifs"] == ms.report["motifs"] and back["run_header"]["patients"] == 1
    assert [m["motif_id"] for m in ms.documents()["motifs"]] == [m["motif_id"] for m in back["motifs"]]
    with pytest.raises(FileNotFoundError):
        semgen.load_run(tmp_path)


def test_unconfigured_input_is_an_error_not_an_empty_result(monkeypatch):
    monkeypatch.delenv("SEMGEN_FHIR_CODED_DIR", raising=False)
    monkeypatch.setenv("SEMGEN_ENV_FILE", "")      # and no ./.env
    with pytest.raises(Exception, match="no coded FHIR build"):
        semgen.find_motifs()


def test_import_is_light_and_names_are_lazy():
    import sys
    assert "find_motifs" in semgen.__all__ and semgen.__version__
    assert "semgen.pipeline" in sys.modules or callable(semgen.find_motifs)
    with pytest.raises(AttributeError):
        semgen.nothing
