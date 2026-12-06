#!/usr/bin/env python3
"""Compare two GuideLLM matrix tags cell by cell."""
import argparse
import glob
import json
import os


def pct(values, quantile):
    ordered = sorted(values)
    if not ordered:
        return float("nan")
    pos = (len(ordered) - 1) * quantile
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def load_tag(results_dir, tag):
    cells = {}
    for path in glob.glob(os.path.join(results_dir, tag, "c*-ctx*.json")):
        name = os.path.basename(path)[:-5]
        conc = int(name.split("-")[0][1:])
        ctx = int(name.split("ctx")[1])
        try:
            with open(path, encoding="utf-8") as handle:
                reqs = json.load(handle)["benchmarks"][0]["requests"]
        except Exception:
            continue
        ok = reqs["successful"]
        if not ok:
            cells[(ctx, conc)] = dict(n=0, err=len(reqs["errored"]))
            continue
        t0 = min(r["request_start_time"] for r in ok)
        t1 = max(r["request_end_time"] for r in ok)
        wall = max(t1 - t0, 1e-9)
        cells[(ctx, conc)] = dict(
            n=len(ok),
            err=len(reqs["errored"]),
            ttft=pct([r["time_to_first_token_ms"] / 1000 for r in ok], 0.5),
            sess=pct([1000 / r["inter_token_latency_ms"] for r in ok if r["inter_token_latency_ms"]], 0.5),
            agg=sum(r["output_tokens"] for r in ok) / wall,
            tot=sum(r["output_tokens"] + r["prompt_tokens"] for r in ok) / wall,
            e2e=pct([r["request_latency"] for r in ok], 0.5),
            tpi=sum(r["output_tokens_per_iteration"] for r in ok) / len(ok),
            outtok=sum(r["output_tokens"] for r in ok) / len(ok),
            intok=sum(r["prompt_tokens"] for r in ok) / len(ok),
        )
    return cells


def format_row(rec):
    if not rec or not rec.get("n"):
        return "n/a"
    return (
        f"n={rec['n']} e={rec['err']} in={rec['intok']:.0f} out={rec['outtok']:.0f} "
        f"ttft={rec['ttft']:.2f}s sess={rec['sess']:.1f} agg={rec['agg']:.1f} "
        f"tot={rec['tot']:.0f} e2e={rec['e2e']:.1f} tpi={rec['tpi']:.2f}"
    )


def parse_args():
    parser = argparse.ArgumentParser(description="Side-by-side GuideLLM matrix comparison")
    parser.add_argument("tag_a", help="Baseline run tag directory")
    parser.add_argument("tag_b", help="Candidate run tag directory")
    parser.add_argument(
        "--results-dir",
        default=os.environ.get("RESULTS_DIR", "./results"),
        help="Directory holding per-tag subdirectories (env: RESULTS_DIR)",
    )
    parser.add_argument("--label-a", default="", help="Display label for tag_a (default: tag_a)")
    parser.add_argument("--label-b", default="", help="Display label for tag_b (default: tag_b)")
    return parser.parse_args()


def main():
    args = parse_args()
    label_a = args.label_a or args.tag_a
    label_b = args.label_b or args.tag_b
    width = max(len(label_a), len(label_b))

    cells_a = load_tag(args.results_dir, args.tag_a)
    cells_b = load_tag(args.results_dir, args.tag_b)

    for ctx, conc in sorted(set(cells_a) | set(cells_b)):
        prefix = f"ctx={ctx:>6} C{conc}  "
        pad = " " * len(prefix)
        print(f"{prefix}{label_a:>{width}}: {format_row(cells_a.get((ctx, conc)))}")
        print(f"{pad}{label_b:>{width}}: {format_row(cells_b.get((ctx, conc)))}")


if __name__ == "__main__":
    main()
