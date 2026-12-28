"""Optional OTLP export of totals only, with no connected workspace or Git credentials."""
import http.client
import json
from pathlib import Path
import re
import sys
import time

INPUTS = {"platform": {"lexicon"}, "project": {"lexicon", "manifest"},
          "fallback": {"lexicon", "fallback"}}


def latest(folder, suite):
    choices = [(p.stat().st_mtime_ns, p) for p in folder.glob(suite + "-*.json")
               if not p.is_symlink() and p.is_file()]
    if not choices:
        raise ValueError("Отсутствует отчёт " + suite)
    stamp, path = max(choices)
    if sum(t == stamp for t, _ in choices) != 1:
        raise ValueError("Одинаковое время у нескольких последних отчётов " + suite)
    try:
        report = json.loads(path.read_bytes())
        versions, inputs = report["versions"], report["inputs"]
        n, k, route = report["total"], report["passed"], report["routing"]
        if (report["report_version"] != 1 or report["suite"] != suite
                or type(n) is not int or type(k) is not int or not 0 <= k <= n <= 10000
                or route not in ("H1", "H2") or (suite == "fallback" and route != "H2")
                or report["negative_controls"] is not True or report["harness_unchanged"] is not True
                or not isinstance(versions, dict) or versions.keys() != {"evals", "harness"}
                or not isinstance(inputs, dict) or inputs.keys() != INPUTS[suite]
                or not all(re.fullmatch("[0-9a-f]{64}", value) for value in inputs.values())):
            raise ValueError
        for version in versions.values():
            if (not re.fullmatch("[0-9a-f]{40}", version["commit"])
                    or not re.fullmatch("[0-9a-f]{64}", version["tree"])
                    or type(version["dirty"]) is not bool):
                raise ValueError
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Проверьте формат и условия серии в " + path.name) from error
    public = dict(suite=suite, routing=route, passed=k, total=n, report_time=stamp)
    return path.name, public, versions, inputs["lexicon"]


def collect(folder):
    # Read all three before contacting the collector. Routing may vary by suite.
    rows = [latest(folder, suite) for suite in INPUTS]
    first, _, reference, lexicon = rows[0]
    for name, _, versions, source in rows[1:]:
        for repo in ("harness", "evals"):
            for field in ("commit", "tree", "dirty"):
                if versions[repo][field] != reference[repo][field]:
                    raise ValueError(f"Различается versions.{repo}.{field} в {first} и {name}")
        if source != lexicon:
            raise ValueError(f"Различается inputs.lexicon в {first} и {name}")
    return [(name, public) for name, public, _, _ in rows]


def send(topic, kind, key, data):
    packet = {"resource"+kind:[{
        "resource":{"attributes":[{"key":"service.name","value":{"stringValue":"course-evals"}}]},
        "scope"+kind:[{"scope":{"name":"course-evals"},key:data}]}]}
    conn = http.client.HTTPConnection("collector",4318,timeout=5)
    try:
        conn.request("POST","/v1/"+topic,json.dumps(packet),{"Content-Type":"application/json"})
        response = conn.getresponse()
        if response.status != 200 or json.loads(response.read(4096)).get("partialSuccess"):
            raise SystemExit("Коллектор не принял сводку " + topic)
    finally:
        conn.close()


def main(folder=Path("/reports")):
    try:
        rows = collect(folder)
    except (ValueError, OSError) as error:
        print(f"Сводка не отправлена. {error}.", file=sys.stderr)
        print("В workspace выберите одну копию Harness и одну версию Evals. "
              "Проверьте HARNESS_PATH. Не меняйте файлы между запусками.", file=sys.stderr)
        for service in ("eval-platform", "eval-project", "eval-regression", "eval-summary"):
            print("docker compose run --rm", service, file=sys.stderr)
        return 2
    points, logs = [], []
    now = str(time.time_ns())
    for name, public in rows:
        dimensions = [{"key": key, "value": {"stringValue": public[key]}}
                      for key in ("suite", "routing")]
        failures = public["total"] - public["passed"]
        points.append({"timeUnixNano": now, "asDouble": failures, "attributes": dimensions})
        logs.append(dict(timeUnixNano=now, body={"stringValue": json.dumps(public)}))
        print(public["suite"], public["routing"], public["passed"], "/", public["total"], name)
    send("logs", "Logs", "logRecords", logs)
    send("metrics", "Metrics", "metrics",
         [{"name": "eval_last_failed", "gauge": {"dataPoints": points}}])
    return 0


if __name__ == "__main__":
    sys.exit(main())
