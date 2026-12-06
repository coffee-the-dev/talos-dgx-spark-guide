#!/usr/bin/env python3
"""Single-stream decode test using realistic code and prose prompts.

Uses chat completions with natural EOS termination and reports TTFT, stream
decode throughput (tok/s), and optional speculative-decoding acceptance length
from Tessera (`tessera:spec_*`) or vLLM (`vllm:spec_decode_*`) /metrics.
"""
import argparse
import json
import os
import re
import statistics
import time
import urllib.request

PROMPTS = {
    "code": (
        "Write a complete, well-commented Python module that implements an LRU "
        "cache class with get, put, delete, resize and stats methods, plus a "
        "thorough unittest suite for it."
    ),
    "prose": (
        "Write a detailed essay of about 1500 words on the history of the "
        "printing press and its effects on Europe."
    ),
}


def read_spec_metrics(base_url):
    try:
        text = urllib.request.urlopen(base_url + "/metrics", timeout=10).read().decode()
    except Exception:
        return None

    def has_metric(metric_name):
        return bool(re.search(rf"^{re.escape(metric_name)}(?:\{{[^}}]*\}})?\s+", text, re.M))

    def total(metric_name):
        return sum(
            float(val)
            for val in re.findall(
                rf"^{re.escape(metric_name)}(?:\{{[^}}]*\}})?\s+([0-9.eE+-]+)$", text, re.M
            )
        )

    # Tessera v0.6.0+ exports tessera:spec_accepted_tokens_total (accepted draft
    # tokens, excluding the guaranteed target token) and tessera:spec_verify_steps_total.
    # Mean tokens emitted per verify step is 1 + accepted / verify_steps.
    if has_metric("tessera:spec_verify_steps_total") and has_metric(
        "tessera:spec_accepted_tokens_total"
    ):
        return (
            total("tessera:spec_accepted_tokens_total"),
            total("tessera:spec_verify_steps_total"),
        )

    # Fallback for upstream vLLM speculative-decoding counters.
    if has_metric("vllm:spec_decode_num_drafts_total") and has_metric(
        "vllm:spec_decode_num_accepted_tokens_total"
    ):
        return (
            total("vllm:spec_decode_num_accepted_tokens_total"),
            total("vllm:spec_decode_num_drafts_total"),
        )

    return None


def run_once(base_url, model, prompt, temp, max_tokens, api_key, disable_thinking):
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": temp,
        "top_p": 0.95 if temp else 1.0,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if disable_thinking:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    headers = {"content-type": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        base_url + "/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers=headers,
    )
    start = time.time()
    first = None
    last = None
    tokens = 0
    with urllib.request.urlopen(req, timeout=600) as resp:
        for raw in resp:
            line = raw.decode().strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            payload = json.loads(line[5:])
            if payload.get("usage"):
                tokens = payload["usage"].get("completion_tokens", tokens)
            choices = payload.get("choices") or []
            if choices and (choices[0].get("delta") or {}).get("content"):
                now = time.time()
                if first is None:
                    first = now
                last = now
    ttft = round(first - start, 2) if first is not None else None
    tps = round((tokens - 1) / (last - first), 1) if first and last and last > first and tokens > 1 else 0.0
    return {"tokens": tokens, "ttft": ttft, "tps": tps}


def parse_args():
    parser = argparse.ArgumentParser(description="Single-stream matched decode benchmark")
    parser.add_argument(
        "--base-url",
        default=os.environ.get("BASE_URL", "http://tessera.llm.svc.cluster.local:8080"),
        help="OpenAI-compatible server base URL (env: BASE_URL)",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("MODEL", ""),
        help="Served model name (env: MODEL)",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("API_KEY", ""),
        help="Optional Bearer API key (env: API_KEY)",
    )
    parser.add_argument("--reps", type=int, default=3, help="Measured runs per prompt and temperature")
    parser.add_argument("--max-tokens", type=int, default=3000, help="Max output tokens per run")
    parser.add_argument("--temps", default="0.6,0.0", help="Comma-separated temperatures")
    parser.add_argument(
        "--no-metrics",
        action="store_true",
        help="Skip /metrics speculative-decoding polling",
    )
    parser.add_argument(
        "--keep-thinking",
        action="store_true",
        help="Omit chat_template_kwargs.enable_thinking=false",
    )
    args = parser.parse_args()
    if not args.model:
        parser.error("provide --model or set the MODEL environment variable")
    return args


def main():
    args = parse_args()
    base_url = args.base_url.rstrip("/")
    temps = [float(x.strip()) for x in args.temps.split(",") if x.strip()]
    for name, prompt in PROMPTS.items():
        for temp in temps:
            run_once(base_url, args.model, prompt, temp, 200, args.api_key, not args.keep_thinking)
            runs = []
            for _ in range(args.reps):
                m0 = None if args.no_metrics else read_spec_metrics(base_url)
                res = run_once(
                    base_url, args.model, prompt, temp, args.max_tokens, args.api_key, not args.keep_thinking
                )
                m1 = None if args.no_metrics else read_spec_metrics(base_url)
                if m0 is not None and m1 is not None and (m1[1] - m0[1]) > 0:
                    res["accept_len"] = round(1 + (m1[0] - m0[0]) / (m1[1] - m0[1]), 2)
                runs.append(res)
            summary = {
                "prompt": name,
                "temp": temp,
                "tps_median": statistics.median(r["tps"] for r in runs),
                "runs": runs,
            }
            print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
