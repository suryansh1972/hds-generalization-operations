"""Normative bucketing is a numerical abstraction: a recorded value is below, within or above its reference interval and
nothing else. HDS-derived findings are validated against the bucket elsewhere (``semgen.terminology.finding_check``).
Reference ranges below are synthetic and illustrative."""
import ast
from dataclasses import fields, replace
from pathlib import Path

import pytest

from semgen.bucketing.normative import Bucket, bucket
from semgen.bucketing.refrange import buckets
from semgen.ingestion.fhir import CodedBuild, Quantity, Range, load_record
from semgen.model import Interval
from semgen.terminology.concept_model import ConceptModel
from semgen.terminology.finding_check import CONFLICTING_CHECKS, reconcile_findings
from semgen.terminology.reconciliation import load_policy
from tests.support import motif_data as D

PID = "SYN-B"
T = "2100-01-0{}T00:00:00+00:00"


def observations(tmp_path, specs):
    """specs: [(id, value, low, high, findings)] -> {id: Observation fact}, and the record."""
    items = [D.observation(i, PID, None, v, lo, hi, T.format(n + 1), fs, unit="mmol/L")
             for n, (i, v, lo, hi, fs) in enumerate(specs)]
    rec = load_record(CodedBuild(D.write_fhir(tmp_path, [[PID, items]])), PID)
    return {f.source_ref.split("/")[1]: f for f in rec.facts if f.kind == "observation"}, rec


@pytest.fixture()
def obs(tmp_path):
    return observations(tmp_path, [("below", 128, 135, 145, ()), ("within", 140, 135, 145, ()),
                                   ("above", 150, 135, 145, ()), ("at_low", 135, 135, 145, ()),
                                   ("at_high", 145, 135, 145, ()), ("just_below", 134.9, 135, 145, ()),
                                   ("just_above", 145.1, 135, 145, ())])[0]


def test_below_within_above_the_reference_interval(obs):
    got = {k: bucket(f).bucket for k, f in obs.items()}
    assert got["below"] == "below_reference_interval"
    assert got["within"] == "within_reference_interval"
    assert got["above"] == "above_reference_interval"


def test_the_result_range_is_closed_at_both_ends(obs):
    assert bucket(obs["at_low"]).bucket == "within_reference_interval"
    assert bucket(obs["at_high"]).bucket == "within_reference_interval"
    assert bucket(obs["just_below"]).bucket == "below_reference_interval"
    assert bucket(obs["just_above"]).bucket == "above_reference_interval"


@pytest.mark.parametrize("lo_closed,hi_closed,at_lo,at_hi", [
    (True, True, "within", "within"),        # >= lo, <= hi
    (False, False, "below", "above"),        # > lo, < hi: the boundary values lie outside
    (True, False, "within", "above"),
    (False, True, "below", "within")])
def test_open_and_closed_boundaries_of_a_source_interval(lo_closed, hi_closed, at_lo, at_hi):
    iv = Interval(lo=135, hi=145, lo_closed=lo_closed, hi_closed=hi_closed, unit="mmol/L")

    def where(v):
        return next(n for n, b in buckets(iv) if b.contains(Interval.point(v, "mmol/L"))).split("_")[0]
    assert (where(135), where(145)) == (at_lo, at_hi)
    assert where(140) == "within" and where(100) == "below" and where(200) == "above"


def test_missing_or_invalid_reference_interval_keeps_its_status_and_reason(obs):
    lab = replace(obs["within"], reference_range=None, category=("laboratory",))
    charted = replace(obs["within"], reference_range=None, category=("Routine Vital Signs",))
    assert (bucket(lab).bucket, bucket(lab).status) == (None, "reference_source_unavailable")
    assert (bucket(charted).bucket, bucket(charted).status) == (None, "ineligible_observation_type")
    inverted = replace(obs["within"], reference_range=Range(145, 135, "mmol/L", "mmol/L"))   # low > high
    assert bucket(inverted).bucket is None
    unbounded = replace(obs["within"], reference_range=Range(None, None, "mmol/L", "mmol/L"))
    b = bucket(unbounded)
    assert b.bucket is None and b.status == "unsupported_measurement" and b.blocked_reason


def test_incompatible_units_are_refused_never_converted(obs):
    f = replace(obs["within"], value=Quantity(140, "mg/dL"))          # value in one unit, range in another
    b = bucket(f)
    assert (b.bucket, b.status, b.blocked_reason) == (None, "unsupported_measurement", "result_range_unverified")


def test_the_bucket_is_an_addition_to_the_observation(obs):
    f = obs["below"]
    before = replace(f)
    b = bucket(f)
    assert f == before                                                # the observation is untouched
    assert (f.value.value, f.value.unit, f.reference_range.low, f.reference_range.high) == (128, "mmol/L", 135, 145)
    assert b.fact_id == f.fact_id                                     # identity: it points at the original observation
    assert b.interval == {**b.interval, "lo": 135, "hi": 145, "unit": "mmol/L"} and b.range_source == "result"
    assert f.source_ref and f.time and "stay_id" in {x.name for x in fields(f)}   # reference, time, stay stay on the fact


def test_a_bucket_carries_no_clinical_concept():
    names = set(Bucket.model_fields)
    assert names == {"fact_id", "status", "bucket", "interval", "selection", "range_source", "blocked_reason",
                     "blocked_detail", "prov"}
    assert not {n for n in names if any(w in n for w in ("concept", "phenotype", "disease", "snomed", "hpo", "code"))}


def test_bucketing_modules_import_no_clinical_resolution():
    root = Path(__file__).resolve().parents[1] / "src" / "semgen" / "bucketing"
    banned = ("semgen.terminology", "semgen.knowledge", "semgen.identification", "semgen.construction",
              "semgen.retention", "semgen.reporting")
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            mods = [node.module] if isinstance(node, ast.ImportFrom) and node.module else \
                [a.name for a in node.names] if isinstance(node, ast.Import) else []
            assert not [m for m in mods if m.startswith(banned)], (path.name, mods)


# --- HDS-derived findings are validated against the bucket, outside bucketing -------------------------------------
def test_findings_agree_contradict_or_are_absent(tmp_path):
    has = load_policy().section("snomed_measurement")["has_interpretation"]
    model = ConceptModel(None, {"7001": ((has, "281302008", "1"),), "7003": ((has, "281300000", "1"),)}, {})
    o, rec = observations(tmp_path, [
        ("high", 250, 70, 100, [D.added(D.SCT, "7001", "HP_A")]),          # states "above", bucket above
        ("normal", 90, 70, 100, [D.added(D.SCT, "7002", "HP_A")]),         # states an abnormality, bucket within
        ("wrong", 300, 70, 100, [D.added(D.SCT, "7003", "HP_B")]),         # states the opposite direction
        ("none", 250, 70, 100, ())])                                        # no finding at all
    plain = {k: bucket(f) for k, f in o.items()}
    got = reconcile_findings(rec, {f.fact_id: bucket(f) for f in o.values()}, model, load_policy())
    by_obs = {k.split("#")[0].split("/")[1]: v for k, v in got.items()}
    assert by_obs == {"high": "agrees", "normal": "conflicts_value_within_range", "wrong": "conflicts_direction"}
    assert "none" not in by_obs                                             # an observation without a finding: nothing to check
    assert {"conflicts_value_within_range", "conflicts_direction"} == set(CONFLICTING_CHECKS)
    # validating (or not having) a finding never changes the bucket
    assert {k: bucket(f) for k, f in o.items()} == plain
    assert plain["none"].bucket == plain["high"].bucket == "above_reference_interval"


def test_a_finding_without_a_bucket_is_not_verifiable(tmp_path):
    o, rec = observations(tmp_path, [("x", 250, 70, 100, [D.added(D.SCT, "7001", "HP_A")])])
    only = o["x"]
    nobucket = bucket(replace(only, reference_range=None, category=("Routine Vital Signs",)))
    assert nobucket.bucket is None
    got = reconcile_findings(rec, {only.fact_id: nobucket}, None, load_policy())
    assert set(got.values()) == {"not_verifiable_no_bucket"}
