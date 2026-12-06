# 7. Serving AI workloads

## Bottom line

Use Kindling AI **Tessera** (`ghcr.io/kindlingai/tessera:v0.6.0`) as the default single-node and multi-node engine across NVIDIA CUDA and AMD ROCm workers, fall back to Kindling AI **`gr8`** or digest-pinned upstream **vLLM** / **SGLang** where Tessera recipes are still migrating, and place one OpenAI-compatible router in front of every serving Service. Set `Recreate` rollouts, disable response buffering on every proxy hop, and budget unified-memory hosts against `MemAvailable`.

## Primary engine with Tessera

[Kindling AI Tessera](https://github.com/kindlingai/tessera) ships as a single multi-arch container image (`ghcr.io/kindlingai/tessera:v0.6.0`) built around the native Rust binary `tesserax` with zero Python, PyTorch, or NCCL dependencies. The `linux/amd64` image includes CUDA 13.0 NVRTC, ROCm 7.2 HIP, and `libibverbs1`; the `linux/arm64` image includes CUDA 13.0 NVRTC and `libibverbs1`.

One binary and one container image cover five workload classes behind OpenAI and Anthropic compatible endpoints:

- **LLMs and VLMs** (`/v1/chat/completions`, `/v1/completions`, `/v1/responses`, `/v1/messages`): Qwen 2/3/3.5/4, Llama, Gemma 4, Hy4, Inkling 2, DeepSeek MLA, and vision-language models.
- **Multimodal and text embeddings** (`/v1/embeddings` with `--task embed`): `Qwen3-VL-Embedding-8B` and `embeddinggemma-2` on NVIDIA CUDA or AMD APU ROCm (`squat.ai/amdgpu: 1` with `supplementalGroups: [44]`).
- **Batch speech recognition** (`/v1/audio/transcriptions`): `Qwen3-ASR-1.7B` with `--kv-store off` (29.7x real-time and 3.65 GiB peak VRAM on an 8 GB Turing GPU).
- **Image generation** (`/v1/images/generations`): `FLUX.2-klein-4B` and `9B`.
- **Document parsing**: `nemotron_parse`.

Complete single-node reference manifests live in [`manifests/k8s/serving-single-node/`](../manifests/k8s/serving-single-node/) (`app: tessera`, Service `tessera` on port `8080`, serving `kindlingai/Qwen4-35B-A3B-exlr8-k2-k3-k4` with `--manifest k4` and `--served-model-name qwen4-35b-a3b`). Switching that Deployment to an AMD APU ROCm worker swaps only three fields: toleration key `amd.com/gpu`, resource limit `squat.ai/amdgpu: 1`, and `securityContext.supplementalGroups: [44]`.

### Operational defaults for single-node GPU Deployments

Apply five defaults to every GPU serving Deployment:

1. **Set `strategy: {type: Recreate}`.** Rolling updates try to start a second replica before terminating the old one, which fails with out-of-memory errors on a loaded GPU.
2. **Gate startup on local model readiness.** Use a `wait-model` init container that checks local model sync status before launching the inference process so half-downloaded weights never crash-loop the server.
3. **Persist `TESSERA_KERNEL_CACHE=/cache/kernels` on a disposable local PVC.** Mount a 4-16 GiB `local-path` PVC at `/cache` with `HOME=/cache` so compiled NVRTC/HIP kernels survive restarts and the serving container runs cleanly with `readOnlyRootFilesystem: true`. For Python engines (upstream vLLM or SGLang), mount the same `/cache` PVC for `TRITON_CACHE_DIR`, `TORCHINDUCTOR_CACHE_DIR`, `FLASHINFER_WORKSPACE_BASE`, `CUDA_CACHE_PATH`, and `PYTHONPYCACHEPREFIX` (see [model storage and caching](06-model-storage-and-caching.md)).
4. **Budget unified memory before deploying.** Run `tesserax size --model <path>` offline to calculate exact weight and KV footprints before applying a manifest. On DGX Spark (GB10) nodes where `vm.compaction_proactiveness=0` leaves host pages fragmented across model swaps, run `tesserax compact-memory` as a one-shot init container ahead of `tesserax serve`.
5. **Cap allocations explicitly on shared nodes.** When multiple services share a node via time-slicing or unified memory, set explicit KV caps (`--kv-cache-tokens`, `--slots`) or allocator limits (PyTorch memory fractions or `--gpu-memory-utilization`) so one bursty workload cannot evict co-located speech or embedding servers.

### When to use Kindling AI `gr8`, upstream vLLM, or SGLang

Tessera covers the core single-node and TP=2 workloads in this guide. Three clean alternatives cover models or modalities that remain outside Tessera today:

- **Kindling AI [`gr8`](https://github.com/kindlingai/gr8) (`ghcr.io/kindlingai/gr8:v1.8.0`):** GB10 and CUDA specialist engine used while remaining recipes migrate to Tessera. Use `gr8` for multi-node GB10 flagships (`GLM-5.3` 743B across 2x-6x Sparks, `GLM-5.3-Flash` across 1x-4x Sparks, `DeepSeek-V4.1-Flash` on 4x Sparks) and native CUDA text-to-speech (`Drama 3` exposing `/v1/audio/speech` and `/v1/audio/voices`). `gr8` ships an official LeaderWorkerSet Helm chart (`gr8/deploy/k8s/`) that integrates `kindlingai/model-loader` and [`kindlingai/mentat`](https://github.com/kindlingai/mentat) (`ghcr.io/kindlingai/mentatd:0.28.0`, a ~2.5 MiB RSS `hostNetwork` cluster-state DaemonSet run with `updateStrategy: OnDelete` so upgrades never disrupt active TP groups).
- **Stock upstream vLLM (`vllm/vllm-openai:v0.34.0`, `vllm/vllm-omni`) or SGLang:** Use clean, digest-pinned upstream images when a model lacks a Kindling AI recipe yet (for example `Nemotron 3.5 Super VL 120B-A12B NVFP4`, `Nemotron 3.5 Bolt`, `Step-5 Preview`, omni-modal voice-cloning `Qwen3-TTS`, or `Qwen-Image-2.1`). Multi-node upstream vLLM and SGLang deployments run over NCCL/RoCEv2 (see [`lws-vllm-nemotron-vl.yaml`](../manifests/examples/dgx-spark-tp2/lws-vllm-nemotron-vl.yaml)).
- **Specialized non-LLM runtimes:** Run `docling-serve` for PDF layout OCR, ComfyUI for node-graph diffusion workflows, and native streaming WebSocket ASR or YOLO object-detection containers for real-time media pipelines. Keep stateful orchestrators (voice pipelines, chat bridges, agent gateways) as lightweight CPU Deployments that call cluster-local GPU Services over HTTP or WebSockets.

### Unified-memory headroom and multi-stage tuning

On unified-memory hosts such as NVIDIA GB10 or AMD APUs, GPU allocations come directly out of host RAM without pod cgroup accounting. Plan around host `MemAvailable` and apply three runtime adjustments for Python and diffusion workloads:

- **Reserve headroom in image and video tools.** Pass `--reserve-vram` (for example `48` GiB on a 128 GiB node) to ComfyUI so PyTorch leaves room for co-located workloads and page cache. Keep SQLite asset databases on local `/tmp` (SQLite WAL locking fails or stalls over NFS) and store rendered outputs on shared NFS.
- **Override per-stage memory fractions on multi-stage pipelines.** Omni-modal servers (such as a talker plus codec decoder on `vllm/vllm-omni` or SGLang-Omni) often default to `gpu_memory_utilization=0.3` per stage, which reserves ~74 GiB across stages on a 128 GiB unified-memory node. Lower per-stage fractions to measured footprints (for example `0.08` and `0.05`).
- **Trim CUDA-graph capture buckets on Python engines.** Large default batch and sequence capture grids bloat unified-memory graph pools and stall startup. Restrict captured shapes to observed traffic sizes; trimming unused buckets cut startup time (>11 min down to <2 min) and reclaimed multiple gigabytes of host RAM on production multimodal servers.

### Custom ARM64 and CUDA image builds for non-LLM overlays

Many specialized audio, speech, and multimodal projects lack prebuilt `linux/arm64` wheels or builds targeting newer CUDA toolkits and compute capabilities (`sm_121`). Follow a strict image-hygiene pattern when building overlay images:

```dockerfile
# Freeze vendor CUDA packages before adding overlay wheels
RUN python3 -m pip freeze \
      | grep -Ei '^(torch|torchvision|torchaudio|transformers|triton|numpy)==' \
      > /tmp/constraints.txt \
 && python3 -m pip install --no-cache-dir -c /tmp/constraints.txt <overlay-packages>
```

Pin target SASS architectures explicitly during compilation (for example `CUDA_ARCH=121` for GB10 or `75` for Turing) to shorten builds and cut image size. When baking small auxiliary ONNX models (such as Silero VAD or speaker-ID encoders) into images, verify each download with `sha256sum` during the build.

## Scale-to-zero GPU APIs with KEDA

Sporadic GPU workloads (document OCR, batch captioning, low-traffic VLMs) waste unified memory when left resident 24/7. Front them with the KEDA HTTP Add-on (`InterceptorRoute` plus a `ScaledObject` with `minReplicaCount: 0`, `maxReplicaCount: 1`, and a 120 s cooldown).

Three settings keep scale-to-zero predictable in practice:

1. **Scope `InterceptorRoute` strictly to inference paths.** Match only `/v1/chat/completions` (or `/v1/embeddings`). When an upstream router polls `GET /v1/models` every 5 minutes, the interceptor returns HTTP 404 and leaves the GPU asleep.
2. **Raise queue and cold-start budgets.** Set `coldStart.maxPendingRequests` high enough for burst fan-out (for example `48` for parallel multi-page document parsing) and raise cold-start timeouts (`readiness: 600s`, `request: 1200s`) so queued requests wait through model load and avoid HTTP 503 failures.
3. **Ignore replicas in ArgoCD.** Add `/spec/replicas` under `ignoreDifferences` for every KEDA-managed Deployment so GitOps reconciliation never fights KEDA scaling.

## Unified OpenAI-compatible inference gateway

Running every client directly against individual model Services creates sprawl when models move or scale to zero. Put a single OpenAI-compatible router in front of all local LLMs, VLMs, embeddings, ASR, TTS, and document parsers. Reference manifests live in [`manifests/k8s/llm-router/`](../manifests/k8s/llm-router/).

### Keyless LAN pattern with LiteLLM and nginx

This pod layout gives trusted LAN clients keyless access while keeping admin endpoints unreachable and provider secrets inside the pod:

1. An init container writes a random per-pod `LITELLM_MASTER_KEY` into a memory-backed `emptyDir`.
2. LiteLLM binds `127.0.0.1:4000` inside the pod loopback interface and loads backend keys from Secrets.
3. An unprivileged `nginx` sidecar listens on `:4001`, exposes `/livez` and `/healthz` (proxied to loopback `/health/readiness`), allowlists only inference routes (`/v1/chat/completions`, `/v1/completions`, `/v1/responses`, `/v1/embeddings`, `/v1/audio/...`, `/v1/images/...`, `/v1/models`), rejects LiteLLM admin and key-management paths with `403`, and injects `Authorization: Bearer $LITELLM_MASTER_KEY` toward `127.0.0.1:4000`.
4. The same `nginx` sidecar directly proxies protocols LiteLLM does not handle (streaming ASR WebSockets or MJPEG camera detection streams) to their internal cluster Services.

Run two replicas of the stateless router with pod anti-affinity and a `PodDisruptionBudget` so node drains never interrupt inference traffic.

### Logical model aliases and failover

Expose logical aliases (`llm-default`, `llm-large`, `embeddings-default`, `whisper-1`) in [`manifests/k8s/llm-router/configmap.yaml`](../manifests/k8s/llm-router/configmap.yaml). In the default layout, `llm-default` routes to `http://tessera.llm.svc.cluster.local:8080/v1` (`qwen4-35b-a3b`) and `llm-large` routes to `http://spark-llm.spark-llm.svc.cluster.local:8100/v1` (`hy4-flash`). Client applications need zero edits when you swap a local quantization or backend engine. Configure fallback targets to an external API provider on primary aliases so agent traffic continues when local multi-node models scale down for maintenance or batch jobs.

### Streaming, Gateway API timeouts, and LAN auth hygiene

Default nginx proxies buffer upstream responses and time out after 60 s. Through default buffering, first-token latency jumped to 4.1 s vs 0.25 s unbuffered because nginx waited for the full response body. Long 128k prefills also exceed 60 s before emitting the first SSE chunk.

Apply a Gateway API `SnippetsFilter` ([`manifests/k8s/serving-single-node/snippets-filter.yaml`](../manifests/k8s/serving-single-node/snippets-filter.yaml)) on every streaming `HTTPRoute`, and mirror the settings in the router `nginx` sidecar:

```nginx
proxy_buffering off;
proxy_cache off;
proxy_connect_timeout 10s;
proxy_read_timeout 1h;
proxy_send_timeout 1h;
```

Keep `proxy_connect_timeout` short (5-10 s) so unreachable pods fail quickly while `read` and `send` timeouts stay long enough for deep prefills and streaming tool sessions.

Protect unauthenticated LAN inference endpoints at the Gateway layer:

- Set `externalTrafficPolicy: Local` on the Gateway data-plane Service so client source IPs survive intact.
- Enforce narrow LAN CIDR allowlists via a Gateway `SnippetsPolicy` (avoid blanket `/16` rules that include IoT or guest subnets). When filtering paths in nginx snippets, match normalized `$uri` so path-traversal sequences cannot bypass allowlists.
- Enforce HTTPS redirects on every route carrying credentials or management controls.

## Multi-node tensor-parallel serving with LeaderWorkerSet

When a model exceeds one node's memory or bandwidth, span tensor-parallel (TP) ranks across multiple GPU workers with Kubernetes `LeaderWorkerSet` (LWS). Rank 0 runs on the leader pod and exposes the OpenAI API on port `8100`; worker ranks run headless and synchronize directly over RDMA (see [multi-node RDMA and NCCL](08-multi-node-rdma-and-nccl.md)).

### Install LWS

Deploy LWS from the official OCI chart (`v1.1.0`, digest-pinned in [`manifests/k8s/lws/`](../manifests/k8s/lws/)):

```bash
helm upgrade --install lws oci://registry.k8s.io/lws/charts/lws \
  --version v1.1.0 -n lws-system --create-namespace \
  -f manifests/k8s/lws/values.yaml --wait
```

The chart requests 1 CPU and 1 GiB of memory by default; lower those limits in `values.yaml` because the controller sits mostly idle. With ArgoCD, ignore runtime-generated webhook Secret data and webhook `caBundle` fields (see [`manifests/k8s/lws/argocd-app.yaml`](../manifests/k8s/lws/argocd-app.yaml)).

### Tessera TP=2 LeaderWorkerSet field by field

Full multi-node example manifests live in [`manifests/examples/dgx-spark-tp2/`](../manifests/examples/dgx-spark-tp2/) (`lws-tessera-hy4-flash.yaml` active by default, `lws-tessera-qwen38.yaml` standby, and `lws-vllm-nemotron-vl.yaml` for the stock upstream vLLM NCCL fallback). Tessera coordinates ranks directly over native `libibverbs` RoCEv2 (`--sums arx --verbs mlx5_0:3,mlx5_2:3`) with zero NCCL, Gloo, or Ray dependencies:

```yaml
apiVersion: leaderworkerset.x-k8s.io/v1
kind: LeaderWorkerSet
spec:
  replicas: 1
  startupPolicy: LeaderCreated
  leaderWorkerTemplate:
    size: 2
    restartPolicy: RecreateGroupOnPodRestart
    leaderTemplate:
      spec:
        nodeSelector: {kubernetes.io/hostname: spark-0}
        tolerations: [{key: nvidia.com/gpu, operator: Exists, effect: NoSchedule}]
        hostNetwork: true
        dnsPolicy: ClusterFirstWithHostNet
        initContainers:
          - name: wait-model
            # polls /models/catalog-status.json or model-loader :7762/status
          - name: compact-memory
            image: ghcr.io/kindlingai/tessera:v0.6.0
            args: [compact-memory]
            securityContext: {privileged: true}
        containers:
          - name: server
            image: ghcr.io/kindlingai/tessera:v0.6.0
            args:
              # Plain-directory model-loader path; lws-tessera-hy4-flash.yaml uses
              # the commit-pinned model-sync snapshot under /models/hub/...
              - --model=/models/kindlingai/Hy4-flash-exlr8-k2-k3-k4
              - serve
              - --host=0.0.0.0
              - --port=8100
              - --manifest=k4
              - --weight-dtype=mxfp8
              - --dtype=:operand=bf16
              - --kv-dtype=int4
              - --max-model-len=1048576
              - --kv-cache-tokens=11534336
              - --slots=11
              - --mtp=5
              - --spec-len=5
              - --moe=tp
              - --sums=arx
              - --rank=0
              - --peers=10.100.0.10:29500,10.100.0.11:29500
              - --verbs=mlx5_0:3,mlx5_2:3
              - --served-model-name=hy4-flash
            env:
              - {name: HOME, value: /cache}
              - {name: TESSERA_KERNEL_CACHE, value: /cache/kernels}
            securityContext:
              readOnlyRootFilesystem: true
              capabilities: {add: [IPC_LOCK]}
            resources:
              requests: {cpu: "4", memory: 16Gi, nvidia.com/gpu: 1, rdma/spark_roce: 1}
              limits: {nvidia.com/gpu: 1, rdma/spark_roce: 1}
            startupProbe:
              httpGet: {path: /health, port: 8100}
              periodSeconds: 10
              failureThreshold: 180
            volumeMounts:
              - {name: models, mountPath: /models, readOnly: true}
              - {name: cache, mountPath: /cache}
        volumes:
          - {name: models, hostPath: {path: /var/mnt/models, type: Directory}}
          - {name: cache, hostPath: {path: /var/lib/spark-llm-cache, type: DirectoryOrCreate}}
    workerTemplate: {} # rank 1 on spark-1 with --rank=1 (no --host/--port API listener)
```

Key field rationale:

- **`restartPolicy: RecreateGroupOnPodRestart`**: tensor-parallel ranks cannot rejoin an active RDMA or NCCL group mid-run. If one rank exits, recreate the entire group.
- **`startupPolicy: LeaderCreated`**: guarantees rank 0 starts and binds its rendezvous socket before worker ranks dial in.
- **`nodeSelector` or required hostname anti-affinity**: with GPU time-slicing active, Kubernetes otherwise fits both ranks onto one node. Explicit per-node selectors work cleanly for fixed pairs; larger pools should use `requiredDuringSchedulingIgnoredDuringExecution` anti-affinity on `kubernetes.io/hostname`.
- **`hostNetwork: true` and `dnsPolicy: ClusterFirstWithHostNet`**: exposes host ConnectX interfaces and RoCE GIDs directly to `libibverbs` (and NCCL on fallback engines) while preserving in-cluster DNS resolution.
- **`--verbs mlx5_0:3,mlx5_2:3` and `--sums arx`**: binds both active ConnectX-7 PCIe functions on RoCEv2 IPv4 GID index `3` for Tessera's direct verbs all-reduce (`arx`). Verify local GID indices with `show_gids` if your switch uses RoCEv2 on a different index.
- **`IPC_LOCK` plus `RLIMIT_MEMLOCK` unlimited**: required for RDMA memory registration on both Tessera and NCCL engines.
- **Explicit CPU and memory requests**: omitting requests places serving pods in BestEffort QoS, so kubelet evicts them first under node pressure.
- **Stock upstream vLLM fallback**: [`lws-vllm-nemotron-vl.yaml`](../manifests/examples/dgx-spark-tp2/lws-vllm-nemotron-vl.yaml) shows the NCCL equivalent (`vllm/vllm-openai:v0.34.0` digest-pinned, `VLLM_HOST_IP` on `10.100.0.10`/`10.100.0.11`, `hostIPC: true`, memory-backed `/dev/shm`, and explicit `NCCL_*` env vars). For multi-node `gr8` workloads (`GLM-5.3`, `GLM-5.3-Flash`, `DeepSeek-V4.1-Flash`), deploy `gr8`'s official Helm chart (`gr8/deploy/k8s/`) paired with `mentat`.

### Avoiding Talos port 50000 collisions

With `hostNetwork: true`, containers share the host's TCP and UDP port table. Talos reserves port `50000` for `apid` on every node (and `50001` for `trustd` on control planes). Tessera uses `--peers <ip>:29500` by default and stays clear of `50000`. Upstream PyTorch, Ray, or vLLM recipes that default to `MASTER_PORT=50000` fail immediately with `EADDRINUSE`; always assign free ports such as `29500`, `29521`, or `29531`.

### Long-context agent KV and scheduling tuning

Agent workloads send repeated 25k-128k prompts with tool definitions and parallel sub-agent calls. Four serving adjustments keep tail latency predictable under that traffic:

1. **Decouple total KV pool capacity from per-request `max_model_len`.** Size `--kv-cache-tokens` and `--slots` (or `CAP` vs `MAX_MODEL_LEN` in `gr8`) so one long prompt cannot monopolize the entire KV pool and push sibling clients into retry storms.
2. **Enable prefix reuse and NVMe KV offloading.** Pass `--reuse-prefix` in Tessera to retain warm prompt prefixes across multi-turn agent turns. For ultra-large models with tight RAM headroom (such as 743B `GLM-5.3` on 2x DGX Spark with `gr8`), back the KV cache with a dedicated local NVMe store matched to the PVC capacity.
3. **Interleave decode rounds during long prefills.** Continuous batching with chunked prefill prevents active streaming sessions from stalling near 1 tok/s while another request prefills a 64k+ prompt.
4. **Use speculative decoding and reasoning safeguards.** Tessera supports native MTP (`--mtp <k> --spec-len <k>`), bundled or external DFlash/DFlash2/DFly2 drafters (`--draft <path>`, `--spec-adaptive`), and continuous-batched `BatchDfly` / `BatchMtp`. These drafters raise single-stream code and structured decode speeds substantially (see measured results in [case-study-dgx-spark.md](case-study-dgx-spark.md)).

### GitOps-compatible model switching

When several large models share one multi-node pool, define one `LeaderWorkerSet` per model carrying shared selector labels (`app: spark-llm`, `role: leader`). Point a single `Service` (port `8100`) at those labels so the endpoint automatically follows whichever group runs at `replicas: 1`.

Switch models in two strict steps: scale active groups to `0`, wait until all old pods exit (releasing GPU memory and host ports), and only then scale the target group to `1`. A scripted example covering `hy4`, `qwen38`, and `nemotron` lives in [`manifests/examples/dgx-spark-tp2/switch-model.sh`](../manifests/examples/dgx-spark-tp2/switch-model.sh).

To keep GitOps aligned during live scaling or profile changes:

- Add `/spec/replicas` to ArgoCD `ignoreDifferences` (or list your scaling controller under `managedFieldsManagers`) so ArgoCD never reverts manual or UI-driven scale changes.
- Enable `ServerSideDiff=true` on LWS Applications because the LWS mutating webhook populates default fields.
- If a model ConfigMap uses `disableNameSuffixHash: true`, bump a pod-template annotation (such as `llm/config-rev`) on both `leaderTemplate` and `workerTemplate` to trigger a clean group restart.
- Use `syncWindows` on disruptive multi-node AI Applications so automated syncs land during scheduled maintenance windows while manual syncs remain available.

### Digest-pinned images and `kindlingai/recipes`

Skip fragile runtime patch scripts altogether. Both Kindling AI engines (`ghcr.io/kindlingai/tessera:v0.6.0`, `ghcr.io/kindlingai/gr8:v1.8.0`) and clean upstream fallback images (`vllm/vllm-openai:v0.34.0`) ship prebuilt with zero startup patching or `git clone` hooks.

Browse measured configurations and exact flags in [`kindlingai/recipes`](https://github.com/kindlingai/recipes) or inspect them from a terminal with `npx @kindlingai/recipe`. Pin every production manifest to an immutable `sha256` image digest and a 40-character Hugging Face weight commit SHA, and inspect container layers offline before adopting any new upstream image.

Next: [Multi-node RDMA and NCCL](08-multi-node-rdma-and-nccl.md) covers ConnectX-7 RoCEv2 setup, inbox `mlx5` modules, `pci=pcie_bus_safe`, native-verbs transport for Tessera, and 4-layer fabric validation.
