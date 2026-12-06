"""Whether two drugs were recorded as administered at overlapping times: only from administrations, no invented duration."""
from semgen.exposure import exposure_overlap

T = lambda h, d="2100-01-02": f"{d}T{h:02d}:00:00+00:00"   # noqa: E731


def test_a_point_inside_a_recorded_period_overlaps():
    assert exposure_overlap([(T(7), T(12), "S1")], [(T(8), None, "S1")])[0] == "overlap"


def test_two_periods_that_intersect_overlap_and_disjoint_periods_are_known_not_to():
    assert exposure_overlap([(T(7), T(10), "S1")], [(T(9), T(12), "S1")])[0] == "overlap"
    assert exposure_overlap([(T(7), T(8), "S1")], [(T(9), T(12), "S1")]) == (
        "non_overlapping", "administrations_in_different_admissions_or_disjoint_periods")


def test_points_in_one_admission_have_no_recorded_duration_so_the_overlap_is_unknown():
    assert exposure_overlap([(T(8), None, "S1")], [(T(9), None, "S1")]) == (
        "unknown", "administrations_in_one_admission_without_a_recorded_period")
    assert exposure_overlap([(T(8), None, "S1")], [(T(8), None, "S1")])[0] == "overlap"     # the same instant


def test_administrations_in_different_admissions_are_known_not_to_overlap():
    assert exposure_overlap([(T(8), None, "S1")], [(T(9, "2102-06-01"), None, "S2")])[0] == "non_overlapping"


def test_no_administration_record_is_unknown_never_invented():
    assert exposure_overlap([], [(T(8), None, "S1")]) == ("unknown", "no_administration_record")
    assert exposure_overlap([(T(8), None, None)], [(T(9, "2102-06-01"), None, "S2")])[0] == "unknown"
    assert exposure_overlap([("not a time", None, "S1")], [(T(9), None, "S1")]) == ("unknown", "undated_administration")
