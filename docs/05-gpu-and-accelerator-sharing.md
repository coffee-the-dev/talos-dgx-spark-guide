# 5. GPU and accelerator sharing

## Bottom line

Let Talos supply host drivers and container runtimes through immutable extensions, use Kubernetes device plugins for scheduling admission, and pair time-slicing with PriorityClasses, admission policies, and clock caps so co-located AI services run reliably.

## NVIDIA GPU Operator on Talos

Because the NVIDIA kernel module and container toolkit live inside the Talos Image Factory image, disable driver and toolkit management in the GPU Operator Helm values. The full values file is in [`manifests/k8s/gpu-operator/values.yaml`](../manifests/k8s/gpu-operator/values.yaml):

```yaml
nfd:
  enabled: true
psa:
  enabled: true
hostPaths:
  driverInstallDir: /usr/local
driver:
  enabled: false
toolkit:
  enabled: false
mig:
  strategy: none
migManager:
  enabled: false
```

- **`driver.enabled: false` and `toolkit.enabled: false`:** Talos provides both via system extensions. (Upstream Talos integration tests show an alternate path where the Operator installs its own toolkit under `/var/lib/nvidia` with CDI; use one method exclusively.)
- **`hostPaths.driverInstallDir: /usr/local`:** Points Operator validation and device plugin containers at the Talos extension library location.
- **`psa.enabled: true`:** Configures Pod Security Admission compatibility for the `gpu-operator` namespace.
- **`driver.rdma.enabled`:** Leave disabled on platforms without GPUDirect RDMA (such as GB10), because that toggle targets `nvidia-peermem`.

Install the chart into a privileged namespace:

```bash
kubectl create namespace gpu-operator
kubectl label namespace gpu-operator pod-security.kubernetes.io/enforce=privileged

helm upgrade --install gpu-operator nvidia/gpu-operator \
  -n gpu-operator \
  --version v26.7.3 \
  -f manifests/k8s/gpu-operator/values.yaml \
  --wait
```

### Node Feature Discovery PCI and USB classes

Enable Node Feature Discovery (`nfd.enabled: true`) with explicit PCI class whitelists (`02`, `0200`, `0207`, `0300`, `0302`) and USB class whitelists in the NFD worker configuration. Those class codes advertise NVIDIA GPUs, AMD GPUs, InfiniBand and Ethernet RDMA NICs, and attached USB accelerators automatically as Kubernetes node labels.

## CUDA smoke test

Run a one-shot vector-addition Job before deploying any serving stack:

```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: cuda-smoke-test
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      tolerations:
        - key: nvidia.com/gpu
          operator: Exists
          effect: NoSchedule
      containers:
        - name: cuda-test
          image: nvcr.io/nvidia/k8s/cuda-sample:vectoradd-cuda12.5.0
          resources:
            limits:
              nvidia.com/gpu: 1
```

Confirm `kubectl logs job/cuda-smoke-test` prints `Test PASSED` and that the GPU Operator validator pods complete without errors.

## MIG versus time-slicing

Datacenter GPUs (A100, H100, H200, B200) support Multi-Instance GPU (MIG), which partitions compute units and VRAM in hardware with strict memory and fault isolation. Consumer RTX cards and NVIDIA GB10 lack MIG, so time-slicing is the sharing mechanism in the device plugin.

### Configuring 4-way default and 8-way opt-in profiles

Define two time-slicing profiles inside [`manifests/k8s/gpu-operator/values.yaml`](../manifests/k8s/gpu-operator/values.yaml):

- **`time-slicing-4` (default, `replicas: 4`):** Suitable for primary LLM serving nodes where one large engine shares a node with occasional diagnostics or lightweight auxiliary services.
- **`time-slicing-8` (opt-in, `replicas: 8`):** Suitable for interactive multimodal or ancillary nodes hosting TTS, document OCR, classifiers, image generation, and scale-to-zero APIs. Opt a node into 8-way slicing by labeling it:
  ```bash
  kubectl label node <gpu-node> nvidia.com/device-plugin.config=time-slicing-8
  ```

Keep two flags set on every profile:

- **`renameByDefault: false`** keeps the standard `nvidia.com/gpu` resource name so upstream Helm charts and manifests work unchanged.
- **`failRequestsGreaterThanOne: true`** rejects pods asking for `nvidia.com/gpu: 2` or higher on a single physical GPU. Two time-slicing tickets on one card grant zero extra compute and starve sibling pods.

### Admission tickets and memory boundaries

A time-slicing replica is strictly a scheduling admission ticket. It enforces zero compute quota, zero VRAM or unified-RAM quota, and zero fault isolation between processes sharing the GPU.

- On unified-memory nodes (128 GB GB10), subtract every co-located pod's memory footprint from the primary model's KV cache budget before setting serving flags.
- On smaller discrete cards (such as an 8 GB GPU sharing streaming ASR and YOLO object detection), pass explicit per-process PyTorch VRAM fraction caps so one model cannot OOM its neighbor.
- Scale competing GPU pods to zero before running latency or throughput benchmarks.

## AMD APU and ROCm device plumbing

Upstream `rocm/k8s-device-plugin` advertises whole GPUs as `amd.com/gpu`. Consumer RDNA 3.5 APUs (such as Ryzen AI Max+ 395 / Strix Halo) lack hardware compute partitions, and the upstream ROCm plugin provides zero built-in time-slicing. One always-on embedding pod would lock out ROCm CI runners or secondary inference jobs.

### Sharing a unified-memory iGPU with generic-device-plugin

Deploy `squat/generic-device-plugin` to expose multiple shared slices (`squat.ai/amdgpu`, for example `count: 4`) that pass `/dev/kfd` and `/dev/dri/renderD128` into pods. See the pinned DaemonSet manifest in [`manifests/k8s/amd-gpu/generic-device-plugin.yaml`](../manifests/k8s/amd-gpu/generic-device-plugin.yaml).

Pods claiming `squat.ai/amdgpu: 1` add `supplementalGroups: [44]` in `securityContext` to match the `video` group permissions applied by the Talos udev rules in [Talos images and drivers](03-talos-images-and-drivers.md):

```yaml
securityContext:
  supplementalGroups: [44]
resources:
  limits:
    squat.ai/amdgpu: 1
```

### Avoiding uncoordinated plugin overlap

Running `rocm/k8s-device-plugin` (`amd.com/gpu`) and `squat/generic-device-plugin` (`squat.ai/amdgpu`) simultaneously on the same node exposes two independent schedulable pools for the same physical GPU with zero mutual exclusion. Pods from both pools can land together and oversubscribe unified RAM. Run one plugin per node, or isolate exclusive-access workloads strictly through node selectors and admission rules.

## PriorityClasses for AI workloads

Define explicit scheduling priority tiers in [`manifests/k8s/gpu-operator/priority-classes.yaml`](../manifests/k8s/gpu-operator/priority-classes.yaml):

| PriorityClass | Value | Target workloads |
|---|---|---|
| `ai-serving-critical` | `100000` | Multi-node tensor-parallel LLM ranks, primary inference routers, foundational GPU daemons |
| `ai-serving-interactive` | `50000` | Single-node vision, speech (ASR/TTS), embeddings, interactive image generation |
| `ai-batch-background` | `1000` | Benchmark Jobs, quantization runs, offline evaluation, ephemeral GPU CI runners |

Assigning `ai-serving-critical` to multi-node serving ranks prevents a transient Job from evicting one rank and forcing an entire tensor-parallel group to restart. Remember that `PriorityClass` controls scheduling order and eviction precedence. It does not reserve GPU compute cycles once two pods are running.

## Guardrails for shared and agent namespaces

Any namespace that runs ad-hoc experiments, autonomous agent Jobs, or CI workloads carries the shared `nvidia.com/gpu` toleration. Without admission guardrails, a misconfigured Job can schedule onto a multi-node distributed-inference node and OOM an active tensor-parallel engine.

Enforce two Kubernetes-native guardrails on shared GPU namespaces:

1. **`ValidatingAdmissionPolicy` (CEL):** Require every Pod in the namespace to declare a `nodeSelector` matching an approved interactive GPU label (or approved node list), and reject any `DaemonSet` creation inside the tenant namespace.
2. **`ResourceQuota`:** Cap `requests.nvidia.com/gpu`, total pod count, and total PVC count so a stuck retry loop cannot exhaust all GPU time-slices or local disk space.

```yaml
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata:
  name: pin-shared-gpu-jobs
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - apiGroups: [""]
        apiVersions: ["v1"]
        operations: ["CREATE", "UPDATE"]
        resources: ["pods"]
  validations:
    - expression: "has(object.spec.nodeSelector) && object.spec.nodeSelector['gpu.role'] in ['interactive', 'ancillary']"
      message: "Pods in this namespace must set nodeSelector gpu.role to interactive or ancillary."
```

### Ephemeral GPU CI runners

When running self-hosted GitHub Actions runners via Actions Runner Controller (ARC) on GPU hardware, keep `minRunners: 0` and separate runner scale sets by backend and architecture (for example CUDA arm64, CUDA x86_64, ROCm x86_64). Enforce a default-deny ingress NetworkPolicy and an egress NetworkPolicy that permits only `kube-dns` plus public HTTP/HTTPS while explicitly blocking RFC 1918, CGNAT (`100.64.0.0/10`), link-local (`169.254.0.0/16`), cluster pod/service CIDRs, and your home WAN IP. If you have not applied the `/var/run/nri` mount patch from [Cluster architecture](02-cluster-architecture.md), add a brief `wait-for-netpol` init container before runner startup.

## Cooperative GPU backfilling

Batch encoders, quantization workers, or offline embedding jobs can utilize spare capacity on interactive or serving GPU nodes without degrading user latency when they pause cooperatively:

- Poll the co-located serving engine's Prometheus `/metrics` endpoint (checking active or waiting request gauges) or ComfyUI's `/queue` API before each batch step.
- Yield GPU execution immediately when interactive traffic appears and resume after an idle cooldown.
- Watch out for idle slot hoarding: if a backfill DaemonSet treats an unreachable `/metrics` endpoint as busy and pauses indefinitely while primary inference is scaled to zero, scale the backfill workload down too or handle `scaled-to-zero` explicitly so it releases its GPU slice and host RAM.

## Thermal and clock capping DaemonSet

Compact desktop and mini-chassis AI systems can throttle erratically or run noisy fan curves during multi-hour quantization or serving runs. A small privileged DaemonSet can cap GPU SM clocks without consuming a schedulable `nvidia.com/gpu` slice:

- Set `runtimeClassName: nvidia`, `NVIDIA_VISIBLE_DEVICES: all`, and `NVIDIA_DRIVER_CAPABILITIES: utility` so the container invokes `nvidia-smi` directly without requesting a device-plugin ticket.
- Apply the lock inside a periodic verification loop (for example every 60 seconds) paired with a `livenessProbe`, because a GPU driver recovery or reset silently clears a one-shot `nvidia-smi -lgc` setting.

```sh
#!/bin/sh
set -eu
MAX_MHZ="${GPU_MAX_CLOCK_MHZ:-2200}"
while true; do
  nvidia-smi -lgc "0,${MAX_MHZ}" >/dev/null
  touch /tmp/healthy
  sleep 60
done
```

For long-running calibration or quantization Jobs, add a software thermal pause loop in the job runner itself (pause GPU work at `>= 78 C`, resume at `<= 68 C`) to protect compact chassis cooling.

Next: [Model storage and caching](06-model-storage-and-caching.md) covers local NVMe versus NAS model staging, single-node and two-tier multi-node distribution, offline serving, and persistent compiler and bytecode caches.
