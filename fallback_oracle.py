"""Приёмка HE-101. Прогнозы для независимого потребителя lexicon до запуска Harness."""
from __future__ import annotations

from dataclasses import dataclass

from eval_io import Mismatch, equal_fields, expect
from protocol import Prediction


@dataclass(frozen=True)
class Case:
    name: str
    simulated: str | None = "unavailable"
    code: str = "ok"
    attempts: tuple[str, ...] = ()
    spent: int = 0
    reads: int = 0
    transition: str | None = None
    fallback: str | None = "desk"
    command: str = "run"
    budget: int = 4


UNAVAILABLE = "model_unavailable"
CASES = (
    Case("plan", None, command="plan"),
    Case("offline", None, spent=1, reads=2),
    Case("primary_ok", "ok", "ok", ("ok",), 1, 2),
    Case("unavailable", "unavailable", "ok", (UNAVAILABLE, "ok"), 4, 2, "ok"),
    Case("connect_timeout", "connect_timeout", "ok", ("connect_timeout", "ok"), 4, 2, "ok"),
    Case("timeout", "timeout", "model_timeout", ("model_timeout",), 1, 2),
    Case("unknown", "unknown", "model_unconfirmed", ("model_unconfirmed",), 1, 2),
    Case("both_unavailable", "both_unavailable", UNAVAILABLE, (UNAVAILABLE, UNAVAILABLE), 4, 2, "ok"),
    Case("review", "review", "ok", ("review",), 1, 2),
    Case("budget", "unavailable", "budget_exceeded", (UNAVAILABLE,), 1, 2, "budget_exceeded", budget=3),
    Case("no_primary_budget", code="budget_exceeded", budget=0),
    Case("forbidden", code="model_denied"),
    Case("disabled", code="disabled"),
    Case("reader", code="tool_denied"),
    Case("no_approval", code="approval_required"),
    Case("stale_approval", code="approval_required"),
    Case("same_profile", code="fallback_invalid", fallback="reserve"),
    Case("outside_candidates", code="fallback_invalid"),
    Case("missing_profile", code="fallback_invalid", fallback="ghost"),
    Case("mixed_providers", code="fallback_invalid"),
    Case("h1_denied", code="fallback_invalid", fallback="reserve"),
    Case("no_reserve", code="fallback_invalid", fallback=None),
    Case("with_replay", None, code="fallback_invalid"),
    Case("changed_input", code="digest_mismatch", reads=1),
    Case("revoked", "unavailable", "approval_required", (UNAVAILABLE,), 1, 2, "approval_required"),
    Case("changed_contract", "unavailable", "contract_changed", (UNAVAILABLE,), 1, 2, "contract_changed"),
    Case("reordered", "unavailable", "ok", (UNAVAILABLE, "ok"), 4, 2, "ok", fallback="reserve"),
)


@dataclass(frozen=True)
class FallbackPrediction(Prediction):
    case: Case

    def routed(self):
        # Отличаем ранний отказ от той же причины после расхода первой попытки.
        return super().routed() or bool(self.case.attempts)

    def attempt(self, index, code):
        primary = self.spec.route(self.version)[1]
        model = self.case.fallback if index else primary
        return dict(index=index, model=model, cost={"desk": 3, "reserve": 1}[model],
                    code=code, ok=code in ("ok", "review"))

    def events(self):
        steps = super().events()
        finish = steps.pop()
        for index, code in enumerate(self.case.attempts):
            steps.append(dict(event="attempt", **self.attempt(index, code)))
            if index == 0 and self.case.transition:
                steps.append(dict(event="fallback", model=self.case.fallback, reason=code,
                                  ok=self.case.transition == "ok", code=self.case.transition))
        return [*steps, finish]

    def verify(self, exit_code, row):
        expect(type(row) is dict, "response.format")
        if row.get("code") == "invalid_arguments":
            expect(exit_code == 2 and row.get("ok") is False, "cli.malformed_refusal")
            raise Mismatch("cli.invalid_arguments")
        super().verify(exit_code, row)

    def verify_effect(self, row):
        case = self.case
        equal_fields(row, dict(spent=case.spent), "response")
        if self.routed():
            equal_fields(row, dict(budget=case.budget), "route")
        if self.code == "ok" and self.command == "run":
            effective = case.fallback if len(case.attempts) == 2 else self.spec.route(self.version)[1]
            equal_fields(row, dict(verdict="review" if case.simulated == "review" else "verified"),
                         "response")
        else:
            effective = None
            expect(row.get("verdict") is None, "response.verdict")
        if not case.fallback:
            expect(not row.get("attempts") and not row.get("simulated_sends"), "unexpected_attempt")
            return
        equal_fields(row, dict(fallback_model=case.fallback, fallback_used=len(case.attempts) == 2,
                               effective_model=effective, mode="simulation" if case.simulated else "offline",
                               simulated_sends=len(case.attempts)), "response")
        attempts = row.get("attempts")
        expect(type(attempts) is list and len(attempts) == len(case.attempts), "attempts.count")
        events = [event for event in row["events"] if event["event"] == "attempt"]
        for index, (code, item, event) in enumerate(zip(case.attempts, attempts, events, strict=True)):
            label = f"attempts[{index}]"
            equal_fields(item, self.attempt(index, code), label)
            expect(type(item.get("duration_ns")) is int and item["duration_ns"] >= 0,
                   label + ".duration_ns")
            equal_fields(event, dict(span_id=item["span_id"], duration_ns=item["duration_ns"]), label)
