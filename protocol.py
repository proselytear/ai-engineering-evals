"""Независимые прогнозы для публичного CLI Harness и журналов schema_version=1."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from eval_io import (HERE, equal_fields, execute_python, expect, fingerprint,
                     parse, read_json, uid)

CANARY = "PRIVATE_INPUT_CANARY"
MANIFEST = ".harness/project.json"
FIRST = HERE / "fixtures/first"
SECOND = HERE / "fixtures/second"


@dataclass(frozen=True)
class Consumer:
    project_id: str
    feature: str
    revision: str
    role: str
    inputs: tuple[tuple[str, str], ...]
    fixed_model: str
    fixed_cost: int
    strategy: str
    alternate_model: str
    alternate_cost: int

    def route(self, version):
        if version == "H1":
            return "fixed", self.fixed_model, self.fixed_cost
        return self.strategy, self.alternate_model, self.alternate_cost

    def files(self):
        return [MANIFEST, *(name for name, digest in self.inputs)]


PACKAGE = Consumer(
    "manifest", "MF-21", "r3", "reviewer",
    (("checks/manifest.txt", "7d85426bb1054e3742b84ce7e49658ba7374bda0ca6621ec597f48c4a49cb1e0"),),
    "standard", 2, "economy", "light", 1)

LEXICON = Consumer(
    "lexicon", "LX-27", "ru3", "worker",
    (("source/terms.tsv", "8dfb55f83c135652f1ae91df12c561f81a3598ccd0126579fce1437002d29ed7"),
     ("rules/language.md", "eeb47fb44a69f960a26f6612a64b3c3772ceaa3276d008c8f4c661f1bd53fde6")),
    "desk", 3, "priority", "reserve", 1)


def canonical(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def stage(source, root, spec):
    """Только разрешённые документы. Не переносим код, прежние журналы или ответы Evals."""
    for name in spec.files():
        path = source / name
        expect(path.resolve() == path and path.is_file(), "fixture.path")
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
    for name, digest in spec.inputs:
        expect(sha256((root / name).read_bytes()).hexdigest() == digest, "fixture.input")
    contract = read_json(root / MANIFEST)
    equal_fields(contract, dict(schema_version=1, project_id=spec.project_id), "fixture")
    expected = [dict(path=path, sha256=value) for path, value in spec.inputs]
    equal_fields(contract["features"][spec.feature], dict(inputs=expected), "fixture.feature")


def approval(root, spec, **changes):
    """Синтетическое разрешение для опыта. К тестируемой команде approval не обращаемся."""
    path = root.parent / (root.name + ".approval.json")
    data = dict(schema_version=1, project_id=spec.project_id, feature=spec.feature,
                contract_sha256=sha256((root / MANIFEST).read_bytes()).hexdigest(),
                author="writer", reviewer="auditor", approved=True)
    data.update(changes)
    path.write_bytes(canonical(data))
    return path


@dataclass(frozen=True)
class Prediction:
    spec: Consumer
    command: str
    code: str
    feature: str | None
    version: str
    reads: int
    replay: str | None
    contract_digest: str

    def routed(self):
        return self.code in ("ok", "digest_mismatch", "replay_mismatch")

    def events(self):
        steps = []
        if self.command in ("plan", "run"):
            routed = self.routed()
            steps.append(dict(event="policy", ok=routed))
            if routed:
                steps.append(dict(event="route", ok=True, model=self.spec.route(self.version)[1]))
            for index in range(self.reads):
                valid = self.code != "digest_mismatch" or index < self.reads - 1
                steps.append(dict(event="read", input_index=index, ok=True))
                steps.append(dict(event="verify", input_index=index, ok=valid))
            if self.replay and self.code in ("ok", "replay_mismatch"):
                steps.append(dict(event="replay", ok=self.code == "ok"))
        steps.append(dict(event="finish", ok=self.code == "ok", code=self.code))
        return steps

    def verify(self, exit_code, row):
        success = self.code == "ok"
        expect(exit_code == (0 if success else 2), "exit_code")
        feature_trace = f"{self.spec.project_id}/{self.feature}" if self.feature else None
        equal_fields(row, dict(schema_version=1, command=self.command, ok=success,
                               feature_trace_id=feature_trace, code=self.code,
                               feature=self.feature, source_reads=self.reads,
                               sends=0), "response")
        expect(isinstance(row.get("harness_version"), str) and row["harness_version"], "version")
        expect(uid(row.get("trace_id")), "trace_id")
        if self.command == "run":
            expect(uid(row.get("run_id")) and row["run_id"] != row["trace_id"], "run_id")
        else:
            equal_fields(row, {"run_id": None}, "response")
        if self.command != "validate" or success:
            equal_fields(row, dict(project_id=self.spec.project_id,
                                   contract_sha256=self.contract_digest), "response")
        steps = self.events()
        events = row.get("events")
        expect(type(events) is list and len(events) == len(steps), "event_count")
        previous, spans = 0, set()
        for index, (observed, expected) in enumerate(zip(events, steps, strict=True)):
            label = f"events[{index}].{expected['event']}"
            equal_fields(observed, expected, label)
            timestamp, span = observed.get("at_ns"), observed.get("span_id")
            expect(type(timestamp) is int and timestamp >= previous, label + ".time")
            expect(uid(span, 16) and span not in spans, label + ".span")
            previous = timestamp
            spans.add(span)
        if any(step["event"] == "route" for step in steps):
            strategy, model, cost = self.spec.route(self.version)
            equal_fields(row, dict(revision=self.spec.revision, role=self.spec.role,
                                   tools=["read", "verify"], model=model, provider="offline",
                                   cost=cost, policy_version=1, routing_version=self.version,
                                   strategy=strategy), "route")
        elif self.command in ("run", "plan"):
            expect(not any(row.get(key) for key in ("model", "provider", "cost")), "denied_route")
        self.verify_effect(row)

    def verify_effect(self, row):
        if self.command in ("run", "plan"):
            success = self.code == "ok"
            charge = success and self.command == "run" and not self.replay
            spent = self.spec.route(self.version)[2] if charge else 0
            if success and self.command == "run":
                equal_fields(row, dict(verdict="verified"), "response")
                if self.replay:
                    equal_fields(row, dict(replay_of=self.replay), "response")
            equal_fields(row, dict(spent=spent), "response")


class Session:
    """Сверяем ответы нескольких независимых процессов с диском одного временного проекта."""

    def __init__(self, harness: Path, source: Path, root: Path, spec: Consumer, version: str):
        self.harness, self.root, self.spec, self.version = harness, root, spec, version
        self.runs, self.traces = {}, set()
        stage(source, root, spec)

    def verify_storage(self):
        storage = self.root / ".harness/runs"
        expect(storage.resolve() == storage, "storage.path")
        names = {path.name for path in storage.iterdir()} if storage.exists() else set()
        expect(names == {key + ".json" for key in self.runs}, "storage.runs")
        for run, row in self.runs.items():
            path = storage / (run + ".json")
            expect(path.resolve() == path and path.is_file(), "storage.file")
            item = read_json(path)
            expect(CANARY.encode() not in canonical(item), "storage.disclosure")
            expect(canonical(item["result"]) == canonical(row), "storage.result")
            expect(item.get("checksum") == sha256(canonical(row)).hexdigest(), "storage.checksum")

    def call(self, command, code="ok", *, version=None, permit=True, feature=None,
             reads=None, replay=None):
        target = None
        version = version or self.version
        args = ["-m", "harness", command, "--project", str(self.root)]
        if command in ("run", "plan"):
            target = feature or self.spec.feature
            args.extend(["--feature", target])
            if version == "default":
                version = "H1"
            else:
                args.extend(["--routing", version])
            if version == "H2" and permit:
                path = approval(self.root, self.spec) if permit is True else permit
                args.extend(["--approval", str(path)])
        if replay:
            args.extend(["--replay", replay])
        if reads is None:
            reads = len(self.spec.inputs) if command == "run" and code == "ok" else 0
        digest = sha256((self.root / MANIFEST).read_bytes()).hexdigest()
        prediction = Prediction(self.spec, command, code, target, version, reads, replay, digest)
        return self.exchange(args, prediction)

    def exchange(self, args, prediction, launch=execute_python):
        command = prediction.command
        before = fingerprint(self.root, self.spec.files())
        proc = launch(self.harness, *args)
        expect(len(proc.stdout) <= 65536 and len(proc.stdout.splitlines()) == 1, "stdout")
        row = parse(proc.stdout)
        expect(CANARY.encode() not in canonical(row) + proc.stderr, "output.disclosure")
        prediction.verify(proc.returncode, row)
        expect(before == fingerprint(self.root, self.spec.files()), "project.changed")
        expect(row["trace_id"] not in self.traces, "trace_reuse")
        self.traces.add(row["trace_id"])
        if command == "run":
            expect(row["run_id"] not in self.runs, "run_reuse")
            self.runs[row["run_id"]] = row
        if command == "status":
            equal_fields(row, dict(runs=len(self.runs)), "status")
            last = next(reversed(self.runs.values()), None)
            expect(canonical(row["last_run"]) == canonical(last), "status.last_run")
        self.verify_storage()
        self.prediction = prediction
        return row
