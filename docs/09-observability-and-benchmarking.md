# 9. Observability and benchmarking

## Bottom line

Default Kubernetes monitoring misses unified-memory GPU usage and fires noisy false alerts on immutable Talos roots. Combine DCGM, hardware-tuned `node-exporter`, per-process GPU memory attribution, and native inference `/metrics` (Tessera, `gr8`, vLLM, and SGLang) with reproducible benchmarks that defeat prefix-cache inflation and track host telemetry at 1 Hz.

## Observability for Talos AI nodes

### DCGM exporter and unified-memory gaps

The NVIDIA GPU Operator deploys `dcgm-exporter`, which accurately reports SM utilization, clocks, power draw, temperatures, and XID hardware errors on both discrete GPUs and GB10. On unified-memory hardware, framebuffer memory metrics are unsupported (`nvidia-smi` outputs `Memory-Usage: Not Supported`), and per-container breakdown under time-slicing is limited.

Treat host `MemAvailable` and kernel memory pressure (`node_pressure_memory_waiting_seconds_total`) as your primary capacity metrics on unified-memory nodes.

### Per-process GPU memory attribution

Because unified-memory GPU buffers allocate from host RAM outside pod cgroup accounting, `kubectl top` and container memory limits under-report serving footprints by tens of gigabytes.

Bridge that blind spot with a small non-root `hostPID: true` DaemonSet (`runtimeClassName: nvidia`, `NVIDIA_VISIBLE_DEVICES=all`, `NVIDIA_DRIVER_CAPABILITIES=utility`) on NVIDIA nodes:

1. Query `nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits` on scrape or a short cache interval.
2. Read `/proc/<pid>/cgroup` for each reported host PID to extract `pod_uid` and `container_id`.
3. Export a Prometheus gauge labeled by `pod_uid` and `container_id`, then join it in Grafana against `kube_pod_info` to attribute GPU memory directly to Kubernetes pods and namespaces.
4. Expose a separate lightweight `/healthz` route for `readinessProbe` and `livenessProbe` checks so kubelet probes never spawn extra synchronous `nvidia-smi` subprocesses on top of 15 s Prometheus scrapes.

### Tuning prometheus-node-exporter for GB10 and AMD GPUs

Two collector flags prevent scrape failures and expose native AMD telemetry:

- **`--no-collector.cpufreq`**: required on GB10 nodes. The default `cpufreq` collector hangs on GB10 sysfs reads and causes 503 scrape timeouts.
- **`--collector.drm`**: enable on AMD GPU and APU nodes to export GPU busy percentage, VRAM usage, and GTT allocations directly through `node-exporter`.

When overriding `extraArgs` in Helm values, preserve the chart's default filesystem ignore flags so pseudo-filesystems stay excluded.

### Fixing Talos and unified-memory alert noise

Two stock kube-prometheus-stack alert groups generate chronic false positives on Talos AI clusters:

1. **Read-only squashfs root filesystems.** Talos mounts immutable squashfs roots (`fstype="rootfs"`) that always report 97-99% full. Disable the default `NodeFilesystemAlmostOutOfSpace` and `NodeFilesystemSpaceFillingUp` rules and replace them with custom rules filtering `fstype!="rootfs"`.
2. **High host memory on unified-memory AI nodes.** Healthy serving nodes holding loaded weights and KV pools sit above 90-95% host RAM utilization. Exclude unified-memory workers from default `NodeMemoryHighUtilization` alerts by joining on Kubernetes node labels (for example `label_hardware_nvidia_com_gb10="true"` or `label_accelerator="amd-apu"`). Label-based exclusions survive node additions and IP renumbering cleanly. Add a dedicated alert for unified-memory nodes that triggers only when memory crosses a tight floor (such as 98% used or `MemAvailable < 4 GiB`).

### Offloading log collection from GPU nodes

File-tailing log agents consume CPU and host page cache on every node. Exclude GPU workers from your file-tailing log-shipper DaemonSet (such as Grafana Alloy) and run a single API-polling Alloy Deployment on a general-purpose node using `loki.source.kubernetes`.

Verify that the API-polling Deployment's node-label selector includes every GPU hardware class (both NVIDIA and AMD APU labels), or untargeted GPU nodes will drop out of Loki silently.

### Inference metrics, sidecar proxies, and log-derived alerts

- **Native `/metrics` scraping**: create a `ServiceMonitor` for every Tessera, `gr8`, vLLM, and SGLang Deployment ([`manifests/k8s/serving-single-node/servicemonitor.yaml`](../manifests/k8s/serving-single-node/servicemonitor.yaml)). Tessera exports request counters (`tessera:chat_requests_total`, `tessera:embedding_requests_total`, `tessera:audio_requests_total`), KV pool gauges and prefix-cache counters (`vllm:kv_cache_size_tokens` and `vllm:kv_active_tokens` compatibility gauges alongside `tessera:kv_worst_tokens`, `tessera:kv_live_runs`, `tessera:kv_kept_runs`, `tessera:kv_hits_total`, and `tessera:kv_misses_total`), and as of `v0.6.0` speculative decoding counters (`tessera:spec_verify_steps_total`, `tessera:spec_draft_tokens_total`, and `tessera:spec_accepted_tokens_total`). `gr8`, vLLM, and SGLang expose parallel Prometheus gauges for TTFT, inter-token latency, active and queued requests, KV utilization, and draft acceptance.
- **Lightweight `metrics-proxy` sidecar**: specialized audio or vision servers often lack Prometheus endpoints. Place a tiny HTTP reverse-proxy sidecar (for example a compiled Go binary) in the same pod to record request totals, status codes, latency histograms, and active streaming connections without touching the inference engine.
- **Log-derived failure counters**: some upstream OAuth relays or cloud failover providers keep `/healthz` returning HTTP 200 even after refresh tokens expire. Parse structured error lines in Alloy (`stage.metrics`) into Prometheus counters and alert on sustained upstream auth failures.
- **Observability storage hygiene**: store Prometheus TSDB, Grafana SQLite, Loki, and Tempo on local block PVCs or replicated block storage (such as Longhorn with `reclaimPolicy: Retain` for Grafana). Avoid running Prometheus WAL/mmap or SQLite over NFS, and set explicit Loki compactor retention periods (for example 14-30 days) so log volumes never grow unbounded.

## Honest benchmarking methodology

Five complementary measurements answer distinct questions. Never compare numbers across different test classes or across modalities (keep LLM decode `tok/s`, embedding `embed tok/s`, TTS `audio-s/s` / `RTF`, and ASR real-time multipliers strictly separate). Local scripts and usage instructions live in [`bench/README.md`](../bench/README.md).

### 1. Synthetic capacity matrix with GuideLLM

Use [`bench/matrix.sh`](../bench/matrix.sh), [`bench/agg.py`](../bench/agg.py), and [`bench/cmp.py`](../bench/cmp.py) to map throughput and queueing curves under concurrent load:

- OpenAI streaming chat API with random English words (`synthetic_text`), fixed input lengths (`1k`, `8k`, `32k`, `128k`), and forced 512 output tokens (`ignore_eos`).
- Fixed concurrency profile (`C1`, `C2`, `C4`, `C8`) with one discarded warm-up run per context length.
- **Use a unique seed per cell.** Reusing the default seed lets the serving engine's prefix cache (Tessera `--reuse-prefix` or vLLM automatic prefix caching) serve later cells warm; on a discarded baseline run, 128k TTFT dropped to 2.4 s when true cold prefill took 87 s.
- Random words represent the worst case for speculative decoding. Treat matrix decode rates as a lower bound.

### 2. Matched real-prompt decode

Use [`bench/matched.py`](../bench/matched.py) for single-stream comparisons across quantizations, engines, and published recipes:

- Fixed real prompts covering prose, code, and structured output.
- Chat template enabled, thinking disabled (unless explicitly testing reasoning), temperature `0`, natural stop token, median of at least 3 runs.
- `bench/matched.py` reads Tessera's `tessera:spec_*` Prometheus counters first and falls back to `vllm:spec_decode_*` automatically.

### 3. Agentic turnaround benchmarking with RealMark

Use Kindling AI [`realmark`](https://github.com/kindlingai/realmark) to measure interactive multi-turn agent performance across concurrency lanes (`C=1`, `C=2`, `C=4`). RealMark computes a RIPAL (Reasoning Independent Pseudo Agentic Load) score calibrated around `1,000` for responsive interactive agent workflows using word-level transformations (transposition, word reversal, vowel removal, case inversion) across long-context prompts. That tests both quantization fidelity and end-to-end prefill, prefix-cache, and decode turnaround on realistic multi-turn sessions.

### 4. Long-context needle recall

Use [`bench/needle.py`](../bench/needle.py) across 8k, 32k, and 128k prompt lengths at three insertion depths. Fast decode means nothing if KV quantization, RoPE scaling, or attention configuration corrupts long-context retrieval.

### 5. Production replay evaluations

Before promoting a new quantization or model to default status, replay representative real traffic against it:

- **Text and agent tasks**: replay real summarization, memory extraction, and tool-calling traces with automated grading (LLM-as-a-judge or deterministic JSON schema checks).
- **Audio models**: gate promotions on word/character error rate (WER/CER), time to first audio (TTFA), real-time factor (RTF), audio throughput (`audio-s/s` or `x real-time`), and automated detection of runaway repetition loops.

### Core metrics

- **TTFT**: time to first token, including scheduler queue time.
- **Session tok/s**: `1000 / inter_token_latency_ms` for a single request.
- **Aggregate output tok/s**: total generated output tokens divided by wall time across concurrent streams.
- **Tokens per step**: output tokens emitted per engine iteration; values above `1.0` quantify speculative-decoding acceptance.

### 1 Hz host and GPU telemetry during runs

Capture `nvidia-smi` (clocks, power, temperature, SM utilization) and `/proc/meminfo` (`MemAvailable`, `Cached`, `SwapFree`) at 1 Hz in a sidecar or background loop throughout every benchmark. On unified-memory nodes, apparent decode regressions frequently trace back to low `MemAvailable`, kernel memory compaction, or thermal throttling.

### Noise floors and change-one-variable discipline

- **Isolate the node.** Scale competing GPU services to zero before measuring, and target the in-cluster Service directly unless explicitly measuring ingress overhead.
- **Measure your noise floor.** Repeat matched-decode runs typically vary by ~1%; concurrent synthetic matrix aggregate throughput can swing 15-20% across identical runs. Reject any claimed speedup smaller than your measured spread.
- **Change one variable per test.** Make one Git commit, sync one config change, restart the serving pod or LWS group cleanly, and re-run the exact same protocol. Bundling two edits together hides memory regressions behind speed gains.

For worked measurements across NVIDIA DGX Spark (GB10), AMD APU ROCm, and discrete NVIDIA GPU hardware, see [case-study-dgx-spark.md](case-study-dgx-spark.md) and [`results/README.md`](../results/README.md).
