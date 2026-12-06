#!/usr/bin/env bash
# Switch the active model served across the two DGX Sparks. No git push is
# needed because Argo CD ignores LWS /spec/replicas (argocd-app.yaml).
#   ./switch-model.sh                      show what is running
#   ./switch-model.sh hy4|qwen38|nemotron  stop the other sets, wait, start this one
# Compatible with macOS bash 3.2 (no associative arrays).
set -euo pipefail

NS="${SPARK_LLM_NAMESPACE:-spark-llm}"

lws_for() {
  case "$1" in
    hy4) echo spark-llm-hy4 ;;
    qwen38) echo spark-llm-qwen38 ;;
    nemotron) echo spark-llm-nemotron ;;
    *) return 1 ;;
  esac
}

status() {
  for m in hy4 qwen38 nemotron; do
    l=$(lws_for "$m")
    printf '%-9s %-18s replicas=%s\n' "$m" "$l" \
      "$(kubectl -n "$NS" get lws "$l" -o jsonpath='{.spec.replicas}')"
  done
  kubectl -n "$NS" get pods -l app=spark-llm -o wide
}

[ $# -eq 0 ] && { status; exit 0; }
want="$1"
lws_for "$want" >/dev/null || { echo "usage: $0 [hy4|qwen38|nemotron]" >&2; exit 2; }

for m in hy4 qwen38 nemotron; do
  [ "$m" = "$want" ] && continue
  kubectl -n "$NS" scale lws "$(lws_for "$m")" --replicas=0
done

echo "waiting for other model pods to exit (frees unified GPU memory and port 8100)..."
for m in hy4 qwen38 nemotron; do
  [ "$m" = "$want" ] && continue
  l=$(lws_for "$m")
  while kubectl -n "$NS" get pods -l "leaderworkerset.sigs.k8s.io/name=$l" -o name | grep -q .; do
    sleep 5
  done
done

kubectl -n "$NS" scale lws "$(lws_for "$want")" --replicas=1
echo "started $want; follow startup logs and check /v1/models with:"
echo "  kubectl -n $NS logs -f $(lws_for "$want")-0 -c server"
echo "  curl -s https://llm.example.com/v1/models"
