import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from metrics import auc, bcubed_overlap, omega_index, pairwise_prf  # noqa: E402


def test_pairwise_identical_and_disjoint():
    g = [{"a", "b", "c"}, {"c", "d"}]
    assert pairwise_prf(g, g)["f1"] == 1.0
    r = pairwise_prf([{"a", "b"}], [{"c", "d"}])
    assert r["precision"] == 0 and r["recall"] == 0 and r["false_merge_rate"] == 1 and r["false_split_rate"] == 1


def test_pairwise_a_merged_chain_is_a_false_merge():
    ref = [{"a", "b"}, {"b", "c"}]
    r = pairwise_prf([{"a", "b", "c"}], ref)
    assert r["recall"] == 1.0 and abs(r["precision"] - 2 / 3) < 1e-9      # the pair a-c was never in the reference


def test_omega_is_one_for_identical_and_ignores_group_names():
    items = list("abcde")
    g = [{"a", "b", "c"}, {"c", "d"}]
    assert omega_index(g, list(reversed(g)), items) == 1.0
    assert omega_index(g, [{"a", "b"}, {"d", "e"}], items) < 1.0


def test_bcubed_identical_is_perfect_and_over_merging_costs_precision():
    items = list("abcd")
    g = [{"a", "b"}, {"c", "d"}]
    assert bcubed_overlap(g, g, items) == (1.0, 1.0)
    p, r = bcubed_overlap([{"a", "b", "c", "d"}], g, items)
    assert p < 1.0 and r == 1.0


def test_auc_with_ties_and_zero_scores():
    assert auc([(0.9, True), (0.1, False)], 0, 0) == 1.0
    assert auc([], 3, 3) == 0.5
    assert auc([(0.5, True)], 0, 4) == 1.0
    assert auc([(0.5, False)], 4, 0) == 0.0
