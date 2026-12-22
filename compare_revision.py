"""Run one build against both frozen corpora using the existing HTTP scorer."""
import argparse
import json
from pathlib import Path
from contextlib import nullcontext
from difflib import SequenceMatcher

from evaluate_holdout import base, evaluate, parse, serve, summarize


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("revision", choices=["before", "after"])
    cli.add_argument("--url", help="Use an already running gateway")
    cli.add_argument("--new-only", action="store_true")
    args = cli.parse_args()
    directory = Path(__file__).resolve().parent.parent / "验收结果/datamind-revision"
    directory.mkdir(parents=True, exist_ok=True)
    old = parse()
    new = parse(Path("generalization.txt"), Path("generalization.sha256"), count=30)
    assert not ({r["q"] for r in old} & {r["q"] for r in new})
    groups = {"new": new} if args.new_only else {"original": old, "new": new}
    data = base()
    with (nullcontext(args.url) if args.url else serve()) as url:
        for name, cases in groups.items():
            rows = evaluate(url, data, cases)
            results = summarize(rows)
            results["query_total"] = sum(c["metrics"] != "" for c in cases)
            results["query_matches"] = sum(r["ok"] and s["metrics"] != ""
                                          for r, s in zip(rows, cases, strict=True))
            if name == "new":
                results["max_similarity_to_original"] = round(max(
                    SequenceMatcher(None, a["q"], b["q"]).ratio()
                    for a in old for b in new), 4)
            path = directory / f"{args.revision}-{name}.json"
            path.write_text(json.dumps(dict(summary=results, rows=rows), ensure_ascii=False, indent=2),
                            encoding="utf8")
            print(name, results, flush=True)


if __name__ == "__main__":
    main()
