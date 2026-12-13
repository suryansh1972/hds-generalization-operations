"""Settings come from explicit arguments, the process environment and a ``.env`` file, in that order of precedence."""
import pytest

from semgen import cli
from semgen.settings import ConfigError, Settings, environment, parse_env_file


def test_parse_env_file_forms():
    text = ("# comment\n\nSEMGEN_RF2_DIR=/data/rf2   # trailing\nexport SEMGEN_UMLS_DIR = '/data/umls dir'\n"
            'SEMGEN_OPTIMUSKG_DIR="/data/kg"  # quoted\nSEMGEN_CACHE_DIR=\n')
    assert parse_env_file(text) == {"SEMGEN_RF2_DIR": "/data/rf2", "SEMGEN_UMLS_DIR": "/data/umls dir",
                                    "SEMGEN_OPTIMUSKG_DIR": "/data/kg", "SEMGEN_CACHE_DIR": ""}


@pytest.mark.parametrize("bad", ["not a pair", "SEMGEN_RF2_DIR='unterminated", "A='x' junk", "1BAD=x"])
def test_parse_env_file_rejects_malformed_lines(bad):
    with pytest.raises(ConfigError, match=r"\.env:1"):
        parse_env_file(bad)


@pytest.fixture
def clean(monkeypatch, tmp_path):
    import os
    for k in [k for k in os.environ if k.startswith("SEMGEN_")]:
        monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_dotenv_in_the_working_directory_is_read(clean):
    (clean / ".env").write_text("SEMGEN_RF2_DIR=/rf2\nSEMGEN_UMLS_DIR=/umls\nSEMGEN_UMLS_INDEX=/idx\n"
                                "SEMGEN_OPTIMUSKG_DIR=/kg\n")
    s = Settings.from_env()
    assert (str(s.rf2_dir), str(s.umls_dir), str(s.umls_index_dir), str(s.optimuskg_dir)) == (
        "/rf2", "/umls", "/idx", "/kg")


def test_process_environment_beats_dotenv_and_overrides_beat_both(clean, monkeypatch):
    (clean / ".env").write_text("SEMGEN_RF2_DIR=/from-file\nSEMGEN_OPTIMUSKG_DIR=/kg-file\n")
    monkeypatch.setenv("SEMGEN_RF2_DIR", "/from-process")
    s = Settings.from_env(optimuskg_dir="/explicit")
    assert str(s.rf2_dir) == "/from-process" and str(s.optimuskg_dir) == "/explicit"


def test_env_file_variable_names_the_file_and_empty_disables_loading(clean, monkeypatch):
    (clean / ".env").write_text("SEMGEN_RF2_DIR=/default\n")
    other = clean / "other.env"
    other.write_text("SEMGEN_RF2_DIR=/other\n")
    monkeypatch.setenv("SEMGEN_ENV_FILE", str(other))
    assert str(Settings.from_env().rf2_dir) == "/other"
    monkeypatch.setenv("SEMGEN_ENV_FILE", "")
    assert Settings.from_env().rf2_dir is None
    monkeypatch.setenv("SEMGEN_ENV_FILE", str(clean / "missing.env"))
    with pytest.raises(ConfigError, match="missing.env"):
        environment()


def test_an_explicit_mapping_never_reads_a_file(clean):
    (clean / ".env").write_text("SEMGEN_RF2_DIR=/from-file\n")
    assert Settings.from_env({}).rf2_dir is None


def test_cli_env_file_flag(clean, monkeypatch, capsys):
    monkeypatch.setenv("SEMGEN_ENV_FILE", "")      # restored by monkeypatch: the flag sets it for this process
    env = clean / "x.env"
    env.write_text("SEMGEN_FHIR_CODED_DIR=" + str(clean / "no-such-build") + "\n")
    assert cli.main(["--env-file", str(env), "construct", "--out", str(clean / "out")]) == 1
    assert "no-such-build" in capsys.readouterr().err        # the location came from the file
