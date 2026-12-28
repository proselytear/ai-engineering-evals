"""The isolated exporter sees only the reports volume, never the checkouts."""
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

spec = spec_from_file_location("export", Path(__file__).parent / "docker/summary.py")
summary = module_from_spec(spec)
spec.loader.exec_module(summary)


def report(suite, route, total):
    inputs = {"lexicon": "2" * 64}
    if suite == "project":
        inputs["manifest"] = "3" * 64
    if suite == "fallback":
        inputs["fallback"] = "4" * 64
    versions = {name: dict(commit=c * 40, tree=c * 64, dirty=False)
                for name, c in (("evals", "a"), ("harness", "b"))}
    return dict(report_version=1, suite=suite, routing=route, total=total, passed=total,
                inputs=inputs, versions=versions, harness_unchanged=True, negative_controls=True)


class Summary(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.write(report("platform", "H1", 36))
        self.write(report("project", "H2", 21))
        self.write(report("fallback", "H2", 44))

    def write(self, data, label="baseline", stamp=10):
        path = self.folder / (data["suite"] + "-" + label + ".json")
        path.write_text(json.dumps(data))
        os.utime(path, (stamp, stamp))

    def assert_blocked(self, cause):
        errors = StringIO()
        with patch.object(summary, "send") as send, redirect_stderr(errors):
            self.assertEqual(summary.main(self.folder), 2)
        send.assert_not_called()
        self.assertIn(cause, errors.getvalue())
        self.assertIn("docker compose run --rm eval-regression", errors.getvalue())

    def test_uncommitted_changes_in_two_copies_cannot_be_combined(self):
        # Same HEAD, two different working trees, both dirty. Keep the earlier passing
        # reports present so silently selecting an older compatible set also fails.
        p = report("platform", "H1", 36)
        f = report("fallback", "H2", 44)
        for item, tree in ((p, "c"), (f, "d")):
            item["versions"]["harness"].update(dirty=True, tree=tree * 64)
            item["passed"] -= 1
            self.write(item, "candidate", 20)
        self.assert_blocked("versions.harness.tree")
        # Rerun just one suite. The latest fallback report is still incompatible.
        self.write(report("platform", "H1", 36), "restored", 30)
        self.assert_blocked("versions.harness.tree")

    def test_reject_changed_lexicon_or_evaluator(self):
        row = report("project", "H2", 21)
        row["inputs"]["lexicon"] = "5" * 64
        self.write(row)
        self.assert_blocked("inputs.lexicon")
        row = report("project", "H2", 21)
        row["versions"]["evals"]["commit"] = "6" * 40
        self.write(row)
        self.assert_blocked("versions.evals.commit")

    def test_export_mixed_routes_and_real_failure_but_no_file_names_or_ids(self):
        row = report("platform", "H1", 36)
        row["passed"] = 35
        self.write(row)
        with patch.object(summary, "send") as send, redirect_stdout(StringIO()):
            self.assertEqual(summary.main(self.folder), 0)
        logs, metrics = (call.args[-1] for call in send.call_args_list)
        rows = [json.loads(log["body"]["stringValue"]) for log in logs]
        self.assertEqual([r["routing"] for r in rows], ["H1", "H2", "H2"])
        for item in rows:
            self.assertEqual(set(item), {"suite", "routing", "passed", "total", "report_time"})
        points = metrics[0]["gauge"]["dataPoints"]
        self.assertEqual([point["asDouble"] for point in points], [1, 0, 0])

    def test_no_partial_export_on_incomplete_or_invalid_input(self):
        self.write(report("fallback", "H1", 44))
        self.assert_blocked("fallback-baseline.json")
        (self.folder / "fallback-baseline.json").unlink()
        self.assert_blocked("fallback")


if __name__ == "__main__":
    unittest.main()
