# Talos Linux for an AI Home Lab

A practical field guide to building and operating a Kubernetes AI home lab on bare-metal Talos Linux. It covers why Talos fits GPU and unified-memory workloads, how to build immutable hardware schematics for NVIDIA and AMD accelerators, and how to run single-node and multi-node AI services with GitOps.

The serving stack leads with [Kindling AI](https://github.com/kindlingai) **Tessera** (`v0.6.0`), a Rust + NVRTC/HIP inference engine with zero Python or PyTorch runtime overhead, alongside public Kindling AI operational tools (`model-loader`, `talos-dgx-kernel`, `gr8`, `mentat`, `recipes`, and `realmark`). Where Kindling AI support is not available yet for a model or modality, the guide uses clean, digest-pinned upstream **vLLM** (`v0.34.0`) or **SGLang** images with zero startup patch scripts.

This repository includes a complete worked case study for running two NVIDIA DGX Spark (GB10) systems on Talos Linux with tensor-parallel LLM serving (`TP=2`) over 200 GbE ConnectX-7 RoCEv2 (see [DGX Spark case study](docs/case-study-dgx-spark.md) and [`manifests/examples/dgx-spark-tp2/`](manifests/examples/dgx-spark-tp2/)). All hostnames, domains, IP addresses, and MAC addresses in this repository are placeholders.

## Quick-start hardware paths

Pick the path that matches your nodes:

- **Single discrete NVIDIA GPU (x86_64):** Read [Why Talos](docs/01-why-talos-for-ai.md), build [`gpu-x86_64-open.yaml`](manifests/talos/schematics/gpu-x86_64-open.yaml) (or [`gpu-x86_64-nonfree.yaml`](manifests/talos/schematics/gpu-x86_64-nonfree.yaml) for pre-Turing cards), apply [`gpu-worker.patch.yaml`](manifests/talos/patches/gpu-worker.patch.yaml), deploy [GPU Operator values](manifests/k8s/gpu-operator/values.yaml), and launch the single-node Tessera Deployment in [`serving-single-node/`](manifests/k8s/serving-single-node/).
- **Unified-memory AMD APU (ROCm and NPU):** Build [`amd-apu-rocm.yaml`](manifests/talos/schematics/amd-apu-rocm.yaml), apply [`amd-apu-worker.patch.yaml`](manifests/talos/patches/amd-apu-worker.patch.yaml), deploy [`manifests/k8s/amd-gpu/generic-device-plugin.yaml`](manifests/k8s/amd-gpu/generic-device-plugin.yaml) for shared `/dev/kfd` and `/dev/dri/renderD128` slices, and run the same multi-arch Tessera image with `squat.ai/amdgpu: 1`.
- **Unified-memory NVIDIA GB10 and 2x DGX Spark (arm64 + RoCE):** Build [`dgx-spark-nonfree.yaml`](manifests/talos/schematics/dgx-spark-nonfree.yaml) (or use the 64 KiB open-driver installer from [`kindlingai/talos-dgx-kernel`](https://github.com/kindlingai/talos-dgx-kernel)), apply [`manifests/talos/examples/dgx-spark/worker-dgx-spark.patch.yaml`](manifests/talos/examples/dgx-spark/worker-dgx-spark.patch.yaml) with per-node fabric patches, follow [Multi-node RDMA and NCCL](docs/08-multi-node-rdma-and-nccl.md), and inspect [DGX Spark case study](docs/case-study-dgx-spark.md).
- **Multi-node heterogeneous cluster:** Start with [Cluster architecture](docs/02-cluster-architecture.md) for 3-node etcd HA, labels and taints, Flannel NRI NetworkPolicy enforcement, MetalLB, Gateway API, GitOps, secrets hygiene, and tiered storage in [Provisioning and storage](docs/04-provisioning-and-storage.md).

## Documentation index

`Last verified: 2026-12-06`

| Chapter | Scope | Last verified |
|---|---|---|
| 1. [Why Talos Linux for an AI home lab](docs/01-why-talos-for-ai.md) | Why immutable Talos beats mutable Linux and GPU-passthrough VMs, honest trade-offs, hardware profiles | 2026-12-06 |
| 2. [Cluster architecture](docs/02-cluster-architecture.md) | 3-node HA control plane, multi-arch node roles, discrete versus unified memory, network planes, GitOps, secrets, registry mirror | 2026-12-06 |
| 3. [Talos images and drivers](docs/03-talos-images-and-drivers.md) | Image Factory schematics (x86_64 NVIDIA, arm64 GB10, `talos-dgx-kernel`, AMD APU, mini-PCs), kernel args, sysctls, `RLIMIT_MEMLOCK`, udev rules | 2026-12-06 |
| 4. [Provisioning and storage](docs/04-provisioning-and-storage.md) | Maintenance-mode discovery, layered patches, NVMe `VolumeConfig` and `UserVolumeConfig`, `extraMounts`, Longhorn, NFS, kubelet eviction | 2026-12-06 |
| 5. [GPU and accelerator sharing](docs/05-gpu-and-accelerator-sharing.md) | NVIDIA GPU Operator on Talos, time-slicing, AMD ROCm slicing, PriorityClasses, admission guardrails, backfilling, clock caps | 2026-12-06 |
| 6. [Model storage and caching](docs/06-model-storage-and-caching.md) | Local NVMe versus NAS, pinned `model-sync`, two-tier `kindlingai/model-loader`, offline serving, `TESSERA_KERNEL_CACHE` and Python engine caches | 2026-12-06 |
| 7. [Serving AI workloads](docs/07-serving-ai-workloads.md) | Primary Tessera serving (CUDA and ROCm), `gr8` and upstream vLLM/SGLang fallbacks, KEDA scale-to-zero, LiteLLM router, LeaderWorkerSet TP=2 | 2026-12-06 |
| 8. [Multi-node RDMA and NCCL](docs/08-multi-node-rdma-and-nccl.md) | Switched and direct-cable 200 GbE RoCEv2 for native-verbs Tessera/`gr8` and NCCL vLLM/SGLang, inbox `mlx5` modules, RDMA plugin, 4-layer validation | 2026-12-06 |
| 9. [Observability and benchmarking](docs/09-observability-and-benchmarking.md) | DCGM, per-process unified-memory attribution, `node-exporter` flags, Talos alert fixes, Tessera `/metrics`, RealMark and GuideLLM benchmarking | 2026-12-06 |
| 10. [Talos gotchas](docs/10-talos-gotchas.md) | Universal Talos plus GPU traps and hardware/RDMA edge cases | 2026-12-06 |
| 11. [Troubleshooting](docs/11-troubleshooting.md) | Symptom, diagnostic command, and fix cookbook across Talos, GPUs, storage, ingress, LWS, and RDMA | 2026-12-06 |
| 12. [Upgrades and acceptance checklist](docs/12-upgrades-and-checklist.md) | Powercycle upgrades, declarative `tuppr` and Renovate workflows, backups, acceptance checks, operating rules | 2026-12-06 |
| Case Study. [2x NVIDIA DGX Spark (GB10) worked build](docs/case-study-dgx-spark.md) | Dual-root ConnectX-7 topology, `talos-dgx-kernel` 64 KiB finding, kernel-arg tests, Tessera, `gr8`, and upstream vLLM benchmarks | 2026-12-06 |

## Repository layout

```text
docs/                                    12 topic chapters + 2x DGX Spark worked case study
manifests/
  talos/
    schematics/                          Image Factory schematics (x86_64 NVIDIA, AMD APU, GB10)
    patches/                             Generic NVIDIA GPU and AMD APU worker patches
    examples/dgx-spark/                  2x DGX Spark worker and ConnectX-7 fabric patches
  k8s/
    gpu-operator/                        Helm values (4x/8x time-slicing) + PriorityClasses
    amd-gpu/                             generic-device-plugin DaemonSet for shared AMD APU slices
    model-sync/                          Pinned Hugging Face catalog + bounded-memory sync DaemonSet
    serving-single-node/                 Single-GPU Tessera Deployment, Service, HTTPRoute, SSE filter
    llm-router/                          LiteLLM + unprivileged keyless-LAN nginx sidecar router
    lws/                                 LeaderWorkerSet OCI chart (v1.1.0) ArgoCD app + values
    rdma-shared-device-plugin/           ConnectX / mlx5 shared RDMA device plugin
  examples/dgx-spark-tp2/                2x DGX Spark TP=2 LWS manifests (Tessera + stock vLLM) + switch script
bench/                                   Parameterized GuideLLM matrix, matched decode, needle tests
results/                                 Guide for saving local benchmark runs + links to published recipe data
```

## Versions tested

- Talos Linux `v1.14.x` (`v1.14.1` stock DGX Spark baseline; `v1.14.6+` for `amd-npu`; `v1.14.7-dgx1022.12` via [`kindlingai/talos-dgx-kernel`](https://github.com/kindlingai/talos-dgx-kernel)), Kubernetes `v1.36`-`v1.37`
- NVIDIA driver `580` LTS (`580.196.07` via Talos `v1.14.6`-`v1.14.7` official extensions; `580.178.04` on Talos `v1.14.1` baseline and `talos-dgx-kernel` `v1.14.7-dgx1022.12`)
- NVIDIA GPU Operator `v26.7.3`, LeaderWorkerSet `v1.1.0` (`oci://registry.k8s.io/lws/charts/lws`)
- RDMA shared device plugin `v1.5.4`
- Kindling AI **Tessera** `v0.6.0` (`ghcr.io/kindlingai/tessera:v0.6.0`), **model-loader** `v0.1.12`, **gr8** `v1.8.0`, **mentat** `v0.28.0`
- Upstream **vLLM** `v0.34.0` (`vllm/vllm-openai:v0.34.0`) and **SGLang** (fallback where Kindling AI support is not available yet)
- GuideLLM `v0.7.4` and Kindling AI **RealMark** (`kindlingai/realmark`)

## Credits

- [Kindling AI](https://github.com/kindlingai) for [Tessera](https://github.com/kindlingai/tessera), [recipes](https://github.com/kindlingai/recipes), [model-loader](https://github.com/kindlingai/model-loader), [talos-dgx-kernel](https://github.com/kindlingai/talos-dgx-kernel), [gr8](https://github.com/kindlingai/gr8), [mentat](https://github.com/kindlingai/mentat), and [RealMark](https://github.com/kindlingai/realmark)
- [Sidero Labs](https://github.com/siderolabs) for Talos Linux, official system extensions, and Image Factory
- [NVIDIA GPU Operator](https://github.com/NVIDIA/gpu-operator) for Kubernetes GPU device plugin and DCGM integration
- [vLLM](https://github.com/vllm-project/vllm) and [SGLang](https://github.com/sgl-project/sglang) for open-source inference engines
- [Kubernetes LeaderWorkerSet](https://github.com/kubernetes-sigs/lws) for multi-node distributed serving orchestration

## License

Documentation is licensed under CC BY 4.0. Scripts and manifests written for this repository are licensed under MIT. Model weights referenced in examples and benchmarks remain governed by the licenses stated on their upstream Hugging Face model cards.
