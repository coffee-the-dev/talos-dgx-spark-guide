#!/usr/bin/env python3
"""Needle-in-a-haystack recall and TTFT check at long context lengths."""
import argparse
import json
import os
import random
import time
import urllib.request

from transformers import AutoTokenizer

WORDS = (
    "river stone quiet lamp orbit copper meadow signal harbor pencil velvet engine "
    "window forest ladder marble thunder garden rocket cotton silver canyon pillow falcon"
).split()


def parse_args():
    parser = argparse.ArgumentParser(description="Long-context needle-in-a-haystack recall test")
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
        "--tokenizer",
        required=True,
        help="Local tokenizer directory or Hugging Face tokenizer identifier",
    )
    parser.add_argument("--output", default="needle.jsonl", help="JSONL output file path")
    parser.add_argument(
        "--contexts",
        type=int,
        nargs="+",
        default=[8192, 32768, 131072],
        help="Context token lengths to test",
    )
    parser.add_argument(
        "--depths",
        type=float,
        nargs="+",
        default=[0.1, 0.5, 0.9],
        help="Fractional insertion depths (0.0 to 1.0)",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("API_KEY", ""),
        help="Optional Bearer API key (env: API_KEY)",
    )
    parser.add_argument("--timeout", type=int, default=3600, help="HTTP request timeout in seconds")
    args = parser.parse_args()
    if not args.model:
        parser.error("provide --model or set the MODEL environment variable")
    return args


def main():
    args = parse_args()
    base_url = args.base_url.rstrip("/")
    tok = AutoTokenizer.from_pretrained(args.tokenizer)
    headers = {"Content-Type": "application/json"}
    if args.api_key:
        headers["Authorization"] = f"Bearer {args.api_key}"

    for ctx in args.contexts:
        for depth in args.depths:
            rnd = random.Random(f"{ctx}-{depth}")
            code = f"{rnd.randint(1000, 9999)}-{rnd.choice(['BLUE', 'AMBER', 'OLIVE', 'CORAL'])}"
            needle = f" The vault access code is {code}. "
            filler = " ".join(rnd.choice(WORDS) for _ in range(int(ctx * 1.1)))
            ids = tok(filler, add_special_tokens=False)["input_ids"][: max(ctx - 200, 64)]
            cut = int(len(ids) * depth)
            text = tok.decode(ids[:cut]) + needle + tok.decode(ids[cut:])
            body = {
                "model": args.model,
                "stream": True,
                "max_tokens": 64,
                "temperature": 0,
                "stream_options": {"include_usage": True},
                "chat_template_kwargs": {"enable_thinking": False},
                "messages": [
                    {
                        "role": "user",
                        "content": text + "\n\nWhat is the vault access code? Reply with the code only.",
                    }
                ],
            }
            t0 = time.time()
            first = None
            txt = ""
            usage = None
            err = None
            try:
                req = urllib.request.Request(
                    base_url + "/v1/chat/completions",
                    json.dumps(body).encode(),
                    headers,
                )
                with urllib.request.urlopen(req, timeout=args.timeout) as resp:
                    for line in resp:
                        if not line.startswith(b"data: {"):
                            continue
                        payload = json.loads(line[6:])
                        if payload.get("usage"):
                            usage = payload["usage"]
                        for choice in payload.get("choices") or []:
                            delta = (choice.get("delta") or {}).get("content") or ""
                            if delta and first is None:
                                first = round(time.time() - t0, 3)
                            txt += delta
            except Exception as exc:
                err = repr(exc)[:300]
            rec = {
                "ctx": ctx,
                "depth": depth,
                "code": code,
                "pass": code in txt,
                "ttft_s": first,
                "e2e_s": round(time.time() - t0, 2),
                "prompt_tokens": (usage or {}).get("prompt_tokens"),
                "answer": txt.strip()[:80],
                "err": err,
            }
            line_out = json.dumps(rec)
            print(line_out, flush=True)
            with open(args.output, "a", encoding="utf-8") as handle:
                handle.write(line_out + "\n")


if __name__ == "__main__":
    main()
