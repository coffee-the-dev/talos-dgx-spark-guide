# Worked case study of two NVIDIA DGX Spark nodes on Talos

This case study documents a complete 2-node NVIDIA DGX Spark (GB10) build joined as arm64 workers to an existing Talos Linux cluster. It details hardware layout, kernel experiments, measured Kindling AI Tessera, `gr8`, and stock upstream vLLM benchmarks, and operational lessons. Matching manifests live in [`manifests/talos/examples/dgx-spark/`](../manifests/talos/examples/dgx-spark/) and [`manifests/examples/dgx-spark-tp2/`](../manifests/examples/dgx-spark-tp2/), and local benchmark capture instructions live in [`results/README.md`](../results/README.md).

## Hardware topology and platform constraints

```text
          Kubernetes / management LAN (10 GbE, Realtek r8169)
     mgmt NIC                          mgmt NIC
  +-------------+                  +-------------+
  |   spark-0   |                  |   spark-1   |
  |  GB10 GPU   |                  |  GB10 GPU   |
  |  128 GB     |                  |  128 GB     |
  |  unified    |                  |  unified    |
  |  CX-7 ======+== QSFP DAC ======+====== CX-7  |
  +-------------+   direct, 200G   +-------------+
```

- **Node specs**: NVIDIA GB10 SoC (arm64), 128 GB unified LPDDR5X memory rated at 273 GB/s, internal 4 TB NVMe (`/dev/nvme0n1`), onboard 10 GbE Realtek `r8169` management NIC (`enP7s7`), and a dual-port 200 GbE ConnectX-7 NIC.
- **Role**: joined as worker nodes only (no etcd). Management and pod traffic use the 10 GbE NIC; Spark-to-Spark tensor-parallel traffic uses the ConnectX-7 QSFP link with static addresses, MTU `9000`, and no default route.
- **Storage split**: `EPHEMERAL` capped at 500 GiB (537 GB formatted `/var`) and a fixed 3 TiB XFS `UserVolumeConfig` (`u-models`, 3.3 TB formatted at `/var/mnt/models`).
- **Firmware tested**: BIOS `5.36`, EC `0x03000508`, SoC `0x02009b0b`. Firmware had no measurable effect on benchmark results.
- **Scaling past two nodes**: larger Spark fleets (4+ nodes) replace the direct QSFP DAC with a 200 GbE RoCE switch mesh and split the MTU `1500` management rail from a dedicated MTU `9000` RDMA rail (see [multi-node RDMA and NCCL](08-multi-node-rdma-and-nccl.md)).

### Dual-root ConnectX-7 single-cable layout

Plugging one QSFP DAC into port 0 exposes two `Up` 200 Gb/s PCIe functions on each Spark, wired to two separate PCIe Gen5 x4 roots that share the same physical port:

- `enp1s0f0np0` (PCIe `0000:01:00.0`, RDMA HCA `mlx5_0`) on `10.100.0.0/24`
- `enP2p1s0f0np0` (PCIe `0002:01:00.0`, RDMA HCA `mlx5_2`) on `10.101.0.0/24`

Both `f1np1` functions stay `DOWN`. Pin the management NIC by `driver: r8169` and each ConnectX function by `permanentAddr` (see [`spark-0-fabric.yaml`](../manifests/talos/examples/dgx-spark/spark-0-fabric.yaml) and [`spark-1-fabric.yaml`](../manifests/talos/examples/dgx-spark/spark-1-fabric.yaml)). Because both active functions share one physical L2 segment, set `net.ipv4.conf.all.arp_ignore: "1"` and `net.ipv4.conf.all.arp_announce: "2"` to prevent RoCE `IBV_WC_RETRY_EXC_ERR` failures on the second subnet.

### Unified memory and confirmed platform limits

- **No GPUDirect RDMA**: GPU memory is unified host memory, so GPUDirect RDMA is unsupported on GB10. Omit `nvidia-peermem`, DMA-BUF GPUDirect, GDRCopy, `nvidia-gdrdrv-device`, `nvidia-fabricmanager` (no NVSwitch), and GPU Operator `driver.rdma.enabled`. Expect `ib_write_bw --use_cuda_dmabuf` to fail.
- **No MIG and no framebuffer accounting**: GB10 supports time-slicing only, and `nvidia-smi` prints `Memory-Usage: Not Supported`. Monitor host `MemAvailable` and per-process GPU memory attribution (see [observability and benchmarking](09-observability-and-benchmarking.md)).
- **Shared 128 GB pool**: model weights, KV cache, CUDA graphs, page cache, OS services, and co-located containers all draw from the same 128 GB pool. Eager safetensors loading in Python engines stages shards in anonymous memory and OOM-kills both ranks; lazy/mmap loading stays in reclaimable page cache. Launching a heavy `kubectl exec python3` inside a tight container can OOM-kill an active inference rank.

## Stock 4 KiB kernel versus `kindlingai/talos-dgx-kernel` 64 KiB kernel

### Stock Talos 4 KiB kernel

Stock Talos `v1.14.1` (4 KiB page size) requires the proprietary NVIDIA LTS extension ([`dgx-spark-nonfree.yaml`](../manifests/talos/schematics/dgx-spark-nonfree.yaml), schematic ID `2c3e2f033ecf0565e7700c66011e47fc3f0c68a83b6b76afd5fb8d106e8fb052`, driver `580.178.04`):

- `siderolabs/nonfree-kmod-nvidia-lts`
- `siderolabs/nvidia-container-toolkit-lts`
- Kernel args: `arm64.nobti`, `pci=pcie_bus_safe`

The stock open-module extension (`siderolabs/nvidia-open-gpu-kernel-modules-lts`, retained as [`dgx-spark-open-DO-NOT-USE.yaml`](../manifests/talos/schematics/dgx-spark-open-DO-NOT-USE.yaml)) triggers an RCU stall on CPU 0 during boot before `apid` starts. Using the stock proprietary module gives up nothing on GB10 because GPUDirect RDMA is unsupported on the platform.

### Kindling AI 64 KiB open-driver kernel (`talos-dgx-kernel`)

Kindling AI publishes a ready-to-install Talos `v1.14.7` arm64 kernel image series at [`kindlingai/talos-dgx-kernel`](https://github.com/kindlingai/talos-dgx-kernel) (`ghcr.io/kindlingai/talos-dgx-kernel/installer:v1.14.7-dgx1022.12-open-64k`, alongside `open-4k` and `proprietary-4k` variants). It compiles the unmodified Talos 6.18.65 kernel with 64 KiB CPU pages, applies open-driver GPU TLB-flush (for copy-engine ATS faults on 64 KiB kernels) and GPU leaf-table packing patches, bundles the `dispram` service, and adds startup-race fixes for `nvidia-persistenced` and `nvidia-cdi-gen`.

Switching from stock 4 KiB Talos to the 64 KiB open-driver kernel delivered **10-14% faster LLM token decode** on GB10 hardware. When running a 64 KiB page-size kernel, disable Transparent Huge Pages via a Talos `SysfsConfig` document (`kernel.mm.transparent_hugepage.enabled: never`) so oversized hugepage allocations do not starve unified memory.

## Kernel argument and platform experiments

Every kernel argument was tested with one change per upgrade and compared against the repeat-run noise floor (~1% on single-stream matched decode):

- **`pci=pcie_bus_safe` (kept, required)**: raises PCIe `MaxPayload` (128 B -> 512 B, matching DGX OS). Measured NCCL all-reduce (2 ranks, BF16, 32-512 MiB) jumped on one ConnectX-7 root (96 -> 111 Gb/s) and across both roots at default 8 channels (131-163 -> 178-189 Gb/s vs 173-178 Gb/s at 4 channels).
- **`arm64.nobti` (kept)**: prevents ARM Branch Target Identification faults inside the NVIDIA kernel module.
- **`iommu.passthrough=1` (rejected, breaks GPU)**: leaves GB10 unable to initialize (`NVRM: RmInitAdapter failed! (0x62:0x1a:2631)`) even across two cold power cycles on driver `580.178.04`, and the node advertises `nvidia.com/gpu: 0`. Leave Talos's default IOMMU DMA translation enabled.
- **Tested no-ops (all reverted)**:
  - `init_on_alloc=0` (inside 1% noise floor on decode and NCCL)
  - `pcie_aspm.policy=performance` (ASPM is already disabled on every PCIe link)
  - `pci=pcie_bus_perf` (slightly slower than `pci=pcie_bus_safe`)
  - `preempt=none` (unrecognized by this Talos kernel)
  - Disabling scheduler features `WA_IDLE`, `WA_WEIGHT`, `CACHE_HOT_BUDDY`, `PICK_BUDDY`, and `DELAY_DEQUEUE` via `/sys/kernel/debug/sched/features` (no measurable decode effect)
  - CPU governor `performance`, GPU clock lock `3,003 MHz` (accepted with zero effect; GB10 holds ~2.5 GHz under load), and stopping DCGM exporter (no measurable effect)
- **Real-time 5G RAN settings (skipped)**: `1 GiB` hugepages, `idle=poll`, `isolcpus`, and `nohz_full` target radio timing and permanently reserve 32 GiB of unified memory needed for KV cache.

## Tessera TP=2 benchmarks on 2x DGX Spark

The serving results below come from verified, commit-pinned runs published in [`kindlingai/recipes`](https://github.com/kindlingai/recipes). Those runs were measured on 64 KiB page-size DGX / Kindling Spark OS builds over dual-lane 200 GbE ConnectX-7 RoCEv2; stock 4 KiB Talos with `pci=pcie_bus_safe` runs close to parity, and [`kindlingai/talos-dgx-kernel`](https://github.com/kindlingai/talos-dgx-kernel) (`open-64k`) matches the 64 KiB page-size kernel environment directly on Talos.

### Hy4-flash (220B-A12B) EXLR8 `k4`

- **Model and commit**: `kindlingai/Hy4-flash-exlr8-k2-k3-k4@e423a851` (155.5B MoE backbone, 63.5B Engram table, native vision tower, built-in 0.85B DFly2 drafter)
- **Engine and date**: Tessera `v0.5.1+` (`--manifest k4 --weight-dtype mxfp8 --dtype :operand=bf16 --kv-dtype int4 --mtp 5 --spec-len 5 --moe tp --sums arx`, zero env vars), measured `2026-12-02`
- **KV capacity**: `11 x 1M` pooled INT4 KV (`11,534,336` tokens, `--slots 11`, ~6.5 GiB OS headroom per rank)
- **Quality checks**: 128K needle recall PASS (`131,182` tokens, 0 suspect), Count-to-200 PASS (`3/3`)
- **Kubernetes manifest**: [`manifests/examples/dgx-spark-tp2/lws-tessera-hy4-flash.yaml`](../manifests/examples/dgx-spark-tp2/lws-tessera-hy4-flash.yaml)

| Metric | Value | Notes |
|---|---:|---|
| C=1 decode (code) | 71.7 tok/s | BatchDfly `k=5`, `160 ms` TTFT |
| C=1 decode (prose) | 32.4 tok/s | BatchDfly `k=5` |
| C=1 decode (structured) | 92.7 tok/s | BatchDfly `k=5` |
| C=1 decode (counting) | 102.9 tok/s | BatchDfly `k=5` |
| BatchDfly concurrency (C=1 / C=2 / C=4 / C=8) | 48.9 / 81.5 / 100.5 / 122.5 tok/s | `1.05 s` p50 / `1.15 s` p90 TTFT at C=8, 0 failed |
| Cold prefill (8K / 32K / 128K) | 1,154 / 1,508 / 1,525 tok/s | Flat scaling through 128K |

### Qwen3.8-Flash-Next EXLR8 `bit300`

- **Model and commit**: `kindlingai/Qwen3.8-Flash-Next-exlr8@9eac06b3` (EXLR8 3.00-bit, FP8 KV, bundled DFlash2 drafter)
- **Engine and date**: Tessera `v0.4.15`, measured `2026-11-30`
- **KV capacity**: `30 x 262K` dedicated slots (`7,864,320` FP8 KV tokens)
- **Quality checks**: `87.59%` pooled (`755/862`) on the 862-task frozen evaluation
- **Kubernetes manifest**: [`manifests/examples/dgx-spark-tp2/lws-tessera-qwen38.yaml`](../manifests/examples/dgx-spark-tp2/lws-tessera-qwen38.yaml)

| Metric | Value | Notes |
|---|---:|---|
| Official RealMark RIPAL | 2,338.3 Grade A | +36.7% over vLLM NVFP4 (`1,710.2 A`) on identical 2x Spark hardware |
| Shallow decode (C=1 / C=4 aggregate) | 156.1 / 368.0 tok/s | `390.4` tok/s peak at C=4 |
| RealMark decode at 81K-103K ctx (C=1 / C=2 / C=4) | 77.2 / 125.6 / 199.9 tok/s | `0.12 / 0.18 / 0.25 s` p50 TTFT |
| Live C=30 stress test | 245.5 tok/s | Aggregate across 30 simultaneous streams |
| Prefill (8K / 32K / 128K) | 2,716 / 2,716 / 1,923 tok/s | Cold prefill |

## Single-node Tessera across all three cluster hardware profiles

One multi-arch image (`ghcr.io/kindlingai/tessera:v0.6.0`) serves NVIDIA unified-memory GB10, AMD APU ROCm (`gfx1151`), and discrete x86_64 NVIDIA GPUs. Throughput units stay strictly separated by modality.

### Text and vision-language models on 1x DGX Spark (tok/s)

| Model and weights commit | Tessera version and date | C=1 decode (code / prose / structured) | Concurrency (C=4 / C=8) | Prefill | Capacity and footprint |
|---|---|---|---|---|---|
| `Qwen4-35B-A3B` EXLR8 `k4` (`@96d0fd41`) | `v0.6.0`, `2026-12-06` | `93.1 / 86.2 / 110.6 tok/s` | `270.7 / 359.7 tok/s` | `4,082 / 3,588 / 3,619 tok/s` (2K / 8K / 32K) | 2M FP8 KV (8 slots), `49.79 GiB` (`+66.8 GiB` headroom) |
| `Inkling-2-Mini` EXLR8 `bit225` (`@13a7cf93`) | Tessera, `2026-11-30` | `90.8 / 58.0 / 113.3 tok/s` | `231.8 / 370.7 tok/s` | `2,830 / 3,238 tok/s` (8K / 32K) | `5 x 1M` FP8 KV (`5.24M` tokens), RealMark `1,509.5` mean |

### Embeddings on 1x AMD APU ROCm (`embed tok/s`)

- **Model**: `kindlingai/Qwen3-VL-Embedding-8B-exlr8-k4` on 1x AMD Strix Halo ROCm `gfx1151` (`squat.ai/amdgpu: 1`, `supplementalGroups: [44]`)
- **Engine and date**: Tessera `v0.4.19` (`--task embed`), measured `2026-12-03`
- **Measured performance**: **93 ms** query p50, **1,226 embed tok/s** (C=1) and **2,096 embed tok/s** (C=16) on 500-token documents, with **6.69 GB** unified memory.

### Batch speech recognition on 1x discrete NVIDIA GPU (`x real-time`)

- **Model**: `kindlingai/Qwen3-ASR-1.7B-exlr8-k4` on 1x RTX 2080 8 GB (`sm_75`)
- **Engine and date**: Tessera `v0.5.1` (`/v1/audio/transcriptions`, `--kv-store off`), measured `2026-12-03`
- **Measured performance**: **29.7x real-time** (2.6x faster than FP16 vLLM at 11.3x real-time), **1.61% / 3.40%** LibriSpeech WER (matching FP16 vLLM at 1.60% / 3.29%), **3.65 GiB** peak VRAM, and **4.4 s** warm boot.

## Kindling AI `gr8` and stock upstream vLLM alternatives

### Kindling AI `gr8` for migrating GB10 flagships and native CUDA TTS

Until remaining recipes migrate to Tessera, [`kindlingai/gr8`](https://github.com/kindlingai/gr8) covers three key GB10 workloads using digest-pinned images and its official LeaderWorkerSet Helm chart:

- **`GLM-5.3-Flash` on 2x DGX Spark** (`gr8` `v1.2.0+`, `kindlingai/glm-5.3-flash-exlr8-k2-k3-k4`, EXLR8 `bit349`, 2.1M INT4 KV): **76.5** code / **41.8** prose / **93.1** structured tok/s, **1,670 / 1,729 / 1,595** tok/s prefill (8K / 32K / 128K), 128K needle PASS.
- **`GLM-5.3` (743B) on 2x DGX Spark** (`gr8` `v1.6.0+`, `kindlingai/glm-5.3-exlr8-k2-k3-k4@501d2598`, measured `2026-11-28`, EXLR8 `bit225`, 172K 4-bit MLA latent KV + 48 GB NVMe SSD KV store): **47.0** code / **26.0** prose / **56.4** structured tok/s, **443 / 418 / 369** tok/s cold prefill (8K / 32K / 128K), RealMark **935.5 Grade A** (`72.9 tok/s` C=4 aggregate decode, `99.2%` prefix cache hit across 307K active C=4 context), 128K needle PASS.
- **`Drama 3` native CUDA TTS on 1x DGX Spark** (`gr8` `v1.7.0+`, `kindlingai/drama-3-exlr8@95b21251`, measured `2026-11-29`, EXLR8 `bit300`, 44.1 kHz codec): **48.6 ms** TTFA p50, **0.259 RTF** at C=1 (`3.86 audio-s/s`), **8.14 audio-s/s** at C=4 (1.94x SGLang-Omni baseline), **10.95 audio-s/s** at C=8, **14.4 GiB** peak unified RAM (compared to ~50 GiB on SGLang-Omni), and **3.93 s** warm boot.

### Stock upstream vLLM `v0.34.0` where Kindling AI support is pending

For models without a Kindling AI engine recipe yet, run clean, digest-pinned upstream `vllm/vllm-openai:v0.34.0` (`sha256:20fdb089454afbb324efa4110a2c025ff7b27cc1a086e07aa580b18df8ad1ce1`, which bundles `b12x` and precompiled FlashInfer kernels with zero startup patches). Reference manifest: [`manifests/examples/dgx-spark-tp2/lws-vllm-nemotron-vl.yaml`](../manifests/examples/dgx-spark-tp2/lws-vllm-nemotron-vl.yaml).

Published [`kindlingai/recipes`](https://github.com/kindlingai/recipes) figures for `nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4@ae136832` paired with the companion official NVIDIA DFlash drafter `nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4-LiLiCorr@292bf1ef` (measured on `nightly-3f1bcfd8` with `b12x`, bundled into `v0.34.0`; GPU clocks capped at 2,000 MHz on TP=2):

| Configuration | `tg128` decode | 512-tok decode (prose / code) | 8K prefill | Concurrency | Long-context check |
|---|---:|---|---:|---|---|
| 1x DGX Spark (drafter) | 40.9 tok/s | 25-26 tok/s | 3,058 tok/s | 1 stream (`1M` ctx) | 250K needle PASS (`1spark-nospec`) |
| 2x DGX Spark TP=2 `balanced` (`b12x`, 4-tok drafter) | 65.0 tok/s | 43-44 / 59-74 tok/s | 3,314-3,372 tok/s | `129 tok/s` at C=10 (`llama-benchy`) | 250K needle PASS (`102 s` TTFT) |
| 2x DGX Spark TP=2 `decode` (`marlin`, 4-tok drafter) | 64.1 tok/s | 44-46 / 71-79 tok/s | 2,798-3,014 tok/s | `155 tok/s` code at C=4 (`141` `llama-benchy`) | 250K needle PASS (`113 s` TTFT) |

## Platform optimization log and operational lessons

Each row reflects a single isolated change evaluated on DGX Spark hardware:

| Change | Measured effect | Kept |
|---|---|---|
| `vm.compaction_proactiveness=0` | Neutral on short runs; prevents 4-5 s stalls every ~37 s under memory pressure. | Yes |
| `tesserax compact-memory` init container | Compacts fragmented host pages before model load when `vm.compaction_proactiveness=0` stays enabled. | Yes |
| `arp_ignore=1`, `arp_announce=2` | Fixed RoCE `IBV_WC_RETRY_EXC_ERR` on the second ConnectX subnet. | Yes (required) |
| Kernel arg `pci=pcie_bus_safe` | PCIe MaxPayload 128 -> 512 B; NCCL all-reduce 131-163 -> 178-189 Gb/s. | Yes (required) |
| `kindlingai/talos-dgx-kernel` (`open-64k`) | +10-14% LLM decode speed over stock 4 KiB Talos, plus `dispram` and toolkit startup fixes. | Yes (recommended) |
| `NCCL_MAX_NCHANNELS=4` (from 8) | Masked the 128 B MaxPayload bug (151 -> 162 Gb/s). After `pci=pcie_bus_safe`, default 8 channels is faster (178-189 vs 173-178 Gb/s). | No (after `pcie_bus_safe`) |
| `NCCL_MAX_NCHANNELS=16` | Fabric dropped to 126 Gb/s, prefill -3%. | No |
| CPU governor `performance` | Within noise. | No |
| GPU clock lock `3,003 MHz` | Accepted with zero effect; GB10 holds ~2.5 GHz under load. | No |
| Disabling DCGM exporter | No measurable effect. | No |
| Persist `TESSERA_KERNEL_CACHE` (and Python engine caches for vLLM) on local PVC | Reuses compiled NVRTC/HIP kernels (and Triton/Inductor/`.pyc` files on vLLM) across restarts. | Yes |

Five operational practices carry the biggest impact across daily serving:

1. **Enable prefix caching (`--reuse-prefix`).** Multi-turn coding agents resend 25K-128K tokens of system prompt and tool history on every turn. Prefix reuse collapses repeat TTFT to fractions of a second (`0.20-0.32 s` cached TTFT on 8K-128K prompts and `99.2%` cache hits on RealMark).
2. **Run `tesserax compact-memory` ahead of large unified-memory loads.** Keeping `vm.compaction_proactiveness=0` eliminates decode jitter, while a one-shot compaction init container prevents allocation failures after model switches.
3. **Persist `TESSERA_KERNEL_CACHE=/cache/kernels`.** Mounting a disposable `local-path` PVC at `/cache` lets Tessera run with `readOnlyRootFilesystem: true` and skip NVRTC/HIP kernel compilation on warm restarts.
4. **Budget unified memory offline with `tesserax size`.** Confirm weight and KV pool footprints ahead of deployment so every GB10 rank retains at least `5-6.5 GiB` of `MemAvailable` headroom.
5. **Pin digest-immutable prebuilt images.** Using official `ghcr.io/kindlingai/tessera:v0.6.0`, `ghcr.io/kindlingai/gr8:v1.8.0`, and `vllm/vllm-openai:v0.34.0` images removes runtime patch scripts and keeps pod boots repeatable.

## Measured hardware ceilings

- **Memory bandwidth**: GPU reads sustain 220-240 GB/s (80-88% of the 273 GB/s hardware spec), which sets the decode ceiling as MoE expert weights stream every step.
- **Clocks and thermals**: GB10 sustains ~2.5 GHz at 38-45 W under continuous inference with zero throttling.
- **RoCE and NCCL**: `ib_write_bw` reaches 97.5 Gb/s per ConnectX-7 function (~182 Gb/s combined, 1.5 us latency); NCCL all-reduce reaches 178-189 Gb/s at default 8 channels (~111 Gb/s per root) with `pci=pcie_bus_safe`.
- **Talos versus DGX OS parity**: with `pci=pcie_bus_safe` enabled on stock 4 KiB Talos, TP=2 decode lands within 3.5-7% of published 64 KiB DGX OS figures, and switching to the 64 KiB [`kindlingai/talos-dgx-kernel`](https://github.com/kindlingai/talos-dgx-kernel) (`open-64k`) image pushes decode another 10-14% faster.
