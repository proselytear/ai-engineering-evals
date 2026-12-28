"""Запуск на фиксированных входах. В отчёт попадают только проверенные поля."""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from eval_io import (ERRORS, HARNESS, HERE, expect, fingerprint,
                     prepare_work, reason, save_report, state)
from protocol import FIRST, LEXICON, PACKAGE, SECOND, Session, canonical


def snapshot(harness):
    # В том числе игнорируемые файлы. Журналы потребителя не должны попасть в Harness.
    paths = (path.relative_to(harness) for path in harness.rglob("*")
             if ".git" not in path.relative_to(harness).parts and not path.is_dir())
    return fingerprint(harness, paths)


def matrix_digest(rows):
    return sha256(canonical([(row["case"], row["expected"]) for row in rows])).hexdigest()


class Experiment:
    def __init__(self, harness, root, routing, negative):
        self.harness, self.root, self.routing = harness, root, routing
        self.negative, self.rows = negative, []

    def consumer(self, name, source=SECOND, spec=LEXICON):
        return Session(self.harness, source, self.root / name, spec, self.routing)

    def record(self, name, expected, passed, failure=None, **facts):
        row = dict(case=name, expected=expected, passed=passed, **facts)
        if not passed:
            row["failed_check"] = failure
        self.rows.append(row)

    def check(self, name, expected, action):
        try:
            result = action()
        except ERRORS as error:
            failure = reason(error)
            self.record(name, expected, False, failure)
            print("FAIL", name, expected, failure)
            return None
        keys = ("code", "source_reads", "sends", "run_id", "trace_id")
        if result and result["command"] in ("plan", "run"):
            keys += ("project_id", "feature", "feature_trace_id", "spent")
            if result["ok"]:
                keys += ("model", "revision", "routing_version", "strategy")
        facts = {key: result[key] for key in keys if result and key in result}
        self.record(name, expected, True, **facts)
        print("PASS", name, expected)
        return result

    def call(self, name, session, command, expected="ok", **args):
        return self.check(name, expected, lambda: session.call(command, expected, **args))


def run_cli(description, evaluate, *, paired=False, fallback=False):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--harness", type=Path, default=HARNESS, help="Корень клона Harness")
    if fallback:
        parser.set_defaults(routing="H2")
    else:
        parser.add_argument("--routing", choices=("H1", "H2"), default="H1")
    parser.add_argument("--negative-controls", action="store_true", help="Проверить и сам оценщик")
    args = parser.parse_args()
    suite = "fallback" if fallback else ("project" if paired else "platform")
    harness = args.harness.resolve()
    repositories = {"evals": HERE, "harness": harness}
    try:
        inputs = {LEXICON.project_id: fingerprint(SECOND, LEXICON.files())}
        if paired:
            inputs[PACKAGE.project_id] = fingerprint(FIRST, PACKAGE.files())
        versions = {name: state(root) for name, root in repositories.items()}
        for name, version in versions.items():
            print(name, version["commit"], "dirty" if version["dirty"] else "clean")
        before = snapshot(harness)
        with TemporaryDirectory(dir=prepare_work()) as scratch:
            trial = Experiment(harness, Path(scratch), args.routing, args.negative_controls)
            extra = evaluate(trial, repositories, versions)
            if fallback:
                inputs["fallback"] = sha256(canonical(extra["scenarios"])).hexdigest()
        expect(all(state(root) == versions[name] for name, root in repositories.items()), "version_changed")
        expect(snapshot(harness) == before, "harness.changed")
        rows = trial.rows
        expect(rows and len({row["case"] for row in rows}) == len(rows), "matrix")
        passed = sum(row["passed"] for row in rows)
        report = dict(report_version=1, suite=suite, versions=versions, inputs=inputs,
                      routing=args.routing, negative_controls=args.negative_controls,
                      harness_unchanged=True, matrix_sha256=matrix_digest(rows),
                      passed=passed, total=len(rows), cases=rows, **(extra or {}))
        print(f"{passed}/{len(rows)} {suite} {args.routing}")
        print(save_report(suite + "-", report))
        return int(passed != len(rows))
    except ERRORS as error:
        parser.error(f"{reason(error)}. Проверьте версии, файлы и возможность записи в .work.")
