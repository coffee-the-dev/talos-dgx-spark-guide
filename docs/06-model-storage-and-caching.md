# 6. Model storage and caching

## Bottom line

Keep model downloads out of serving pods, pin every checkpoint to an immutable Hugging Face commit SHA, serve active models from local XFS NVMe with offline environment flags, and persist `TESSERA_KERNEL_CACHE` (plus Python JIT and bytecode caches for vLLM or SGLang) on disposable local PVCs.

## Local NVMe versus shared NAS

Choosing where weights live directly controls model startup time, network load, and disk cost.

| Factor | Local NVMe (`/var/mnt/models`, XFS) | Shared NAS (NFS over 1-10 GbE) |
|---|---|---|
| Sequential read speed | 3-7 GB/s per node | 110 MB/s (1 GbE) or ~1.1 GB/s (10 GbE) shared across nodes |
| 60 GB model cold load time | ~10-20 seconds | 1-9 minutes (worse when multiple ranks load together) |
| Lazy `mmap` + page cache | Fast local kernel page cache, predictable unified-memory reclamation | Network stalls under memory pressure and page-cache eviction |
| Multi-node disk usage | One copy per node that serves the model | Single master copy for the whole cluster |
| Best role | Active serving weights on every GPU worker | Central archive and root source for multi-node sync |

Mount local XFS NVMe into every inference pod. Use shared NAS NFS as the upstream master cache once your cluster grows past one or two GPU nodes.

## Single-node and small-cluster model sync

For a single GPU worker or a minimal 2-node cluster, run the zero-dependency `model-sync` DaemonSet in [`manifests/k8s/model-sync/`](../manifests/k8s/model-sync/):

- `catalog.yaml` lists every `{repo, revision, notes}` entry pinned to a full 40-character Hugging Face commit SHA. Pinning SHAs guarantees every node loads identical weights and lets serving manifests reference deterministic directory paths.
- `daemonset.yaml` schedules one sync pod per worker labeled `ai.homelab/models-volume=true` and mounts `/var/mnt/models` read-write. The sync loop never deletes weights underneath running inference pods.
- `sync.py` is a stdlib-only supervisor that spawns a fresh short-lived downloader child process per sync cycle and writes an atomic `catalog-status.json` (`ready` or `error`).
- `test_sync.py` provides offline unit tests for catalog parsing, status updates, and signal handling.

### Bounded memory and files above 50 GB

Unified-memory nodes cannot spare gigabytes of idle downloader RSS between sync cycles. Three design choices in [`manifests/k8s/model-sync/sync.py`](../manifests/k8s/model-sync/sync.py) keep memory flat:

1. **Short-lived child process per cycle.** The parent supervisor imports only Python standard-library modules. Importing `huggingface_hub` and performing downloads inside a child process returns all Python heap and native allocator pages to the OS as soon as a cycle finishes.
2. **Single-stream plain HTTP.** Setting `HF_HUB_DISABLE_XET=1`, `HF_HUB_ENABLE_HF_TRANSFER=0`, and `MODEL_DOWNLOAD_WORKERS=1` trades peak download parallelism for tight, predictable RSS.
3. **Lifting the 50 GB per-file cap.** `huggingface_hub` enforces a client-side 50 GB limit on plain HTTP downloads when Xet and `hf_transfer` are disabled, even though Hugging Face serves larger files cleanly over standard GET (verified on a 53.7 GB single-file checkpoint). `sync.py` overrides this client limit directly:
   ```python
   constants.MAX_HTTP_DOWNLOAD_SIZE = 1 << 42
   ```

### Directory layout and readiness gating

Keep synced weights in a plain directory tree (for example `/var/mnt/models/<org>--<repo>/<revision>/` or `/var/mnt/models/<org>/<repo>/`) when running `model-loader`, or use the deterministic snapshot path produced by `model-sync` (`/var/mnt/models/hub/models--<org>--<name>/snapshots/<revision>/`). Plain directory trees avoid fragile nested Hugging Face cache symlinks and simplify checksums and XFS deduplication.

Gate every serving pod with a `wait-model` init container so half-downloaded checkpoints never crash-loop inference engines or desynchronize multi-node ranks:

```sh
until grep -A3 "\"repo\": \"$CATALOG_REPO\"" /models/catalog-status.json 2>/dev/null \
  | grep -q "\"state\": \"ready\""; do
  sleep 60
done
```

## Multi-node two-tier root and peer distribution

Once a home lab runs three or more GPU nodes (for example multi-node tensor-parallel nodes alongside an interactive vision node and an AMD APU), per-node Hugging Face downloads waste WAN bandwidth and fill local NVMe drives with unused files from 100+ GB multi-quantization repositories.

Kindling AI [`model-loader`](https://github.com/kindlingai/model-loader) (`ghcr.io/kindlingai/model-loader:v0.1.12`) implements two-tier root and peer distribution with a single Go binary (`-mode=root`, `-mode=peer`, or `-mode=both` on a single machine). Files transfer across the LAN in 64 MiB segments verified against manifest SHA-256 digests before a node marks a segment complete or serves it to sibling peers.

```text
  Hugging Face Hub (WAN)
          |  pull once per commit SHA
          v
  model-loader root Deployment (1 replica on fast-NIC node, port 7762)
    writes to NAS inline NFS volume (-dedup=copy, optional HF_TOKEN)
          |  LAN / 10-200 GbE 64 MiB SHA-256 peer segments (allowlisted repos + globs)
          v
  model-loader peer DaemonSet (every GPU worker, port 7762)
    writes to local XFS /var/mnt/models (-dedup=copy reflink dedup, plain dirs)
    exposes local HTTP /status via Service (internalTrafficPolicy: Local)
```

### Root tier on shared NAS

A single `model-loader` root Deployment pulls commit-SHA-pinned repositories once from Hugging Face onto shared NAS storage:

- Mount the NAS export as an **inline NFS volume** (or a `Retain` PersistentVolume) so accidental PVC deletion or GitOps pruning cannot wipe terabytes of weights.
- Place the root pod on a node connected to the high-speed LAN or fabric (avoid routing multi-hundred-GB pulls through a 1 GbE VM NIC).
- Pass `-dedup=copy` to reuse identical blobs across revisions (cloning server-side on NFS 4.2 or via reflinks on XFS), optionally bound WAN and LAN bandwidth with `-origin-rate` and `-peer-rate`, and mount an optional `HF_TOKEN` Secret (delivered via External Secrets Operator) for gated repositories.

### Peer tier on local XFS

A `model-loader` peer DaemonSet runs on every GPU node and syncs only that node's allowlisted entries into local XFS `/var/mnt/models`:

- **Partial file and glob selections:** A node running one EXLR8 quantization width (such as `k4` or `bit300`) or specific ComfyUI checkpoints pulls only matching file globs out of a 100+ GB repository.
- **XFS reflink deduplication (`-dedup=copy`):** Unchanged shards across updated model revisions copy instantaneously via XFS reflinks without doubling disk consumption.
- **Plain directory trees:** Serving pods mount `/var/mnt/models` read-only with zero symlink resolution surprises inside containers.
- **Memory sizing and probes:** Both root and peer pods serve concurrent 64 MiB HTTP segments when peers copy from each other. Give both root and peer containers realistic memory limits (1-2 GiB) and configure a `livenessProbe` on `/status` so stalled transfers or OOM conditions recover automatically.

### Node-local status service and wait-model gate

Expose the `model-loader` peer DaemonSet (port `7762`) behind a Kubernetes `Service` with `internalTrafficPolicy: Local`. Traffic from any pod on a node routes strictly to the peer pod running on that exact node:

```yaml
apiVersion: v1
kind: Service
metadata:
  name: model-loader-local
  namespace: models
spec:
  internalTrafficPolicy: Local
  selector:
    app: model-loader-peer
  ports:
    - name: http
      port: 7762
      targetPort: 7762
```

Each serving pod runs a `wait-model` init container polling `http://model-loader-local.models.svc:7762/status` until its required `(model, revision)` reports `ready` (or `partial` for glob-filtered selections).

## Offline serving pods

Mount `/var/mnt/models` read-only into every inference container and force offline mode through environment variables:

```yaml
env:
  - name: HF_HUB_OFFLINE
    value: "1"
  - name: TRANSFORMERS_OFFLINE
    value: "1"
  - name: HF_DATASETS_OFFLINE
    value: "1"
volumeMounts:
  - name: models
    mountPath: /models
    readOnly: true
```

Offline serving eliminates startup calls to Hugging Face, prevents upstream Hub rate limits or outages from breaking pod restarts, guarantees weight reproducibility across ranks, and works cleanly behind egress-restricted NetworkPolicies.

## Persisting kernel and bytecode caches

Talos hosts start every container on a clean overlay filesystem. Mount a disposable node-local `local-path` PVC (4-16 GiB per serving workload) at `/cache` so compiled GPU kernels survive pod restarts and containers can run with `readOnlyRootFilesystem: true`.

### Tessera NVRTC and HIP kernel cache

Tessera (`tesserax`) is a native Rust binary with zero Python bytecode, Triton, or TorchInductor startup overhead. On first boot against a new GPU architecture or model shape, Tessera compiles its CUDA NVRTC or ROCm HIP kernels into `TESSERA_KERNEL_CACHE`. Persisting `/cache/kernels` keeps subsequent restarts fast:

```yaml
env:
  - name: HOME
    value: /cache
  - name: TESSERA_KERNEL_CACHE
    value: /cache/kernels
```

See the complete single-node Tessera Deployment using these mounts in [`manifests/k8s/serving-single-node/`](../manifests/k8s/serving-single-node/).

### Python engine caches for vLLM and SGLang

When running Python-based serving engines (upstream vLLM or SGLang), export all five compiler and bytecode cache variables into the same disposable `/cache` PVC:

```yaml
env:
  - name: TRITON_CACHE_DIR
    value: /cache/triton
  - name: TORCHINDUCTOR_CACHE_DIR
    value: /cache/torchinductor
  - name: FLASHINFER_WORKSPACE_BASE
    value: /cache/flashinfer
  - name: CUDA_CACHE_PATH
    value: /cache/nv-compute
  - name: PYTHONPYCACHEPREFIX
    value: /cache/pycache
```

Upstream vLLM and PyTorch containers frequently ship without precompiled `.pyc` files and install Python packages inside root-owned `dist-packages` directories. When a non-root container spawns multiple worker processes (such as API workers plus tensor-parallel GPU workers), every process parses and compiles `vllm`, `torch`, and `transformers` source files from scratch into memory on every restart. Pointing `PYTHONPYCACHEPREFIX` at a writable local NVMe PVC persists compiled `.pyc` bytecode across restarts and drops Python cold startup latency on arm64 and multi-worker deployments by roughly 80% (10 minutes down to 2 minutes).

If a vLLM or SGLang pod is killed mid-compilation, Triton or TorchInductor can leave a stale lock file behind that hangs the next boot. Wipe the specific lock file or clear the disposable cache PVC (see [Troubleshooting](11-troubleshooting.md)).

Next: [Serving AI workloads](07-serving-ai-workloads.md) covers Tessera single-node and multi-node serving, Kindling AI `gr8` and upstream vLLM/SGLang fallbacks, KEDA scale-to-zero, unified LiteLLM routing, and LeaderWorkerSet tensor parallelism.
