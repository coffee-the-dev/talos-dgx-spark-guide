# 11. Troubleshooting

Symptom, diagnostic command, and fix across Talos infrastructure, NVIDIA and AMD accelerators, model storage, gateways, multi-node serving, and RDMA fabrics.

## General Talos and cluster issues

### Worker pod stays Pending

```bash
kubectl describe pod <pod-name> -n <namespace>
kubectl get nodes -o wide
```

Check four common causes:

- An upgrade controller cordoned the node (`SchedulingDisabled`).
- The pod lacks the node's GPU taint toleration (`nvidia.com/gpu` or `amd.com/gpu`).
- All time-slicing slots (`4` or `8`) on the target node are occupied by other pods.
- A namespace `ValidatingAdmissionPolicy` rejected a missing `nodeSelector`, or a `ResourceQuota` hit its GPU or pod cap.

### New pods bypass NetworkPolicies for several seconds

```bash
kubectl -n kube-system get ds kube-network-policies -o yaml | grep -A4 nri
```

If `/var/run/nri` is absent from the `kube-network-policies` DaemonSet mounts, patch the DaemonSet with a Server-Side Apply partial patch mounting hostPath `/var/run/nri` (see [Talos gotchas](10-talos-gotchas.md#flannel-kube-network-policies-omits-the-varrunnri-mount)).

### Cloud VPS worker hangs during boot with apid unreachable

Check the node's Talos machine config for `net.ipv6.conf.all.disable_ipv6: "1"`. Remove IPv6-disable sysctls on cloud VPS providers whose metadata service configures an IPv6 address on `eth0`, because `AddressSpecController` fails with `EPERM` and stalls `apid`.

### Legacy GRUB node ignores schematic extraKernelArgs after upgrade

```bash
talosctl -n <NODE_IP> read /proc/cmdline
```

Set `machine.install.grubUseUKICmdline: true` in machine config for legacy GRUB-booted x86_64 nodes so schematic `extraKernelArgs` apply on upgrade.

### Prometheus floods with root filesystem alerts

Talos read-only squashfs roots (`fstype="rootfs"`) always report 97-99% full. Disable stock `NodeFilesystem*` alerts and replace them with rules filtering `fstype!="rootfs"` (see [observability and benchmarking](09-observability-and-benchmarking.md#fixing-talos-and-unified-memory-alert-noise)).

### node-exporter returns 503 on GB10 nodes

```bash
kubectl -n monitoring logs -l app.kubernetes.io/name=prometheus-node-exporter --tail=50
```

Add `--no-collector.cpufreq` to `prometheus-node-exporter` arguments so scrapes stop wedging on GB10 `cpufreq` sysfs reads.

## NVIDIA and AMD GPU issues

### Node hangs at boot after NVIDIA module load

On stock 4 KiB Talos arm64 images, `nvidia-open-gpu-kernel-modules-lts` hits an RCU stall on CPU 0 on GB10. Boot the nonfree ISO, point `.machine.install.image` at the nonfree schematic installer, and reinstall.

### No nvidia.com/gpu advertised on the node

```bash
talosctl -n <NODE_IP> get extensions
talosctl -n <NODE_IP> dmesg | grep -Ei 'nvidia|NVRM'
kubectl -n gpu-operator get pods -o wide
```

Confirm the NVIDIA kernel module and toolkit extensions appear in `get extensions` and initialize cleanly in `dmesg`. Then verify GPU Operator Helm values set `driver.enabled: false` and `toolkit.enabled: false` (when using the Talos toolkit extension).

### GPU missing after warm reboot

```bash
talosctl -n <NODE_IP> dmesg | grep -i RmInitAdapter
kubectl get node <node> -o jsonpath='{.status.allocatable.nvidia\.com/gpu}{"\n"}'
```

Repeated kexec warm reboots on GB10 trigger `NVRM: GPU 000f:01:00.0: RmInitAdapter failed! (0x62:0x1a:2631)` and leave `nvidia.com/gpu: 0`. Run a full power cycle:

```bash
talosctl -n <NODE_IP> reboot --mode powercycle
```

Pass `--reboot-mode powercycle` to `talosctl upgrade` or set sysctl `kernel.kexec_load_disabled: "1"` to avoid kexec reboots. If the error persists after two cold power cycles, confirm `iommu.passthrough=1` is absent from `/proc/cmdline`.

### AMD GPU or NPU device missing or permission denied

```bash
talosctl -n <NODE_IP> get extensions
talosctl -n <NODE_IP> read /proc/cmdline
talosctl -n <NODE_IP> dmesg | grep -Ei 'amdgpu|amdxdna|PSP_ERROR'
```

Verify four items:

1. Extensions include `amd-ucode`, `amdgpu`, and `amd-npu` (Talos v1.14.6+ for `amd-npu`).
2. Kernel arguments use `iommu=pt` and omit `amd_iommu=off`, which breaks `amdxdna` NPU probing.
3. If `dmesg` shows `PSP_ERROR_BAD_STATE` after a warm reboot, run `talosctl reboot --mode powercycle` and enable `kernel.kexec_load_disabled: "1"`.
4. Non-root pods need Talos `udev` rules setting `GROUP="44", MODE="0660"` on `/dev/kfd`, `/dev/dri/renderD*`, and `/dev/accel/accel*`, plus `supplementalGroups: [44]` in pod `securityContext`.

### AMD APU allocates less unified memory than expected

```bash
talosctl -n <NODE_IP> read /proc/cmdline | grep ttm
```

Set `ttm.pages_limit` and `ttm.page_pool_size` via kernel command line in your Talos schematic (for example ~112 GiB out of 128 GiB RAM, which reserves ~16 GiB for host and Kubernetes) so `ttm.ko` receives the pool size before `udev` probes `amdgpu`.

## Model storage and startup issues

### Model download fails on files larger than 50 GB

```bash
kubectl logs -n models ds/model-sync --tail=100
```

Stock `huggingface_hub` plain HTTP downloads enforce a 50 GB single-file limit. Ensure your sync script overrides `huggingface_hub.constants.MAX_HTTP_DOWNLOAD_SIZE` (see [`manifests/k8s/model-sync/sync.py`](../manifests/k8s/model-sync/sync.py)) and verify free disk space on `/var/mnt/models`.

### Pods see an empty /var/mnt/models directory

```bash
talosctl -n <NODE_IP> mounts | grep /var/mnt
talosctl -n <NODE_IP> get machineconfig -o yaml | grep -A8 extraMounts
```

Confirm the `UserVolumeConfig` mounted at `/var/mnt/models`, verify `machine.kubelet.extraMounts` binds `/var/mnt` with `rshared`, and check that the node runs the expected Talos version.

### Model load OOM-kills serving pods

```bash
talosctl -n <NODE_IP> dmesg | grep -i oom
kubectl debug node/<node> --profile=sysadmin -it --image=alpine -- grep -E 'MemTotal|MemAvailable|Cached' /proc/meminfo
```

Apply six checks:

- Run `tesserax size` offline to confirm weight and KV footprints fit inside available unified RAM or VRAM with safe OS headroom.
- On GB10 nodes with `vm.compaction_proactiveness=0`, add a `tesserax compact-memory` init container so fragmented host pages compact cleanly before model allocation.
- On Python engines (vLLM or SGLang), switch safetensors loading to lazy/mmap mode (eager loading stages shards in anonymous memory and OOM-kills ranks).
- Verify `strategy: {type: Recreate}` on single-node GPU Deployments.
- Trim CUDA-graph capture sizes and lower per-stage `gpu_memory_utilization` on multi-stage Python pipelines.
- Check co-located pods sharing unified memory on the same node.

### Debug exec crashes a running LLM server

Avoid starting `python3` or heavy tools inside a serving container when host `MemAvailable` is tight. Inspect memory safely with `grep -E 'MemAvailable|Cached' /proc/meminfo`.

### Boot hangs during Python engine kernel compilation

```bash
kubectl logs <pod-name> -c server --tail=50
```

A vLLM or SGLang pod killed mid-compile leaves stale `lock` files inside the persisted Triton or TorchInductor cache PVC or `hostPath`, and subsequent boots wait indefinitely. Delete stale `lock` files under the cache directory and restart the pod.

### Startup probe kills a slow first boot

Cold starts against a new GPU architecture or model shape compile NVRTC/HIP kernels (Tessera) or Triton and CUDA graphs (vLLM and SGLang). Set `startupProbe` timeouts generously for initial bring-up, persist `/cache` (`TESSERA_KERNEL_CACHE=/cache/kernels` or Python engine cache dirs) on a local PVC, and tighten the threshold once caches are warm.

### SQLite database locks or errors in image-generation tools

SQLite WAL mode fails or deadlocks over NFS. Point asset index SQLite files (such as ComfyUI database paths) at local `/tmp` or a `local-path` PVC while storing generated media outputs on NFS.

## Gateway, streaming, router, and KEDA issues

### TTFT degrades sharply through the ingress

```bash
curl -sS -N -w '\ntime_starttransfer=%{time_starttransfer}\n' https://llm.example.com/v1/chat/completions ...
```

Default nginx buffering holds streamed SSE chunks and applies a 60 s read timeout. Attach [`manifests/k8s/serving-single-node/snippets-filter.yaml`](../manifests/k8s/serving-single-node/snippets-filter.yaml) (`proxy_buffering off; proxy_cache off; proxy_read_timeout 1h; proxy_send_timeout 1h;`) to your `HTTPRoute` and verify the same settings in the router `nginx` sidecar.

### Scale-to-zero GPU wakes up every 5 minutes

Check your inference router's model discovery polls (`GET /v1/models`). Scope the KEDA HTTP `InterceptorRoute` strictly to inference paths (such as `/v1/chat/completions`) so `/v1/models` returns 404 without triggering scale-up.

### Parallel requests fail with 503 during KEDA cold start

Raise `coldStart.maxPendingRequests` (for example `48`) and increase cold-start `readiness` (600 s) and `request` (1200 s) timeouts on the `InterceptorRoute` so burst fan-out waits cleanly for model startup.

### Client silently switches to another model or cloud provider

Some clients and routers silently fail over to a fallback provider upon receiving HTTP 400 validation errors (for example sending `reasoning_effort: high` to a backend that rejects that field). Inspect both router and backend inference logs to confirm which server actually handled the request.

## Multi-node serving and RDMA issues

### No rdma/spark_roce advertised on the node

```bash
talosctl -n <NODE_IP> ls /dev/infiniband
kubectl -n kube-system logs ds/rdma-shared-device-plugin
```

Missing `/dev/infiniband/rdma_cm` indicates `rdma_ucm` is absent from `machine.kernel.modules`. Confirm `k8s-rdma-shared-dev-plugin` selects devices by vendor `15b3` and driver `mlx5_core` with `linkTypes: ["ether"]`.

### RoCE works on one subnet and fails on the second

`IBV_WC_RETRY_EXC_ERR` on the second ConnectX subnet with working TCP ping indicates ARP cross-answering across shared L2 interfaces. Set `net.ipv4.conf.all.arp_ignore: "1"` and `net.ipv4.conf.all.arp_announce: "2"` (see [Talos gotchas](10-talos-gotchas.md#two-nics-on-one-l2-link-break-roce-arp)).

### ib_write_bw succeeds while multi-node RDMA fails or runs slowly

```bash
# For Tessera native verbs, verify HCA names and RoCEv2 IPv4 GID indices
kubectl debug node/<node> --profile=sysadmin -it --image=mellanox/cuda-perftest -- show_gids

# For upstream vLLM/SGLang over NCCL, verify NET/IB transport
kubectl logs <leader-pod> | grep -E 'NCCL INFO.*(NET/|Using network)'
```

For Tessera, confirm every `--verbs <hca>:<gid>` entry matches an `ACTIVE` `mlx5_*` HCA and its RoCEv2 IPv4 GID index (commonly `3`), and that both ranks carry `rdma/spark_roce: 1`, `IPC_LOCK`, and `hostNetwork: true`. For NCCL engines, confirm `NCCL_DEBUG=INFO` prints `NET/IB` on the expected `mlx5_*` HCAs; if logs show `NET/Socket`, NCCL fell back to TCP, so re-check `NCCL_SOCKET_IFNAME` and `NCCL_IB_HCA`.

### NCCL all-reduce tops out below 180 Gb/s across two roots

```bash
kubectl debug node/<node> --profile=sysadmin -it --image=alpine -- \
  sh -c "apk add -q pciutils && lspci -vvv -s 0000:01:00.0 | grep -E 'MaxPayload [0-9]+ bytes, MaxReadReq'"
```

If `DevCtl` reports `MaxPayload 128 bytes`, add `pci=pcie_bus_safe` to the Image Factory schematic and upgrade with `--reboot-mode powercycle` (see [multi-node RDMA and NCCL](08-multi-node-rdma-and-nccl.md#pcie-maxpayload-tuning)). Also remove any leftover `NCCL_MAX_NCHANNELS=4` override so NCCL uses its default 8 channels.

### LeaderWorkerSet fails at startup with address in use on port 50000

Talos `apid` binds TCP port `50000` on every host and collides with `hostNetwork: true` pods that use `MASTER_PORT=50000`. Move PyTorch and rendezvous ports to free ports such as `29521` and `29531`.

### Benchmark numbers look unrealistically fast

Check whether prompts repeat across benchmark cells. Prefix caching serves repeated seeds warm (turning an 87 s cold 128k prefill into 2.4 s). Pass a unique seed per cell (see [observability and benchmarking](09-observability-and-benchmarking.md#1-synthetic-capacity-matrix-with-guidellm)).
