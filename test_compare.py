"""Контрпримеры к выводу, что смена Harness улучшила результат."""
from copy import deepcopy
import unittest

from compare import compare
from eval_io import Mismatch, parse
from experiment import matrix_digest


def sample():
    version = dict(commit="a" * 40, tree="b" * 64, dirty=False)
    rows = [dict(case="run", expected="ok", spent=3, passed=True),
            dict(case="policy", expected="disabled", passed=True)]
    return dict(report_version=1, suite="platform", routing="H1", negative_controls=True,
                versions=dict(evals=version, harness=version.copy()), inputs={"lexicon": "e" * 64},
                harness_unchanged=True, matrix_sha256=matrix_digest(rows), passed=2, total=2, cases=rows)


class Comparison(unittest.TestCase):
    def setUp(self):
        self.base = sample()
        self.current = deepcopy(self.base)

    def test_change_harness_but_hold_evals_and_inputs_constant(self):
        self.current["versions"]["harness"].update(commit="d" * 40, tree="c" * 64)
        self.current["cases"][1].update(passed=False, failed_check="exit_code")
        self.current.update(passed=1)
        result = compare(self.base, self.current)
        self.assertEqual(result["regressions"], ["policy"])
        self.assertIsNone(result["candidate"]["primary_run_points"])
        self.assertEqual(compare(self.current, self.base)["recovered"], ["policy"])

    def test_only_one_experimental_change(self):
        self.current.update(routing="H2")
        self.current["cases"][0].update(spent=1)
        self.assertEqual(compare(self.base, self.current)["candidate"]["primary_run_points"], 1)
        self.current["versions"]["harness"]["tree"] = "c" * 64
        with self.assertRaisesRegex(Mismatch, "two_changes"):
            compare(self.base, self.current)

    def test_either_new_evals_or_new_input_invalidates_comparison(self):
        for key in ("commit", "tree"):
            other = deepcopy(self.current)
            other["versions"]["evals"][key] = "f" * len(other["versions"]["evals"][key])
            with self.subTest(key=key), self.assertRaisesRegex(Mismatch, "evals_changed"):
                compare(self.base, other)
        self.current["inputs"]["lexicon"] = "f" * 64
        with self.assertRaisesRegex(Mismatch, "inputs_changed"):
            compare(self.base, self.current)

    def test_count_is_not_an_identity(self):
        self.current["cases"][1]["expected"] = "ok"
        with self.assertRaisesRegex(Mismatch, "matrix_sha256"):
            compare(self.base, self.current)
        self.current["matrix_sha256"] = matrix_digest(self.current["cases"])
        with self.assertRaisesRegex(Mismatch, "matrix_sha256_changed"):
            compare(self.base, self.current)

    def test_fail_closed_on_damaged_or_inconsistent_report(self):
        for key, bad in (("harness_unchanged", False), ("negative_controls", False),
                         ("total", 3), ("passed", 1)):
            with self.subTest(key=key), self.assertRaises(Mismatch):
                compare(self.base, dict(self.current, **{key: bad}))
        with self.assertRaisesRegex(Mismatch, "invalid_number"):
            parse('{"passed":NaN}')
        with self.assertRaisesRegex(Mismatch, "duplicate_field"):
            parse('{"x":{"total":1,"total":2}}')


if __name__ == "__main__":
    unittest.main()
