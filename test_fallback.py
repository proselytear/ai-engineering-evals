"""Проверки независимого оценщика HE-101. Кандидат и действующая модель не нужны."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from compare import compare
from eval_io import Mismatch, parse, prepare_work, read_json
from experiment import Experiment, matrix_digest
from fallback_evals import CONTROLS, control, digest, prepare
from fallback_oracle import CASES, FallbackPrediction
from protocol import LEXICON, MANIFEST, canonical


def selected(name):
    return next(case for case in CASES if case.name == name)


def example():
    """Самостоятельный пример ответа с двумя обращениями, без запуска проверяемого кода."""
    row = dict(schema_version=1, harness_version="1.1.0", command="run", ok=True, code="ok",
               project_id="lexicon", feature="LX-27", feature_trace_id="lexicon/LX-27",
               trace_id="a" * 32, run_id="b" * 32, contract_sha256="c" * 64, revision="ru3",
               role="worker", tools=["read", "verify"], model="reserve", provider="offline",
               cost=1, policy_version=1, routing_version="H2", strategy="priority", budget=4,
               source_reads=2, sends=0, simulated_sends=2, spent=4, fallback_model="desk",
               effective_model="desk", mode="simulation", fallback_used=True, verdict="verified")
    attempts = [dict(index=0, model="reserve", code="model_unavailable", ok=False, cost=1),
                dict(index=1, model="desk", code="ok", ok=True, cost=3)]
    events = [dict(event="policy", ok=True), dict(event="route", ok=True, model="reserve"),
              dict(event="read", ok=True, input_index=0), dict(event="verify", ok=True, input_index=0),
              dict(event="read", ok=True, input_index=1), dict(event="verify", ok=True, input_index=1),
              dict(event="attempt", **attempts[0]),
              dict(event="fallback", ok=True, code="ok", reason="model_unavailable", model="desk"),
              dict(event="attempt", **attempts[1]), dict(event="finish", ok=True, code="ok")]
    for index, event in enumerate(events, 1):
        event.update(at_ns=index, span_id=f"{index:016x}")
        if event["event"] == "attempt":
            event.update(duration_ns=1)
            attempts[event["index"]].update(duration_ns=1, span_id=event["span_id"])
    row.update(attempts=attempts, events=events)
    prediction = FallbackPrediction(LEXICON, "run", "ok", "LX-27", "H2", 2, None, "c"*64,
                                    selected("unavailable"))
    return prediction, row


class Fallback(unittest.TestCase):
    def test_controls_require_the_expected_diagnostic_and_preserve_sources(self):
        prediction, row = example()
        unchanged = deepcopy(row)
        prediction.verify(0, row)
        self.assertEqual(len({entry[0] for entry in CONTROLS}), 12)
        for label, source, field, value, diagnostic in CONTROLS:
            with self.subTest(control=label):
                if source == "unavailable":
                    control((prediction, row), field, value, diagnostic)
                with self.assertRaisesRegex(Mismatch, "no_reference"):
                    control(None, field, value, diagnostic)
        self.assertEqual(row, unchanged)
        with self.assertRaisesRegex(Mismatch, "wrong_diagnostic"):
            control((prediction, row), "spent", 1, "response.sends")

    def test_crossed_attempts_and_extra_charges(self):
        prediction, row = example()
        for key, bad in (("cost", True), ("span_id", "a" * 16),
                         ("duration_ns", -1), ("index", 1), ("code", "ok")):
            altered = deepcopy(row)
            altered["attempts"][0][key] = bad
            with self.subTest(key=key), self.assertRaises(Mismatch):
                prediction.verify(0, altered)
        for index, key, bad in ((7, "reason", "model_timeout"), (7, "model", "reserve"),
                                (6, "cost", 0), (8, "duration_ns", 2)):
            altered = deepcopy(row)
            altered["events"][index][key] = bad
            with self.subTest(event=index, key=key), self.assertRaises(Mismatch):
                prediction.verify(0, altered)
        with self.assertRaisesRegex(Mismatch, "exit_code"):
            prediction.verify(2, row)

    def test_denial_after_first_attempt_differs_from_early_denial(self):
        for early, late in (("no_primary_budget", "budget"), ("stale_approval", "revoked")):
            before, after = selected(early), selected(late)
            self.assertEqual(before.code, after.code)
            self.assertEqual((before.attempts, before.spent, before.reads), ((), 0, 0))
            self.assertEqual((after.attempts, after.spent, after.reads), (("model_unavailable",), 1, 2))

    def test_altered_contract_does_not_inherit_approval(self):
        with TemporaryDirectory(dir=prepare_work()) as scratch:
            trial = Experiment(None, Path(scratch), "H2", False)
            for name in ("stale_approval", "unavailable"):
                session = trial.consumer(name)
                path = prepare(session, selected(name))
                self.assertNotIn(session.root, path.parents)
                self.assertEqual(read_json(path)["contract_sha256"] == digest(session.root / MANIFEST),
                                 name == "unavailable")

    def test_compare_rejects_input_drift_even_when_counts_match(self):
        scenarios = {"unavailable": {"contract": "c" * 64}}
        rows = [dict(case="unavailable", expected="ok", spent=4, passed=True)]
        product = dict(commit="a" * 40, tree="b" * 64, dirty=False)
        inputs = dict(lexicon="a" * 64, fallback=sha256(canonical(scenarios)).hexdigest())
        first = dict(report_version=1, suite="fallback", routing="H2", negative_controls=False,
                     versions=dict(harness=product, evals=product), scenarios=scenarios, inputs=inputs,
                     harness_unchanged=True, matrix_sha256=matrix_digest(rows), passed=1, total=1, cases=rows)
        second = deepcopy(first)
        self.assertEqual(compare(first, second)["candidate"]["primary_run_points"], 4)
        second["scenarios"]["unavailable"]["contract"] = "d" * 64
        with self.assertRaisesRegex(Mismatch, "scenarios_changed"):
            compare(first, second)
        second["inputs"]["fallback"] = sha256(canonical(second["scenarios"])).hexdigest()
        with self.assertRaisesRegex(Mismatch, "inputs_changed"):
            compare(first, second)

    def test_missing_cli_option_is_not_inferred_from_arbitrary_failure(self):
        prediction, _ = example()
        for code, row, expected in (
                (2, [], "response.format"),
                (1, dict(ok=False, code="invalid_arguments"), "cli.malformed_refusal"),
                (2, dict(ok=False, code="invalid_arguments"), "cli.invalid_arguments")):
            with self.subTest(code=code, row=row), self.assertRaises(Mismatch) as failure:
                prediction.verify(code, row)
            self.assertEqual(str(failure.exception), expected)

    def test_duplicate_attempt_fields_do_not_overwrite_observations(self):
        with self.assertRaisesRegex(Mismatch, "duplicate_field"):
            parse('{"attempts":[{"code":"model_timeout","code":"ok"}]}')


if __name__ == "__main__":
    unittest.main()
