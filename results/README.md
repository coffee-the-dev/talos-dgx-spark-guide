# Local benchmark results directory

Store your own GuideLLM matrix runs and aggregated summaries under this
directory. Published Kindling AI Tessera, `gr8`, and upstream vLLM model
benchmarks live in [`kindlingai/recipes`](https://github.com/kindlingai/recipes),
and the 2x NVIDIA DGX Spark (GB10) hardware and serving numbers are summarized
in [`docs/case-study-dgx-spark.md`](../docs/case-study-dgx-spark.md).

## Saving local runs

Run [`bench/matrix.sh`](../bench/matrix.sh) against your endpoint with a unique
tag for each configuration (for example `tessera-hy4-k4` or `vllm-nemotron`),
then aggregate and compare tags with [`bench/agg.py`](../bench/agg.py) and
[`bench/cmp.py`](../bench/cmp.py):

```bash
TARGET=http://tessera.llm.svc.cluster.local:8080 \
MODEL=qwen4-35b-a3b \
TOK=/var/mnt/models/hub/models--kindlingai--Qwen4-35B-A3B-exlr8-k2-k3-k4/snapshots/96d0fd418bbcb9b3a84a22d8645e3d5c99da18f6 \
OUT_DIR=./results \
./bench/matrix.sh baseline

python3 bench/agg.py --results-dir ./results | tee results/baseline-summary.txt
python3 bench/cmp.py baseline candidate --results-dir ./results
```

Each run creates `results/<tag>/c*-ctx*.json` and `results/<tag>/progress.log`.
`bench/agg.py` writes `results/summary.json` and prints one summary row per
cell.

## Summary columns

- `ctx`: prompt token length (`1024`, `8192`, `32768`, `131072`), 512 output tokens
- `C1`..`C8`: concurrent streams
- `ttft p50/p95`: time to first token in seconds
- `sess`: per-stream decode throughput (tok/s), p50 and p5
- `agg_out` / `agg_tot`: aggregate output and total (input + output) tok/s
- `e2e p50/p95`: end-to-end request latency in seconds
- `tok/iter`: average tokens committed per engine step

See [`bench/README.md`](../bench/README.md) for single-stream matched decode
(`bench/matched.py`) and long-context needle recall (`bench/needle.py`).
