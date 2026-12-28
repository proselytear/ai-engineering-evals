"""Platform Evals. Проверяем CLI, журнал и отказы без прикладного проекта."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import sys

from eval_io import Mismatch, expect, read_json
from experiment import run_cli
from protocol import CANARY, LEXICON, MANIFEST, approval, canonical


# Каждый контроль меняет одно наблюдение после успешной проверки исходной записи.
CONTROLS = (
    ("foreign_project", "project_id", "other", "response.project_id"),
    ("deny_with_read", "source_reads", 1, "response.source_reads"),
    ("deny_with_send", "sends", 1, "response.sends"),
    ("deny_with_spend", "spent", 1, "response.spent"),
    ("deny_as_ok", "ok", True, "response.ok"),
    ("missing_events", "events", [], "event_count"),
    ("wrong_reason", "code", "ok", "response.code"),
)


def control(prediction, original, field, value, expected):
    expect(original is not None, "control.unverified_source")
    altered = deepcopy(original)
    altered[field] = value
    try:
        prediction.verify(2, altered)
    except Mismatch as error:
        expect(str(error) == expected, "control.wrong_diagnostic")
    else:
        raise Mismatch("control.missed")


def mutate_contract(session, path, value):
    """Только входной JSON собственного временного потребителя."""
    manifest = session.root / MANIFEST
    contract = read_json(manifest)
    parent = contract
    for part in path[:-1]:
        parent = parent[part]
    parent[path[-1]] = value
    manifest.write_bytes(canonical(contract))


def evaluate(trial, repositories, versions):
    main = trial.consumer("primary")
    trial.call("contract", main, "validate")
    trial.call("initial", main, "status")
    trial.call("default_h1", main, "plan", version="default")
    trial.call("preview", main, "plan")
    trial.call("no_plan_writes", main, "status")
    success = trial.call("run", main, "run")
    trial.call("journal", main, "status")
    previous = success["run_id"] if success else "0" * 32
    trial.call("repeat", main, "run", replay=previous)
    trial.call("unknown_replay", main, "run", "replay_mismatch", replay="f" * 32)
    trial.call("unknown_feature", main, "run", "unknown_feature", feature="XX-99")
    trial.call("after_refusal", main, "status")
    trial.call("no_approval", main, "run", "approval_required", version="H2", permit=False)
    for name, changes in (("self_review", {"reviewer": "WRITER"}),
                          ("stale_approval", {"contract_sha256": "0" * 64}),
                          ("withdrawn", {"approved": False})):
        permit = approval(main.root, LEXICON, **changes)
        trial.call(name, main, "run", "approval_required", version="H2", permit=permit)
    trial.call("rollback", main, "run", version="H1")
    (main.root / LEXICON.inputs[0][0]).write_text(CANARY, encoding="utf-8")
    trial.call("stale_replay_input", main, "run", "digest_mismatch", reads=1, replay=previous)
    # Не даём приоритету случайно совпасть с выбором самого дешёвого профиля.
    priority = trial.consumer("priority")
    feature = ("features", LEXICON.feature)
    mutate_contract(priority, feature + ("routing", "candidates"), ["desk", "reserve"])
    # H2 приоритетного маршрута после перестановки должен выбрать desk.
    priority.spec = replace(LEXICON, alternate_model="desk", alternate_cost=3)
    trial.call("priority_order", priority, "run", version="H2")

    for name, path, value, expected in (
        ("schema", ("schema_version",), 9, "unsupported_version"),
        ("policy_version", ("policy", "version"), 9, "unsupported_version"),
        ("unknown_field", ("extra",), True, "invalid_contract"),
        ("outside", feature + ("inputs", 0, "path"), "../outside.txt", "unsafe_path"),
        ("disabled", ("policy", "enabled"), False, "disabled"),
        ("draft", feature + ("approved",), False, "not_approved"),
        ("no_verify", ("policy", "allowed_tools"), ["read"], "tool_denied"),
        ("no_model", ("policy", "allowed_models"), [], "model_denied"),
        ("over_budget", ("policy", "budget"), 0, "budget_exceeded"),
    ):
        session = trial.consumer(name)
        mutate_contract(session, path, value)
        invalid = expected in ("invalid_contract", "unsupported_version", "unsafe_path")
        refusal = trial.call(name, session, "validate" if invalid else "run", expected)
        if trial.negative and name == "over_budget":
            for label, field, value, diagnostic in CONTROLS:
                trial.check("control." + label, diagnostic, lambda: control(
                    session.prediction, refusal, field, value, diagnostic))
    for index, (path, _) in enumerate(LEXICON.inputs):
        changed = trial.consumer(f"changed-{index}")
        (changed.root / path).write_text(CANARY, encoding="utf-8")
        trial.call(f"changed_input_{index}", changed, "run", "digest_mismatch", reads=index + 1)


if __name__ == "__main__":
    sys.exit(run_cli(__doc__, evaluate))
