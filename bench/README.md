# Benchmark scripts

Portable scripts for measuring OpenAI-compatible inference endpoints (Tessera,
`gr8`, vLLM, or SGLang) on Talos GPU nodes. Methodology and interpretation live
in [`docs/09-observability-and-benchmarking.md`](../docs/09-observability-and-benchmarking.md).

## Scripts

- `matrix.sh`: Runs a GuideLLM v0.7.4 concurrency-by-context sweep (default
  contexts `1024 8192 32768 131072` and concurrencies `1 2 4 8`). Each cell
  receives a unique deterministic seed derived from `<tag>` and the cell name
  so prefix caching cannot inflate repeated runs.
- `agg.py`: Summarizes `<results-dir>/<tag>/c*-ctx*.json` outputs into
  `summary.json` and one-line console rows (TTFT p50/p95, session tok/s p50/p5,
  aggregate output and total tok/s, e2e p50/p95, tokens per engine step).
- `cmp.py`: Prints a cell-by-cell comparison between any two matrix tags.
- `matched.py`: Measures single-stream decode throughput on realistic code and
  prose prompts with natural EOS termination and optional `/metrics`
  speculative-decoding acceptance length (reads Tessera `tessera:spec_*`
  counters first and falls back to vLLM `vllm:spec_decode_*`). Uses only the
  Python standard library.
- `needle.py`: Runs long-context needle-in-a-haystack recall and TTFT checks at
  10%, 50%, and 90% depth. Requires `transformers` and a local or Hub tokenizer.

## Usage examples

Run a full GuideLLM matrix sweep and summarize it:

```bash
TARGET=http://tessera.llm.svc.cluster.local:8080 \
MODEL=qwen4-35b-a3b \
TOK=/var/mnt/models/hub/models--kindlingai--Qwen4-35B-A3B-exlr8-k2-k3-k4/snapshots/96d0fd418bbcb9b3a84a22d8645e3d5c99da18f6 \
OUT_DIR=./results \
./bench/matrix.sh baseline

python3 bench/agg.py --results-dir ./results
python3 bench/cmp.py baseline candidate --results-dir ./results
```

Run the single-stream matched decode check:

```bash
python3 bench/matched.py \
  --base-url http://tessera.llm.svc.cluster.local:8080 \
  --model qwen4-35b-a3b \
  --reps 3
```

Run long-context needle recall:

```bash
python3 bench/needle.py \
  --base-url http://tessera.llm.svc.cluster.local:8080 \
  --model qwen4-35b-a3b \
  --tokenizer /var/mnt/models/hub/models--kindlingai--Qwen4-35B-A3B-exlr8-k2-k3-k4/snapshots/96d0fd418bbcb9b3a84a22d8645e3d5c99da18f6 \
  --output ./results/needle.jsonl \
  --contexts 8192 32768 131072
```

For multi-node TP=2 endpoints (for example `manifests/examples/dgx-spark-tp2/`),
point `TARGET` or `--base-url` at
`http://spark-llm.spark-llm.svc.cluster.local:8100`. Pass `--api-key` (or set
`API_KEY`) when testing authenticated gateways. See
[`results/README.md`](../results/README.md) for storing local runs and
[`kindlingai/recipes`](https://github.com/kindlingai/recipes) for published
model benchmarks.
