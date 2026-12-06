# 8. Multi-node RDMA and NCCL

## Bottom line

This chapter is optional and applies only to multi-node clusters running distributed inference over RoCEv2 or InfiniBand interconnects. Talos ships inbox `mlx5` drivers in the base kernel, so no external network operator is needed. Layers 1 through 3 (`mlx5` modules, `RLIMIT_MEMLOCK`, dual-NIC ARP, `pci=pcie_bus_safe`, `k8s-rdma-shared-dev-plugin`, and `ib_write_bw`) apply to both native-verbs engines (Tessera and `gr8`) and NCCL engines (upstream vLLM and SGLang). Layer 4 (`all_reduce_perf` and `NCCL_*` env vars) applies to NCCL engines and serves as a practical full-fabric benchmark before launching Tessera.

## Fabric topologies

Two fabric layouts work cleanly with Talos GPU workers:

- **Direct-cable link or small ring (2-4 nodes)**: connect QSFP DAC cables directly between ConnectX ports with static `/24` subnets per active link (for example `10.100.0.0/24` and `10.101.0.0/24`), MTU `9000`, and no default route. Management and Kubernetes pod traffic stay on the onboard LAN NIC.
- **200 GbE switched RDMA fabric (4+ nodes)**: attach each worker's dual ConnectX ports to a 200 GbE switch and split the network into two rails. Run Kubernetes management and pod CNI traffic on the primary rail at MTU `1500` (matching the LAN), and dedicate the second rail exclusively to GPU RDMA on a separate subnet at MTU `9000` jumbo frames. Disable DHCP on unused ports and slower copper NICs.

In both layouts, match fabric interfaces in Talos patches by `permanentAddr` so kernel interface renames never scramble subnet assignments. Complete 2-node fabric patches live in [`manifests/talos/examples/dgx-spark/`](../manifests/talos/examples/dgx-spark/).

## Kernel modules and memory locking

Talos includes the full Mellanox `mlx5` and RDMA stack in its base kernel, and loads only modules listed explicitly under `machine.kernel.modules`:

```yaml
machine:
  kernel:
    modules:
      - name: ib_core
      - name: ib_uverbs
      - name: rdma_cm
      - name: rdma_ucm
      - name: ib_umad
      - name: mlx5_core
      - name: mlx5_ib
```

Both `rdma_ucm` and `ib_umad` are mandatory:

- Without `rdma_ucm`, `/dev/infiniband/rdma_cm` never appears, which breaks `k8s-rdma-shared-dev-plugin`, native-verbs transports (Tessera and `gr8`), and NCCL RoCE.
- Without `ib_umad`, `ibstat` and RDMA diagnostic tools fail.

RDMA memory registration also requires pinned memory limits. Pair container `IPC_LOCK` capabilities with a Talos `CRIBaseRuntimeSpecConfig` setting `RLIMIT_MEMLOCK` to unlimited (`18446744073709551615`) across containers on RDMA workers (see [Talos images and drivers](03-talos-images-and-drivers.md)).

## Dual-NIC ARP configuration

When two ConnectX PCIe functions share one physical QSFP port (such as a dual-root ConnectX-7) or two NIC ports attach to the same L2 segment, default Linux ARP lets either interface reply for both local IP addresses. ICMP and TCP pings still pass, while RoCE traffic on the second subnet hits the wrong HCA GID and fails with `IBV_WC_RETRY_EXC_ERR`.

Lock ARP replies to the owning interface on every multi-port RDMA worker:

```yaml
machine:
  sysctls:
    net.ipv4.conf.all.arp_ignore: "1"
    net.ipv4.conf.all.arp_announce: "2"
```

## PCIe MaxPayload tuning

Talos boots without `pci=pcie_bus_safe`. On platforms with PCIe Gen5 x4 ConnectX-7 roots, omitting that kernel argument leaves every PCIe device at a 128-byte Max Payload Size even when the root ports, NIC, and GPU support 512 bytes. The smaller payload caps single-root bandwidth near 96 Gb/s and stalls dual-root all-reduce around 131-163 Gb/s.

Verify the active payload size from a privileged debug pod (`kubectl debug node/<node> --profile=sysadmin -it --image=alpine`):

```bash
lspci -vvv -s 0000:01:00.0 | grep -E 'MaxPayload [0-9]+ bytes, MaxReadReq'
# bad  -> MaxPayload 128 bytes, MaxReadReq 512 bytes
# good -> MaxPayload 512 bytes, MaxReadReq 512 bytes
```

Add `pci=pcie_bus_safe` to the node's Image Factory schematic (see [`manifests/talos/schematics/dgx-spark-nonfree.yaml`](../manifests/talos/schematics/dgx-spark-nonfree.yaml)) and upgrade with `--reboot-mode powercycle`.

Measured NCCL all-reduce bus bandwidth on two ConnectX-7 nodes (2 ranks, BF16, 32-512 MiB):

| Configuration | Without `pci=pcie_bus_safe` (128 B) | With `pci=pcie_bus_safe` (512 B) |
|---|---:|---:|
| Single ConnectX-7 root | 96 Gb/s | 111 Gb/s |
| Dual roots, default 8 channels | 131-163 Gb/s | 178-189 Gb/s |
| Dual roots, 4 channels | 162-164 Gb/s | 173-178 Gb/s |

When running NCCL engines (upstream vLLM or SGLang), leave `NCCL_MAX_NCHANNELS` unset (default 8 channels) once `pci=pcie_bus_safe` is active. Setting `NCCL_MAX_NCHANNELS=4` only masked the 128-byte payload bottleneck and drops fixed dual-root throughput to 173-178 Gb/s; raising channels to 16 drops throughput further to 126 Gb/s.

## RDMA shared device plugin

Deploy [`manifests/k8s/rdma-shared-device-plugin/`](../manifests/k8s/rdma-shared-device-plugin/) to advertise shared RDMA HCAs (`rdma/spark_roce`, 1000 shares per node) to Kubernetes pods without SR-IOV or Multus:

```json
{
  "resourceName": "spark_roce",
  "rdmaHcaMax": 1000,
  "selectors": {
    "vendors": ["15b3"],
    "drivers": ["mlx5_core"],
    "linkTypes": ["ether"]
  }
}
```

Select devices by PCI vendor (`15b3`), driver (`mlx5_core`), and link type (`ether`) so interface naming changes never break allocation. Run the DaemonSet with `hostNetwork: true`, GPU node tolerations, and a pinned multi-arch image digest.

Serving pods that use RDMA request `rdma/spark_roce: 1`, add `IPC_LOCK`, and enable `hostNetwork: true` for cross-node verbs or NCCL communication.

## Four-layer validation

Validate each layer independently before debugging an inference engine. Layers 1 through 3 apply to every RDMA engine (Tessera, `gr8`, vLLM, and SGLang). Layer 4 validates NCCL directly and benchmarks full dual-root all-reduce bandwidth.

### Layer 1 link and RDMA device mapping

Confirm operational state and jumbo MTU on each active fabric interface:

```bash
talosctl -n <NODE_IP> get links enp1s0f0np0 -o yaml
talosctl -n <NODE_IP> ls /dev/infiniband
```

Expect `operationalState: up`, `mtu: 9000`, and `/dev/infiniband/rdma_cm` alongside `uverbs*` and `umad*`. Map RDMA HCAs to Linux interfaces via `/sys/class/infiniband/`:

```text
mlx5_0  enp1s0f0np0    ACTIVE
mlx5_1  enp1s0f1np1    DOWN
mlx5_2  enP2p1s0f0np0  ACTIVE
mlx5_3  enP2p1s0f1np1  DOWN
```

### Layer 2 jumbo ping

From a `hostNetwork` debug pod on one node, verify unfragmented 9000-byte frames across every fabric subnet in both directions:

```bash
ping -M do -s 8972 10.100.0.11
ping -M do -s 8972 10.101.0.11
```

### Layer 3 host-memory RoCE bandwidth

Launch two `hostNetwork` pods using `mellanox/cuda-perftest` (one per node) requesting `rdma/spark_roce: 1` and `IPC_LOCK`:

```bash
# server on node 0
ib_write_bw -d mlx5_0 -a -F --report_gbits -q 1
# client on node 1
ib_write_bw -d mlx5_0 -a -F --report_gbits -q 1 10.100.0.10
```

Expected figures on dual-root ConnectX-7 links:

- ~97.5 Gb/s per ConnectX PCIe function
- ~182 Gb/s with both functions running in parallel
- ~1.5 us latency

Omit `--use_cuda --use_cuda_dmabuf` on unified-memory platforms such as GB10, where GPUDirect RDMA is unsupported.

### Layer 4 NCCL transport verification

Run `all_reduce_perf` (from `nccl-tests`) to confirm end-to-end all-reduce bandwidth on the fabric, or start an upstream vLLM/SGLang serving group with `NCCL_DEBUG=INFO`. Confirm three signals in the logs:

1. Transport reports `NET/IB` on the expected `mlx5_*` HCAs (never `NET/Socket`).
2. Hardware RDMA counters on `mlx5_0` advance during transfers.
3. All-reduce bus bandwidth reaches 178-189 Gb/s at 256 MiB across two ConnectX-7 roots with `pci=pcie_bus_safe`.

## Native verbs transport for Tessera and `gr8`

Tessera (`tesserax`) and `gr8` drive `libibverbs` directly over RoCEv2 without NCCL, Gloo, or Ray. Once Layers 1 through 3 pass, Tessera needs zero `NCCL_*` environment variables. Pass the rank topology, all-reduce algorithm, and active HCA/GID pairs directly on the CLI (see [`manifests/examples/dgx-spark-tp2/lws-tessera-hy4-flash.yaml`](../manifests/examples/dgx-spark-tp2/lws-tessera-hy4-flash.yaml)):

```bash
--moe tp --sums arx \
--rank 0 --peers 10.100.0.10:29500,10.100.0.11:29500 \
--verbs mlx5_0:3,mlx5_2:3
```

Each `<hca>:<gid>` entry pairs an active `mlx5_*` device with its RoCEv2 IPv4 GID index (commonly `3`; confirm with `show_gids` inside a debug pod if your network uses VLAN tags or custom GID tables).

## GPUDirect RDMA versus host-memory RoCE

Support for GPUDirect RDMA depends on GPU memory architecture:

- **Discrete PCIe GPUs (x86_64 data-center cards)**: when a discrete GPU and a ConnectX NIC share a supported PCIe topology, GPUDirect RDMA (`nvidia-peermem` or DMA-BUF) bypasses host RAM.
- **Unified-memory platforms (NVIDIA GB10)**: GPU and CPU share one physical memory pool, so GPUDirect RDMA does not exist on the platform. Omit `nvidia-peermem`, DMA-BUF GPUDirect, GDRCopy, `nvidia-gdrdrv-device`, `nvidia-fabricmanager`, and GPU Operator `driver.rdma.enabled`. Host-memory RoCE (via native `libibverbs` in Tessera/`gr8`, or via NCCL in upstream vLLM/SGLang) is the native high-speed path.

## Clean NCCL environment variables for vLLM and SGLang

When running NCCL-based engines (such as [`manifests/examples/dgx-spark-tp2/lws-vllm-nemotron-vl.yaml`](../manifests/examples/dgx-spark-tp2/lws-vllm-nemotron-vl.yaml)), use a minimal set of explicit NCCL variables:

```bash
NCCL_IB_DISABLE=0
NCCL_IB_HCA=mlx5_0,mlx5_2      # list active HCAs explicitly
NCCL_IB_GID_INDEX=3            # RoCE v2 over IPv4
NCCL_SOCKET_IFNAME=enp1s0f0np0 # RDMA fabric interface (never the management LAN NIC)
GLOO_SOCKET_IFNAME=enp1s0f0np0
NCCL_NVLS_ENABLE=0
NCCL_CUMEM_ENABLE=0
```

Keep `NCCL_SOCKET_IFNAME` pointed strictly at an RDMA fabric interface. Pointing it at the management LAN causes NCCL to fall back silently to TCP over 10 GbE; the model still loads and answers requests at heavily degraded speed. Always verify `NET/IB` in startup logs after any networking change.

Next: [Observability and benchmarking](09-observability-and-benchmarking.md) covers DCGM, per-process GPU memory attribution, Talos alert fixes, Tessera `/metrics`, and honest benchmarking with RealMark and GuideLLM.
