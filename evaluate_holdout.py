"""Frozen end-to-end holdout and retrieval ablation against base-table results."""
from collections import defaultdict
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx

from evaluate import base, oracle
from verify_stage import serve

ROOT = Path(__file__).resolve().parent
QUESTIONS = ROOT / "holdout.txt"
LOCK = ROOT / "holdout.sha256"


def parse(questions=QUESTIONS, lock=LOCK, count=100):
    assert sha256(questions.read_bytes()).hexdigest() == lock.read_text().strip()
    records = []
    for line in questions.read_text(encoding="utf8").splitlines():
        if line.startswith("# "):
            group = line[2:]
            continue
        items = line.split("|")
        q, target, metrics, months, region, category, channel, top = (
            items + [""] * (8 - len(items))
        )
        records.append(dict(q=q.removeprefix(">"), follow=q.startswith(">"), group=group,
                            target=target, metrics=metrics,
                            months=[int(m) for m in months.split(",") if m],
                            region=region, category=category, channel=channel,
                            top=int(top) if top else None))
    assert len(records) == len({r["q"] for r in records}) == count
    return records


def expected(data, spec):
    return oracle(data, spec["target"], spec["metrics"], spec["months"],
                  spec["region"], spec["category"], spec["top"], spec["channel"])


def evaluate(url, data, cases):
    checks = []
    session = None
    with httpx.Client(base_url=url, trust_env=False, timeout=45) as client:
        for i, spec in enumerate(cases, 1):
            ident = f"D{i:03}"
            if spec["follow"] and session is None:
                checks.append(dict(id=ident, group=spec["group"], ok=False, failure="无前序会话"))
                continue
            start = perf_counter()
            res = client.post("/ask", json={"question": spec["q"],
                                          "session": session if spec["follow"] else None})
            ms = round((perf_counter() - start) * 1000)
            value = res.json()
            kind = spec["target"]
            if kind in {"reject", "clarify", "unsupported"}:
                detail = value.get("detail")
                clarified = isinstance(detail, dict) and detail.get("options") == ["退款金额", "退款率"]
                ok = res.status_code == 422 and (kind != "clarify" or clarified)
                wanted = got = None
            else:
                wanted = expected(data, spec)
                got = value.get("rows")
                ok = res.is_success and got == wanted and value["trace"]["follow"] == spec["follow"]
            session = value.get("session")
            checks.append(dict(id=ident, group=spec["group"], question=spec["q"], want=kind,
                               ok=ok, status=res.status_code, ms=ms, plan=value.get("plan"),
                               reason=value.get("detail"), expected_rows=None if ok else wanted,
                               actual_rows=None if ok else got))
            print(ident, ok, res.status_code, ms, flush=True)
    return checks


def summarize(rows):
    times = sorted(r["ms"] for r in rows if "ms" in r)
    counts = defaultdict(lambda: [0, 0])
    for row in rows:
        pair = counts[row["group"]]
        pair[0] += row["ok"]
        pair[1] += 1
    return dict(matched=sum(r["ok"] for r in rows), n=len(rows), timed=len(times),
                p50_ms=median(times), p95_ms=times[ceil(len(times)*.95)-1], groups=counts,
                failed=[r["id"] for r in rows if not r["ok"]])


def main():
    data = base()
    cases = parse()
    directory = ROOT.parent / "验收结果" / "datamind100"
    directory.mkdir(parents=True, exist_ok=True)
    report = {}
    for name, disabled in [("full", "0"), ("no_recall", "1")]:
        os.environ["DATAMIND_DISABLE_RECALL"] = disabled
        with serve() as url:
            rows = evaluate(url, data, cases)
        report[name] = summarize(rows)
        (directory / f"{name}.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf8")
        print(name, report[name], flush=True)
    report["holdout_sha256"] = LOCK.read_text().strip()
    report["gains"] = [a["id"] for a, b in zip(
        json.loads((directory/"full.json").read_text(encoding="utf8")),
        json.loads((directory/"no_recall.json").read_text(encoding="utf8")), strict=True)
        if a["ok"] and not b["ok"]]
    (directory / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                            encoding="utf8")


if __name__ == "__main__":
    main()
