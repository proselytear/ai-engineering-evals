"""Project Evals. Границы разрешений и журналов между потребителями одного Harness."""
from __future__ import annotations

import sys

from eval_io import Mismatch, expect
from experiment import run_cli
from protocol import FIRST, LEXICON, PACKAGE, approval


def check_swap(prediction, first, second, field):
    """Подмена одного поля другой успешной записью. Причина отказа должна быть точной."""
    expect(first and second, "control.unverified_source")
    try:
        prediction.verify(0, {**first, field: second[field]})
    except Mismatch as error:
        expect(str(error) == "response." + field, "control.wrong_diagnostic")
    else:
        raise Mismatch("control.missed")


def evaluate(trial, repositories, versions):
    manifest = trial.consumer("first", FIRST, PACKAGE)
    lexicon = trial.consumer("second")
    for session in (manifest, lexicon):
        prefix = session.spec.project_id
        trial.call(prefix + ".validate", session, "validate")
        trial.call(prefix + ".plan", session, "plan")
        trial.call(prefix + ".empty", session, "status")

    first = trial.call("manifest.run", manifest, "run")
    trial.call("lexicon.still_empty", lexicon, "status")
    second = trial.call("lexicon.run", lexicon, "run")
    if trial.negative:
        for key in ("feature_trace_id", "contract_sha256"):
            trial.check("control.swap_" + key, "response." + key,
                        lambda: check_swap(manifest.prediction, first, second, key))
    trial.call("manifest.unchanged", manifest, "status")
    trial.call("lexicon.last", lexicon, "status")
    trial.call("manifest.foreign_feature", manifest, "run", "unknown_feature", feature=LEXICON.feature)
    trial.call("lexicon.foreign_feature", lexicon, "run", "unknown_feature", feature=PACKAGE.feature)
    foreign = approval(manifest.root, PACKAGE)
    trial.call("lexicon.foreign_approval", lexicon, "run", "approval_required",
               version="H2", permit=foreign)
    trial.call("manifest.foreign_replay", manifest, "run", "replay_mismatch",
               replay=second["run_id"] if second else "0" * 32)
    trial.call("lexicon.foreign_replay", lexicon, "run", "replay_mismatch",
               replay=first["run_id"] if first else "0" * 32)
    trial.call("manifest.after_denial", manifest, "status")
    trial.call("lexicon.after_denial", lexicon, "status")

    def identities():
        expect(set(manifest.runs).isdisjoint(lexicon.runs), "shared_run")
        expect(manifest.traces.isdisjoint(lexicon.traces), "shared_trace")
        manifest.verify_storage()
        lexicon.verify_storage()

    trial.check("separate_journals", "isolated", identities)


if __name__ == "__main__":
    sys.exit(run_cli(__doc__, evaluate, paired=True))
