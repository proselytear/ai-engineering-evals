"""Isolation controls use observations already verified on the public CLI."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from eval_io import HARNESS, Mismatch, prepare_work
from project_evals import check_swap
from protocol import FIRST, LEXICON, PACKAGE, SECOND, Session, approval


class Projects(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(dir=prepare_work())
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.manifest = Session(HARNESS, FIRST, root / "first", PACKAGE, "H2")
        self.lexicon = Session(HARNESS, SECOND, root / "second", LEXICON, "H2")

    def test_foreign_response_detected_without_touching_records(self):
        first, second = self.manifest.call("run"), self.lexicon.call("run")
        before = deepcopy(first)
        for key in ("feature_trace_id", "contract_sha256"):
            with self.subTest(key=key):
                check_swap(self.manifest.prediction, first, second, key)
                with self.assertRaisesRegex(Mismatch, "control.missed"):
                    check_swap(self.manifest.prediction, first, first, key)
        self.assertEqual(before, first)
        self.manifest.verify_storage()
        self.lexicon.verify_storage()

    def test_each_approval_is_scoped_to_one_consumer(self):
        for own, other in ((self.manifest, self.lexicon), (self.lexicon, self.manifest)):
            permit = approval(other.root, other.spec)
            refusal = own.call("run", "approval_required", permit=permit)
            self.assertEqual(refusal["source_reads"], 0)
            self.assertEqual(refusal["spent"], 0)
            self.assertNotIn(refusal["run_id"], other.runs)

    def test_routes_are_predicted_per_consumer(self):
        for client, expected in ((self.manifest, (("standard", 2), ("light", 1))),
                                 (self.lexicon, (("desk", 3), ("reserve", 1)))):
            for version, choice in zip(("H1", "H2"), expected, strict=True):
                row = client.call("run", version=version)
                self.assertEqual((row["model"], row["spent"]), choice)


if __name__ == "__main__":
    unittest.main()
