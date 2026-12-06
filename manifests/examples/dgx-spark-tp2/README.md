# 2x DGX Spark TP=2 worked example

One LeaderWorkerSet per model across two NVIDIA DGX Spark (GB10) workers over
200 GbE ConnectX-7 RoCEv2. Only one LeaderWorkerSet runs at a time on port
`8100`. Toggle with `./switch-model.sh hy4|qwen38|nemotron`.

- `lws-tessera-hy4-flash.yaml`: Hy4-flash (220B-A12B) EXLR8 `k4` on
  [Kindling AI Tessera](https://github.com/kindlingai/tessera) `v0.6.0`
  (`--moe tp --sums arx --verbs mlx5_0:3,mlx5_2:3`, native `libibverbs` RDMA
  without NCCL, 11x 1M INT4 KV, built-in DFly2 drafter; `replicas: 1`, default
  active configuration).
- `lws-tessera-qwen38.yaml`: Qwen3.8-Flash-Next EXLR8 `bit300` on Tessera
  `v0.6.0` (bundled DFlash2 drafter, 30x 262K FP8 KV, native `libibverbs` RDMA;
  `replicas: 0`).
- `lws-vllm-nemotron-vl.yaml`: Nemotron 3.5 Super VL 120B-A12B NVFP4 on stock
  upstream `vllm/vllm-openai:v0.34.0` (digest-pinned, zero custom patch
  scripts, TP=2 over NCCL/RoCEv2 with b12x backends and the LiLiCorr DFlash
  drafter; `replicas: 0`).

For multi-node GB10 models whose recipes currently target Kindling AI `gr8`
(`GLM-5.3`, `GLM-5.3-Flash`, and `DeepSeek-V4.1-Flash`), use the official
LeaderWorkerSet Helm chart in
[`kindlingai/gr8`](https://github.com/kindlingai/gr8).

## Placeholders to replace before applying

- `kubernetes.io/hostname: spark-0` and `spark-1` in `lws-*.yaml`
- `10.100.0.10` and `10.100.0.11` fabric addresses in `lws-*.yaml`
- `mlx5_0:3,mlx5_2:3` HCA and RoCEv2 GID pairs (verify with `show_gids`)
- `enp1s0f0np0` RDMA interface name in `lws-vllm-nemotron-vl.yaml` if your
  hardware names differ
- `llm.example.com` and Gateway `parentRefs` in `httproute.yaml`

Weights mount read-only from `/var/mnt/models`. See
[`manifests/k8s/model-sync/catalog.yaml`](../../k8s/model-sync/catalog.yaml) for
pinned revisions,
[`kindlingai/recipes`](https://github.com/kindlingai/recipes) for published
model settings and benchmarks, and
[`docs/case-study-dgx-spark.md`](../../../docs/case-study-dgx-spark.md) for full
hardware context and measurements.
