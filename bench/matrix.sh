#!/usr/bin/env bash
# GuideLLM v0.7.4 concurrency x context sweep for any OpenAI-compatible server.
#
# Usage:
#   TARGET=http://tessera.llm.svc.cluster.local:8080 \
#   MODEL=qwen4-35b-a3b \
#   TOK=/path/to/tokenizer \
#   OUT_DIR=./results \
#   ./bench/matrix.sh <tag>
#
# Optional env overrides:
#   CONTEXTS="1024 8192 32768 131072"
#   CONCURRENCIES="1 2 4 8"
#   OUTPUT_TOKENS=512
#   MAX_DURATION=2700
#   API_KEY=""
set -euo pipefail

if [ $# -lt 1 ] || [ -z "${1:-}" ]; then
  echo "usage: TARGET=<url> MODEL=<served-name> TOK=<tokenizer-dir> $0 <tag>" >&2
  exit 2
fi

TAG="$1"
TARGET="${TARGET:-http://tessera.llm.svc.cluster.local:8080}"
MODEL="${MODEL:?set MODEL to the served model name}"
TOK="${TOK:-./tok}"
OUT_DIR="${OUT_DIR:-./results}"
CONTEXTS="${CONTEXTS:-1024 8192 32768 131072}"
CONCURRENCIES="${CONCURRENCIES:-1 2 4 8}"
OUTPUT_TOKENS="${OUTPUT_TOKENS:-512}"
MAX_DURATION="${MAX_DURATION:-2700}"

OUT="${OUT_DIR}/${TAG}"
mkdir -p "$OUT"

BK="kind=openai_http,target=${TARGET},model=${MODEL},timeout=3600"
if [ -n "${API_KEY:-}" ]; then
  BK="${BK},api_key=${API_KEY}"
fi
TK="kind=huggingface_auto,model=${TOK}"

run() {
  local name="$1" ctx="$2" c="$3" n="$4" seed rc
  seed=$(printf "%s-%s" "$TAG" "$name" | cksum | cut -d" " -f1)
  echo "$(date -u +%FT%TZ) START $name ctx=$ctx c=$c n=$n seed=$seed" >> "$OUT/progress.log"
  rc=0
  guidellm run \
    --backend "$BK" \
    --tokenizer "$TK" \
    --profile "kind=concurrent,streams=${c}" \
    --data "kind=synthetic_text,prompt_tokens=${ctx},output_tokens=${OUTPUT_TOKENS}" \
    --seed "kind=static,value=${seed}" \
    --constraint "kind=max_requests,count=${n}" \
    --constraint "kind=max_duration,seconds=${MAX_DURATION}" \
    --label "tag=${TAG}" \
    --label "ctx=${ctx}" \
    --label "conc=${c}" \
    --output "kind=json,path=${OUT}/${name}.json" \
    --disable-progress > "${OUT}/${name}.log" 2>&1 || rc=$?
  echo "$(date -u +%FT%TZ) END $name rc=$rc" >> "$OUT/progress.log"
}

for ctx in $CONTEXTS; do
  run "warm-${ctx}" "$ctx" 1 1
done

for ctx in $CONTEXTS; do
  for c in $CONCURRENCIES; do
    if [ "$ctx" -le 8192 ]; then
      n=$((c * 4)); [ "$n" -lt 4 ] && n=4
    elif [ "$ctx" -le 32768 ]; then
      n=$((c * 2)); [ "$n" -lt 3 ] && n=3
    else
      n=$c; [ "$n" -lt 2 ] && n=2
    fi
    run "c${c}-ctx${ctx}" "$ctx" "$c" "$n"
  done
done

echo "$(date -u +%FT%TZ) MATRIX DONE" >> "$OUT/progress.log"
