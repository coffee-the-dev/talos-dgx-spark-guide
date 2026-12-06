#!/usr/bin/env python3
"""Aggregate GuideLLM JSON matrix results into summary.json and text lines."""
import argparse
import glob
import json
import os
import statistics as st


def pct(values, quantile):
    ordered = sorted(values)
    if not ordered:
        return float("nan")
    pos = (len(ordered) - 1) * quantile
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def parse_args():
    parser = argparse.ArgumentParser(description="Aggregate GuideLLM matrix JSON outputs")
    parser.add_argument(
        "--results-dir",
        default=os.environ.get("RESULTS_DIR", "./results"),
        help="Directory holding per-tag subdirectories (env: RESULTS_DIR)",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Path for JSON summary output (default: <results-dir>/summary.json)",
    )
    parser.add_argument(
        "--tags",
        nargs="*",
        default=None,
        help="Optional list of tag directory names to include",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    results_dir = args.results_dir
    output_path = args.output or os.path.join(results_dir, "summary.json")

    if args.tags:
        tag_dirs = [os.path.join(results_dir, t) for t in args.tags]
    else:
        tag_dirs = sorted(p for p in glob.glob(os.path.join(results_dir, "*")) if os.path.isdir(p))

    rows = []
    for tag_dir in tag_dirs:
        tag = os.path.basename(tag_dir.rstrip(os.sep))
        for path in glob.glob(os.path.join(tag_dir, "c*-ctx*.json")):
            name = os.path.basename(path)[:-5]
            conc = int(name.split("-")[0][1:])
            ctx = int(name.split("ctx")[1])
            with open(path, encoding="utf-8") as handle:
                bench = json.load(handle)["benchmarks"][0]
            reqs = bench["requests"]
            ok = reqs["successful"]
            nerr = len(reqs["errored"])
            ninc = len(reqs["incomplete"])
            if not ok:
                rows.append(dict(tag=tag, c=conc, ctx=ctx, n=0, err=nerr, inc=ninc))
                continue
            ttft = [r["time_to_first_token_ms"] / 1000 for r in ok]
            dec = [1000 / r["inter_token_latency_ms"] for r in ok if r["inter_token_latency_ms"]]
            e2e = [r["request_latency"] for r in ok]
            t0 = min(r["request_start_time"] for r in ok)
            t1 = max(r["request_end_time"] for r in ok)
            wall = max(t1 - t0, 1e-9)
            out_tok = sum(r["output_tokens"] for r in ok)
            in_tok = sum(r["prompt_tokens"] for r in ok)
            rows.append(
                dict(
                    tag=tag,
                    c=conc,
                    ctx=ctx,
                    n=len(ok),
                    err=nerr,
                    inc=ninc,
                    in_tok=round(st.mean(r["prompt_tokens"] for r in ok)),
                    ttft_p50=pct(ttft, 0.5),
                    ttft_p95=pct(ttft, 0.95),
                    sess_tps_p50=pct(dec, 0.5),
                    sess_tps_p5=pct(dec, 0.05),
                    e2e_p50=pct(e2e, 0.5),
                    e2e_p95=pct(e2e, 0.95),
                    agg_out_tps=out_tok / wall,
                    agg_total_tps=(out_tok + in_tok) / wall,
                    wall=wall,
                    acc=st.mean(r["output_tokens_per_iteration"] for r in ok),
                )
            )

    rows.sort(key=lambda r: (r["tag"], r["ctx"], r["c"]))
    with open(output_path, "w", encoding="utf-8") as handle:
        json.dump(rows, handle, indent=1)

    width = max((len(r["tag"]) for r in rows), default=6)
    for r in rows:
        if r["n"] == 0:
            print(r)
            continue
        print(
            f"{r['tag']:{width}} ctx={r['ctx']:>6} C{r['c']} n={r['n']} err={r['err']} "
            f"ttft p50={r['ttft_p50']:.2f}s p95={r['ttft_p95']:.2f}s "
            f"sess={r['sess_tps_p50']:.1f}t/s(p5 {r['sess_tps_p5']:.1f}) "
            f"agg_out={r['agg_out_tps']:.1f} agg_tot={r['agg_total_tps']:.0f} "
            f"e2e p50={r['e2e_p50']:.1f} p95={r['e2e_p95']:.1f} tok/iter={r['acc']:.2f}"
        )


if __name__ == "__main__":
    main()
