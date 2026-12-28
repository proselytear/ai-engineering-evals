"""Сравнение двух отчётов одного набора Evals при замене версии Harness или маршрута."""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
import re
import sys

from eval_io import ERRORS, expect, read_json, reason, save_report
from experiment import matrix_digest
from protocol import canonical


def validate(report):
    expect(report["report_version"] == 1 and report["harness_unchanged"] is True, "report")
    suite = report["suite"]
    expect(suite in ("platform", "project", "fallback"), "suite")
    expect(report["routing"] in ("H1", "H2"), "routing")
    expect(type(report["negative_controls"]) is bool, "controls")
    versions = report["versions"]
    products = {"evals", "harness"}
    expect(versions.keys() == products, "products")
    for item in versions.values():
        expect(re.fullmatch("[0-9a-f]{40}", item["commit"])
               and re.fullmatch("[0-9a-f]{64}", item["tree"])
               and type(item["dirty"]) is bool, "version")
    expected_inputs = {"lexicon"}
    if suite == "project":
        expected_inputs.add("manifest")
    if suite == "fallback":
        expected_inputs.add("fallback")
        expect(report["routing"] == "H2", "fallback_routing")
        digest = sha256(canonical(report["scenarios"])).hexdigest()
        expect(report["inputs"]["fallback"] == digest, "scenarios_changed")
    expect(set(report["inputs"]) == expected_inputs, "inputs")
    expect(all(re.fullmatch("[0-9a-f]{64}", value) for value in report["inputs"].values()), "inputs")
    rows = report["cases"]
    expect(matrix_digest(rows) == report["matrix_sha256"], "matrix_sha256")
    expect(type(rows) is list and rows and len(rows) == report["total"], "total")
    expect(len({row["case"] for row in rows}) == len(rows), "duplicate_case")
    for row in rows:
        expect(re.fullmatch("[a-zA-Z0-9_.-]+", row["case"]), "case_name")
        expect(type(row["passed"]) is bool, "case_status")
        if not row["passed"]:
            expect(re.fullmatch(r"[a-zA-Z0-9_.\[\]-]+", row["failed_check"]), "failed_check")
    expect(sum(row["passed"] for row in rows) == report["passed"], "passed")


def summarize(report):
    rows = {row["case"]: row for row in report["cases"]}
    # Считаем только первый успешный run на каждом проекте. Опыты с отказом вынесены отдельно.
    principal = {"platform": ("run",), "project": ("manifest.run", "lexicon.run"),
                 "fallback": ("unavailable",)}[report["suite"]]
    failed = {name: row["failed_check"] for name, row in rows.items() if not row["passed"]}
    spent = None
    if not failed:
        amounts = [rows[name]["spent"] for name in principal]
        expect(all(type(value) is int and value > 0 for value in amounts), "spent")
        spent = sum(amounts)
    return dict(harness=report["versions"]["harness"], routing=report["routing"],
                passed=report["passed"], failures=failed, primary_run_points=spent)


def compare(base, candidate):
    for report in (base, candidate):
        validate(report)
    for key in ("suite", "inputs", "negative_controls", "matrix_sha256"):
        expect(base[key] == candidate[key], key + "_changed")
    expect(base["versions"]["evals"] == candidate["versions"]["evals"], "evals_changed")
    different_source = base["versions"]["harness"] != candidate["versions"]["harness"]
    expect(not different_source or base["routing"] == candidate["routing"], "two_changes")
    before, after = summarize(base), summarize(candidate)
    old, new = before["failures"].keys(), after["failures"].keys()
    return dict(suite=base["suite"], evals=base["versions"]["evals"], inputs=base["inputs"],
                matrix_sha256=base["matrix_sha256"],
                total=base["total"], negative_controls=base["negative_controls"],
                baseline=before, candidate=after, regressions=sorted(new - old),
                recovered=sorted(old - new), still_failing=sorted(new & old))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    try:
        result = compare(read_json(args.baseline), read_json(args.candidate))
        for name in ("baseline", "candidate"):
            part = result[name]
            cost = part["primary_run_points"]
            print(name, part["harness"]["commit"], part["routing"],
                  f"{part['passed']}/{result['total']}", "primary_run_points", cost if cost else "n/a")
        for group in ("regressions", "recovered", "still_failing"):
            print(group, *result[group])
        print(save_report("compare-", result))
        return int(bool(result["candidate"]["failures"]))
    except ERRORS as error:
        parser.error(f"Отчёты несопоставимы ({reason(error)}). Сверьте версии, режимы и входы.")


if __name__ == "__main__":
    sys.exit(main())
