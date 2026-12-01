"""Tables must pair the same question and count an unattempted answer in the denominator."""

from evals.neutral.analyze import arm_table, paired_counts, repeat_table, set_table, sign_test
from evals.neutral.outcomes import Outcome


def test_exact_two_sided_sign_test() -> None:
    assert sign_test(0, 0) == sign_test(2, 2) == 1
    assert sign_test(6, 0) == sign_test(0, 6) == 2 / 64
    assert sign_test(6, 1) == 2 * (1 + 7) / 128


def test_tables_and_pairing_use_observed_rows() -> None:
    a = Outcome("a", "simpleqa", "hearth", "CORRECT", 2, 100, 3.0)
    b = Outcome("b", "frames", "hearth", "NOT_ATTEMPTED", 4, 50, 6.0)
    c = Outcome("a", "simpleqa", "oss", "INCORRECT", 1, 10, 2.0)
    d = Outcome("c", "frames", "oss", "CORRECT", 2, 20, 5.0)
    rows = [a, d, c, b]
    assert "| hearth | 2 | 1 | 0 | 1 | 3.00 | 75 | 4.5 |" in arm_table(rows)
    assert "| frames | 2 | 0/1 | 1/1 |" in set_table(rows, ["hearth", "oss"])
    assert paired_counts(rows, rows, "hearth", "oss") == (0, 1, 0, 0)
    improved = Outcome("b", "frames", "hearth", "CORRECT", 1, 20, 2.0)
    assert "| hearth | 1, 2 | 1 | 1 | 4.5, 2.5 |" in repeat_table([[a, b], [a, improved]])
