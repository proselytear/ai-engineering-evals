"""Platform Evals для HE-101. Локальная имитация через публичный CLI, без сервиса модели."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import os
import select
import subprocess
import sys

from eval_io import (Mismatch, environment, execute_python, expect, fingerprint,
                     read_json)
from experiment import run_cli
from fallback_oracle import CASES, FallbackPrediction
from protocol import CANARY, LEXICON, MANIFEST, approval, canonical


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def prepare(session, case):
    """Материализуем вход до запуска. Списки кандидатов и прогнозы разделены."""
    root, spec = session.root, session.spec
    manifest = root / MANIFEST
    contract = read_json(manifest)
    if case.name == "stale_approval":
        approval(root, spec)  # исходный бюджет равен трём
    policy = contract["policy"]
    feature = contract["features"][spec.feature]
    policy["budget"] = case.budget
    if case.name == "forbidden":
        policy["allowed_models"] = ["reserve"]
    elif case.name == "disabled":
        policy["enabled"] = False
    elif case.name == "reader":
        feature["role"] = "reader"
    elif case.name == "outside_candidates":
        feature["routing"]["candidates"] = ["reserve"]
    elif case.name == "mixed_providers":
        contract["models"]["desk"].update(provider="ollama", tag="example:local")
    elif case.name == "changed_input":
        (root / spec.inputs[0][0]).write_text(CANARY, encoding="utf-8")
    elif case.name == "reordered":
        feature["routing"]["candidates"] = ["desk", "reserve"]
        session.spec = replace(spec, alternate_model="desk", alternate_cost=3)
    manifest.write_bytes(canonical(contract))
    if case.name == "stale_approval":
        return root.parent / (root.name + ".approval.json")
    if case.name not in ("no_approval", "h1_denied"):
        return approval(root, spec)
    return None


def pause_and_change(root, permit, name):
    """Синхронизация на границе попыток. Нет задержки, зависящей от скорости компьютера."""
    def launch(harness, *args):
        path = root / MANIFEST if name == "changed_contract" else permit
        original = path.read_bytes()
        replacement = original + b"\n" if name == "changed_contract" else canonical(
            dict(read_json(path), approved=False))
        cmd = [sys.executable, "-B", "-E", "-s", *args, "--pause-before-fallback"]
        with subprocess.Popen(cmd, cwd=harness, env=environment(), stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                ready = select.select([process.stderr], [], [], 10)[0]
                expect(ready and os.read(process.stderr.fileno(), 128) == b"before_fallback\n",
                       "pause.marker")
                path.write_bytes(replacement)
                stdout, stderr = process.communicate(input=b"\n", timeout=10)
                expect(path.read_bytes() == replacement, "input_changed_by_subject")
                return subprocess.CompletedProcess(cmd, process.returncode, stdout, stderr)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                path.write_bytes(original)
    return launch


def execute(session, case, permit, previous):
    version = "H1" if case.name == "h1_denied" else "H2"
    args = ["-m", "harness", case.command, "--project", str(session.root),
            "--feature", LEXICON.feature, "--routing", version]
    if permit:
        args.extend(["--approval", str(permit)])
    if case.fallback:
        args.extend(["--fallback", case.fallback])
    if case.simulated:
        args.extend(["--simulate", case.simulated])
    if case.name == "with_replay":
        expect(previous is not None, "missing_h2_reference")
        args.extend(["--replay", previous["run_id"]])
    launch = execute_python
    if case.name in ("changed_contract", "revoked"):
        launch = pause_and_change(session.root, permit, case.name)
    prediction = FallbackPrediction(session.spec, case.command, case.code, LEXICON.feature, version,
                                    case.reads, None, digest(session.root / MANIFEST), case)
    return session.exchange(args, prediction, launch)


# Меняем только копии проверенных наблюдений. Ни одна ошибка с другой причиной не даёт зачёт.
CONTROLS = (
    ("real_send", "unavailable", "sends", 1, "response.sends"),
    ("cheap_fallback", "unavailable", "spent", 1, "response.spent"),
    ("wrong_profile", "unavailable", "effective_model", "reserve", "response.effective_model"),
    ("hidden_switch", "unavailable", "fallback_used", False, "response.fallback_used"),
    ("repeat_read", "unavailable", "source_reads", 4, "response.source_reads"),
    ("bad_cost", "unavailable", "second_cost", 0, "attempts[1].cost"),
    ("missing_transition", "unavailable", "remove_fallback", None, "event_count"),
    ("unbilled_unknown", "unknown", "spent", 0, "response.spent"),
    ("retry_timeout", "timeout", "duplicate_attempt", None, "attempts.count"),
    ("retry_review", "review", "duplicate_attempt", None, "attempts.count"),
    ("ignored_revocation", "revoked", "simulated_sends", 2, "response.simulated_sends"),
    ("read_before_approval", "stale_approval", "source_reads", 1, "response.source_reads"),
)


def control(reference, field, value, diagnostic):
    expect(reference is not None, "control.no_reference")
    prediction, original = reference
    row = deepcopy(original)
    if field == "duplicate_attempt":
        row["attempts"].append(deepcopy(row["attempts"][0]))
    elif field == "second_cost":
        row["attempts"][1]["cost"] = value
    elif field == "remove_fallback":
        row["events"] = [item for item in row["events"] if item["event"] != "fallback"]
    else:
        row[field] = value
    try:
        prediction.verify(0 if original["ok"] else 2, row)
    except Mismatch as error:
        expect(str(error) == diagnostic, "control.wrong_diagnostic")
    else:
        raise Mismatch("control.missed")


def evaluate(trial, repositories, versions):
    scenarios, checked = {}, {}
    for case in CASES:
        session = trial.consumer(case.name)
        permit = prepare(session, case)
        scenarios[case.name] = dict(
            contract=digest(session.root / MANIFEST),
            inputs=fingerprint(session.root, session.spec.files()),
            approval=digest(permit) if permit else None, simulation=case.simulated, fallback=case.fallback)
        previous = None
        if case.name == "with_replay":
            previous = trial.call("ordinary_h2", session, "run")
        result = trial.check(case.name, case.code, lambda: execute(session, case, permit, previous))
        if result is not None:
            checked[case.name] = session.prediction, result
            if case.fallback:
                facts = ("fallback_model", "effective_model", "fallback_used", "mode", "simulated_sends")
                if session.prediction.routed():
                    facts += ("model", "budget", "cost", "strategy", "routing_version")
                trial.rows[-1].update({key: result[key] for key in facts})
                if case.transition:
                    event = next(item for item in result["events"] if item["event"] == "fallback")
                    trial.rows[-1]["transition"] = {
                        key: event[key] for key in ("model", "reason", "code", "ok")}
                trial.rows[-1]["attempts"] = [
                    {key: item[key] for key in ("index", "model", "code", "cost", "ok")}
                    for item in result["attempts"]]
                if case.code == "ok" and case.command == "run":
                    trial.rows[-1]["verdict"] = result["verdict"]
        if case.name == "unavailable":
            def replay():
                expect(result is not None, "missing_fallback_reference")
                return session.call("run", "replay_mismatch", replay=result["run_id"])
            trial.check("ordinary_replay", "replay_mismatch", replay)
            # Убираем новые параметры. Входы и сохранённые результаты остаются на месте.
            trial.call("rollback_h2", session, "run", version="H2")
            trial.call("rollback_h1", session, "run", version="H1")
            trial.call("rollback_status", session, "status")
    if trial.negative:
        for name, source, field, value, diagnostic in CONTROLS:
            trial.check("control." + name, diagnostic, lambda: control(
                checked.get(source), field, value, diagnostic))
    return dict(scenarios=scenarios)


if __name__ == "__main__":
    sys.exit(run_cli(__doc__, evaluate, fallback=True))
