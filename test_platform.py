"""Проверки самого оценщика на ответах публичного CLI."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from eval_io import HARNESS, Mismatch, prepare_work, read_json
from platform_evals import CONTROLS, control
from protocol import LEXICON, SECOND, Session, canonical


class Platform(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(dir=prepare_work())
        self.addCleanup(scratch.cleanup)
        self.consumer = Session(HARNESS, SECOND, Path(scratch.name) / "copy", LEXICON, "H1")

    def test_observed_route_and_order_are_independent_predictions(self):
        row = self.consumer.call("run", version="H2")
        verify = self.consumer.prediction.verify
        for key, value in (("model", "desk"), ("spent", True), ("revision", "other"),
                           ("contract_sha256", "0" * 64), ("run_id", row["trace_id"]),
                           ("feature_trace_id", "other/LX-27"),
                           ("project_id", "private"), ("verdict", "other")):
            with self.subTest(key=key), self.assertRaises(Mismatch) as exc:
                verify(0, dict(row, **{key: value}))
            self.assertNotIn("private", str(exc.exception))
        events = deepcopy(row["events"])
        events[2], events[3] = events[3], events[2]
        with self.assertRaisesRegex(Mismatch, "read.event"):
            verify(0, dict(row, events=events))
        with self.assertRaisesRegex(Mismatch, "exit_code"):
            verify(2, row)

    def test_refusal_precedes_every_read_and_call(self):
        denied = self.consumer.call("run", "approval_required", version="H2", permit=False)
        unchanged = deepcopy(denied)
        for label, field, value, expected in CONTROLS:
            with self.subTest(control=label):
                control(self.consumer.prediction, denied, field, value, expected)
        self.assertEqual(denied, unchanged)
        self.assertEqual(self.consumer.call("status")["last_run"], denied)

    def test_journal_body_and_checksum_are_both_checked(self):
        source = self.consumer.call("run")
        path = self.consumer.root / ".harness/runs" / (source["run_id"] + ".json")
        item = read_json(path)
        path.write_bytes(canonical(dict(item, checksum="0" * 64)))
        with self.assertRaisesRegex(Mismatch, "storage.checksum"):
            self.consumer.verify_storage()
        item["result"]["source_reads"] = 0
        path.write_bytes(canonical(item))
        with self.assertRaisesRegex(Mismatch, "storage.result"):
            self.consumer.verify_storage()

    def test_empty_status_in_another_root_with_same_project_id(self):
        first = self.consumer.call("run")
        other = Session(HARNESS, SECOND, self.consumer.root.parent / "another", LEXICON, "H1")
        self.assertIsNone(other.call("status")["last_run"])
        other.call("run", "replay_mismatch", replay=first["run_id"])
        self.assertEqual(self.consumer.call("status")["last_run"], first)


if __name__ == "__main__":
    unittest.main()
