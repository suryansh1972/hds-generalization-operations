"""OptimusKG adapter (semgen.knowledge.optimuskg): node facts, verbatim rows, validated HPO parents, snapshot, refusals."""
import ast
import hashlib
import re
from pathlib import Path

import polars as pl
import pytest

from semgen.knowledge import optimuskg as knowledge
from semgen.knowledge.optimuskg import FILES, KnowledgeUnavailable, OptimusKG, RelationAssertion
from semgen.settings import Settings
from tests.support.optimuskg import default_disease_phenotype, write_release


@pytest.fixture
def release(tmp_path):
    return write_release(tmp_path / "3.2", phe_parents=[("HP_2", "HP_1")])


@pytest.fixture
def kg(release):
    return OptimusKG.open(release)


def test_node_facts(tmp_path):
    kg = OptimusKG.open(write_release(
        tmp_path, diseases=[{"id": "MONDO_1", "xrefs": ["ICD10CM:E11.9", "UMLS:C0000001", "MEDGEN:123", "SCTID:111"],
                             "umls_cui": "C0000002", "therapeutic_areas": ["EFO_1"]}],
        drugs=[{"id": "CHEMBL1", "source_ids": ["DB00001", "77"]}, {"id": "DRUGBANK:DB00002"}]))
    n = kg.node("MONDO_1")
    assert n.kinds == ("disease",) and n.umls_cuis == ("C0000001", "C0000002") and n.therapeutic_areas == ("EFO_1",)
    assert kg.nodes_by_xref("ICD10CM", "E119") == {"MONDO_1"} and kg.nodes_by_xref("SNOMEDCT_US", "111") == {"MONDO_1"}
    assert kg.node("CHEMBL1").drugbank_ids == ("DB00001",) and kg.drugs_by_drugbank("DB00002") == {"DRUGBANK:DB00002"}
    assert kg.node("nope") is None and kg.umls_cuis_of(("disease",)) == {"C0000001", "C0000002"}


def test_float_snomed_field_is_never_read(tmp_path):
    root = write_release(tmp_path)
    df = pl.read_parquet(root / "nodes/disease.parquet")
    assert "snomed_concept_ids" not in df["properties"].struct.fields   # not required, not read
    assert OptimusKG.open(root).nodes_by_xref("SNOMEDCT_US", "16000000000000000") == frozenset()


def test_snapshot_records_files_hashes(kg, release):
    s = kg.snapshot
    assert [f.path for f in s.files] == sorted(FILES)
    assert all(f.sha256 == hashlib.sha256((release / f.path).read_bytes()).hexdigest() for f in s.files)
    assert (s.hpo_version_pinned, s.hpo_version_matches) == ("2025-05-06", True)
    assert s.release == release.name and all(not Path(f.path).is_absolute() for f in s.files)
    assert len(kg.digest) == 64 and OptimusKG.open(release).digest == kg.digest


def test_digest_ignores_directory_name(release, tmp_path):
    import shutil
    other = tmp_path / "elsewhere" / "renamed"
    shutil.copytree(release, other)
    assert OptimusKG.open(other).digest == OptimusKG.open(release).digest


def test_snapshot_changes_when_bytes_change(tmp_path):
    a = OptimusKG.open(write_release(tmp_path / "a" / "3.2")).snapshot
    rows = default_disease_phenotype()
    rows[0]["properties"]["evidence_type"] = ["TAS"]
    b = OptimusKG.open(write_release(tmp_path / "b" / "3.2", disease_phenotype=rows)).snapshot
    diff = {f.path for f, g in zip(a.files, b.files, strict=True) if f.sha256 != g.sha256}
    assert diff == {"edges/disease_phenotype.parquet"} and a.digest != b.digest


def test_hpo_pin_refuses_a_mismatched_release(tmp_path):
    with pytest.raises(KnowledgeUnavailable, match="pinned HPO version"):
        OptimusKG.open(write_release(tmp_path, phenotypes=[{"id": "HP_1", "version": "2024-01-01"}]))
    with pytest.raises(KnowledgeUnavailable):
        OptimusKG.open(write_release(tmp_path / "b", phenotypes=[{"id": "HP_1"}]))   # no stated version


@pytest.mark.parametrize("remove", FILES)
def test_missing_file_is_unavailable(release, remove):
    (release / remove).unlink()
    with pytest.raises(KnowledgeUnavailable, match=re.escape(remove)):
        OptimusKG.open(release)


def test_missing_directory_is_unavailable(tmp_path):
    with pytest.raises(KnowledgeUnavailable, match="nope"):
        OptimusKG.open(tmp_path / "nope")


@pytest.mark.parametrize("file,drop", [("edges/disease_phenotype.parquet", "relation"),
                                       ("nodes/phenotype.parquet", "properties"), ("edges.parquet", "undirected")])
def test_missing_column_is_unavailable(release, file, drop):
    pl.read_parquet(release / file).drop(drop).write_parquet(release / file)
    with pytest.raises(KnowledgeUnavailable, match=re.escape(drop)):
        OptimusKG.open(release)


@pytest.mark.parametrize("field", ["therapeutic_areas", "umls_cui"])
def test_missing_property_field_is_unavailable(release, field):
    p = release / "nodes/disease.parquet"
    df = pl.read_parquet(p)
    fields = [f for f in df["properties"].struct.fields if f != field]
    df.with_columns(pl.struct([pl.col("properties").struct.field(f) for f in fields]).alias("properties")).write_parquet(p)
    with pytest.raises(KnowledgeUnavailable, match=field):
        OptimusKG.open(release)


def test_damaged_file_is_unavailable_never_a_raw_error(release):
    (release / "nodes/drug.parquet").write_bytes(b"not parquet")
    with pytest.raises(KnowledgeUnavailable, match="unreadable"):
        OptimusKG.open(release)


def test_phenotype_rows_verbatim_and_unfiltered(kg):
    rows = kg.phenotypes_of("MONDO_1")
    assert [r.phenotype for r in rows] == ["HP_1", "HP_2"] and rows[1].qualifier_not is True
    a = rows[0]
    assert (a.evidence_type, a.frequency, a.references, a.prov, a.release_digest) == (
        ("IEA",), ("HP:0040283",), ("OMIM:1",), "context", kg.digest)
    assert a.relation_assertions == (RelationAssertion(source="OPEN_TARGETS", relation="PHENOTYPE_PRESENT"),)
    assert a.applicability == "applicable" and rows[1].applicability == "rejected"
    assert kg.phenotypes_of("MONDO_999") == ()


def test_drug_disease_keeps_each_sources_assertion(kg):
    (a,) = kg.drug_disease("CHEMBL1", "MONDO_1")
    assert a.relation == "INDICATION" and a.relation_conflict is True
    assert a.relation_assertions == (RelationAssertion(source="DRUG_CENTRAL", relation="OFF_LABEL_USE"),
                                     RelationAssertion(source="OPEN_TARGETS", relation="INDICATION"))
    assert (a.reference_ids, a.highest_clinical_trial_phase, a.row) == (("NCT1",), 3.0, 0)


def test_only_validated_phenotype_parent_rows_are_used(kg):
    # the fixture also holds DIS-DIS, PHE-GEN, RELATED, undirected and a PHE-PHE row starting at a disease node
    assert kg.phenotype_parents("HP_1") == ("HP_2",)
    assert kg.phenotype_ancestors("HP_1") == {"HP_2": ("HP_2",)} and kg.phenotype_ancestors("HP_2") == {}


def test_mendelian_curation_unit_on_a_non_record_node_is_contextual(tmp_path):
    from tests.support.optimuskg import dp_row
    rows = [dp_row("EFO_9", "HP_1", references=["PMID:7"]), dp_row("EFO_9", "HP_7", references=["PMID:7"]),
            dp_row("EFO_9", "HP_2", references=["PMID:8"])]
    kg = OptimusKG.open(write_release(
        tmp_path, diseases=[{"id": "EFO_9"}], disease_phenotype=rows,
        phenotypes=[{"id": p, "version": "2025-05-06"} for p in ("HP_1", "HP_2", "HP_7", "HP_0000005")],
        phe_parents=[("HP_0000005", "HP_7")]))                     # HP_7: a mode-of-inheritance term
    by = {r.phenotype: r for r in kg.phenotypes_of("EFO_9")}
    assert by["HP_1"].applicability == "contextual" and "Mendelian" in by["HP_1"].applicability_reason
    assert by["HP_2"].applicability == "source_mapped"            # another publication: still source_mapped


def test_settings_optimuskg_dir(tmp_path):
    assert Settings.from_env({"SEMGEN_OPTIMUSKG_DIR": str(tmp_path)}).optimuskg_dir == tmp_path


def test_adapter_reads_only_the_model_and_annotation_rule():
    tree = ast.parse(Path(knowledge.__file__).read_text())
    mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    mods |= {f"semgen.{a.name}" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "semgen"
             for a in n.names}
    assert {m for m in mods if m.startswith("semgen")} <= {"semgen.model", "semgen.knowledge.annotation"}


REAL = Settings.from_env().optimuskg_dir


def test_real_optimuskg_3_2():
    if REAL is None or not REAL.is_dir():
        pytest.skip("OptimusKG release not available (set SEMGEN_OPTIMUSKG_DIR)")
    kg = OptimusKG.open(REAL)
    assert kg.node("HP_0003074") is not None and kg.phenotype_parents("HP_0003074")
    assert all(p.startswith("HP_") for p in kg.phenotype_parents("HP_0003074"))
