"""Общий транспорт оценщиков. Стандартная библиотека Python 3.11+."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

HERE = Path(__file__).resolve().parent
HARNESS = HERE.parent / "ai-engineering-harness"
WORK = HERE / ".work"


class Mismatch(Exception):
    """Сообщения содержат только имена проверок."""


def expect(ok, name):
    if not ok:
        raise Mismatch(name)


ERRORS = (Mismatch, OSError, AttributeError, KeyError, TypeError, ValueError,
          RecursionError, subprocess.SubprocessError)


def reason(error):
    # Ошибки разбора, stdout, stderr и значения полей могут содержать частные данные.
    return str(error) if isinstance(error, Mismatch) else type(error).__name__


def unique_fields(items):
    result = dict(items)
    expect(len(result) == len(items), "duplicate_field")
    return result


def invalid_number(_):
    raise Mismatch("invalid_number")


def parse(raw):
    return json.loads(raw, object_pairs_hook=unique_fields, parse_constant=invalid_number)


def read_json(path):
    return parse(path.read_text(encoding="utf-8"))


def environment():
    keys = ("PATH", "LANG", "LC_ALL", "WINDIR", "SYSTEMROOT", "TMPDIR", "TMP", "TEMP")
    return {key: os.environ[key] for key in keys if key in os.environ}


def execute_python(root, *args, timeout=30):
    """Отдельный процесс доверенного локального CLI, без ключей API и PYTHONPATH."""
    cmd = [sys.executable, "-B", "-E", "-s", *args]
    return subprocess.run(cmd, cwd=root, env=environment(), timeout=timeout,
                          capture_output=True, stdin=subprocess.DEVNULL)


def uid(value, size=32):
    return isinstance(value, str) and re.fullmatch(f"[a-f0-9]{{{size}}}", value) and int(value, 16)


def equal_fields(actual, expected, label):
    expect(type(actual) is dict, label + ".format")
    for key, value in expected.items():
        expect(type(actual.get(key)) is type(value) and actual[key] == value, f"{label}.{key}")


def fingerprint(root, names):
    """Доказательство совпадения байтов на границах прогона, включая незаписанные правки."""
    digest = sha256()
    for name in sorted(names):
        path = root / name
        digest.update(os.fsencode(name) + b"\0")
        if path.is_symlink():
            digest.update(b"L" + sha256(os.fsencode(os.readlink(path))).digest())
        elif path.is_file():
            digest.update(b"F" + sha256(path.read_bytes()).digest())
        else:
            digest.update(b"-")
    return digest.hexdigest()


def state(repo):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, env=environment(),
                                       stderr=subprocess.DEVNULL, timeout=10)
    expect(not git("rev-parse", "--show-prefix").strip(), "git_root")
    commit = git("rev-parse", "HEAD").strip().decode("ascii")
    expect(re.fullmatch("[0-9a-f]{40}", commit), "git_commit")
    files = git("ls-files", "-co", "--exclude-standard", "-z").split(b"\0")
    return dict(commit=commit, dirty=bool(git("status", "--porcelain")),
                tree=fingerprint(repo, (os.fsdecode(name) for name in files if name)))


def prepare_work():
    expect(WORK.resolve() == WORK, "report_directory")
    WORK.mkdir(exist_ok=True)
    return WORK


def save_report(prefix, data):
    path = prepare_work() / f"{prefix}{uuid4().hex}.json"
    with path.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)
        out.write("\n")
    return path.relative_to(HERE)
