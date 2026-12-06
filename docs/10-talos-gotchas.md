# 10. Talos gotchas

A field reference of traps encountered running Talos Linux across heterogeneous CPU, NVIDIA GPU, AMD APU, and RDMA nodes.

## Universal Talos and GPU gotchas

### The installer image controls installed extensions

The ISO boots only the initial install environment. The machine config field `.machine.install.image` determines which image and system extensions land on disk. Leaving it pointed at the generic `ghcr.io/siderolabs/installer` silently drops NVIDIA, AMD, and storage extensions on install and on every future upgrade. Always use the matching `factory.talos.dev/metal-installer/<SCHEMATIC_ID>:<VERSION>` image.

### Upgrade controllers can move GPU nodes off tested releases

Cluster-wide Talos upgrade controllers (such as `tuppr`) will attempt to roll every node onto a newly published Talos release, including versions whose GPU kernel extensions remain untested. A failed upgrade leaves the GPU node cordoned (`SchedulingDisabled`) for hours while multi-node serving pods stay Pending, or leaves peer nodes running mismatched Talos and driver builds.

Mitigations:

- Pin GPU nodes to validated versions with node annotation `tuppr.home-operations.com/version`.
- Verify that the upgrade controller targets each node's Image Factory schematic.
- Keep every peer in a distributed serving group on the exact same Talos and driver release.
- Check `kubectl get nodes` for `SchedulingDisabled` before debugging a stalled serving pod.

### Joined nodes ignore machine-config taint changes

Once a worker joins Kubernetes, it cannot alter its own `nodeTaints` via Talos machine config. Declare `nodeTaints` in machine config for fresh installs, and manage taints on existing nodes with `kubectl taint`. Avoid renaming a joined node in its machine config because the re-registered node object appears without hand-applied taints.

### EPHEMERAL and UserVolumeConfig sizes apply only at provisioning

`VolumeConfig` `maxSize` for `EPHEMERAL` and `UserVolumeConfig` disk sizes take effect only when the partitions are first created. Applying a new size to an already-installed node changes nothing until you wipe the partition (`talosctl reset --system-labels-to-wipe EPHEMERAL --reboot --graceful=true`, one node at a time). Set the NVMe drive first in UEFI boot order beforehand because a reset node can fall back to PXE boot.

### hostPath volumes under /var/mnt require kubelet extraMounts

Mounting a `UserVolumeConfig` at `/var/mnt/models` makes it visible to Talos, while kubelet runs inside its own mount namespace. Add a bind entry for `/var/mnt` with `rshared` under `machine.kubelet.extraMounts` (see [provisioning and storage](04-provisioning-and-storage.md)), or pods mounting `hostPath: /var/mnt/models` see an empty directory.

### Overriding kubelet evictionHard drops omitted defaults

If you set `evictionHard` in kubelet config with only partial thresholds (for example `memory.available` and `nodefs.available`), kubelet silently drops its built-in defaults for `nodefs.inodesFree`, `imagefs.available`, and `imagefs.inodesFree`. Declare all five signals explicitly, and keep `evictionSoft` strictly looser than `evictionHard` so soft eviction can actually fire.

### Flannel kube-network-policies omits the /var/run/nri mount

Talos's built-in Flannel `kube-network-policies` DaemonSet omits mounting hostPath `/var/run/nri`. Without the NRI hook, newly started pods bypass egress `NetworkPolicy` enforcement for several seconds and briefly appear as external endpoints to peers. Apply a small ArgoCD Server-Side Apply partial patch (`Prune=false,Delete=false`) mounting `/var/run/nri` into the DaemonSet, and add a short `wait-for-netpol` init check on sensitive ephemeral CI runners.

### WireGuard interfaces require explicit routes

Unlike `wg-quick`, Talos does not generate kernel routing entries from WireGuard `allowedIPs`. Declare every remote cluster, pod, or LAN subnet explicitly under `routes:` on the WireGuard interface, and configure `kubelet.nodeIP.validSubnets` so remote workers advertise their intended node IP.

### hostNetwork shares Talos port 50000

Pods with `hostNetwork: true` share the host TCP and UDP port table. Talos binds port `50000` to `apid` on every node (and `50001` to `trustd` on control planes). Tessera uses `--peers <ip>:29500` by default and avoids the conflict; upstream PyTorch, Ray, or vLLM recipes that default to `MASTER_PORT=50000` fail at boot with address-in-use and must move to unused ports such as `29500`, `29521`, or `29531`.

### Read-only rootfs triggers alert storms and requires persisted caches

Talos mounts read-only squashfs root filesystems (`fstype="rootfs"`) that permanently report 97-99% full. Default Prometheus disk alerts fire continuously until you exclude `fstype!="rootfs"` (see [observability and benchmarking](09-observability-and-benchmarking.md)). Because the root filesystem is immutable, persist `TESSERA_KERNEL_CACHE` (NVRTC/HIP kernel cache for Tessera) and Python engine caches (Triton, TorchInductor, CUDA JIT, `PYTHONPYCACHEPREFIX` for vLLM and SGLang) on a disposable `local-path` PVC or explicit `hostPath` under `/var/mnt/...`.

### Admin talosconfig certificates expire

Default Talos admin client certificates expire after their configured lifetime. Before expiration, generate a replacement key, CSR, and signed client certificate from your machine CA using `talosctl gen key`, `talosctl gen csr`, and `talosctl gen crt --hours <N>`, then update your local `talosconfig`.

### Debugging without a host shell

Talos ships no SSH daemon and no interactive host shell. Use `talosctl dmesg`, `talosctl get links`, `talosctl get extensions`, and `talosctl ls /dev/infiniband` for host inspection. When you need `lspci`, `/sys` traversal, or firmware dumps (`dmidecode`, `/sys/firmware/efi/esrt`), run a privileged ephemeral debug container:

```bash
kubectl debug node/<node-name> --profile=sysadmin -it --image=alpine -- sh
```

## Hardware and RDMA gotchas

### Stock open NVIDIA driver stalls on GB10

On stock 4 KiB Talos arm64 kernels, `siderolabs/nvidia-open-gpu-kernel-modules-lts` hits an RCU stall on CPU 0 during boot before `apid` starts. Use `siderolabs/nonfree-kmod-nvidia-lts` on stock Talos images, or switch to the patched 64 KiB open-driver installer from [`kindlingai/talos-dgx-kernel`](https://github.com/kindlingai/talos-dgx-kernel) (see [Talos images and drivers](03-talos-images-and-drivers.md) and [case-study-dgx-spark.md](case-study-dgx-spark.md)).

### kexec warm reboots can wedge GPUs and NPUs

Talos defaults to kexec warm reboots during upgrades and routine reboots. On NVIDIA GB10, repeated warm reboots can leave the GPU uninitialized (`NVRM: RmInitAdapter failed! (0x62:0x1a:2631)` with `nvidia.com/gpu: 0`). On AMD unified-memory APUs, kexec wedges the XDNA NPU (`PSP_ERROR_BAD_STATE`), and some AMD mini-PCs freeze outright. Always pass `--reboot-mode powercycle` to `talosctl upgrade` and `talosctl reboot --mode powercycle` on affected hardware, or disable kexec permanently with sysctl `kernel.kexec_load_disabled: "1"`.

### iommu.passthrough=1 breaks GB10 while iommu=pt works on AMD APUs

Passing `iommu.passthrough=1` on NVIDIA GB10 causes `NVRM: RmInitAdapter failed!` even across multiple cold power cycles on driver `580.178.04`. Keep default IOMMU DMA translation on GB10.

On x86_64 AMD unified-memory APUs with XDNA NPUs, pass `iommu=pt` and avoid `amd_iommu=off`, which breaks `amdxdna` NPU device probing.

### Two NICs on one L2 link break RoCE ARP

When two ConnectX PCIe functions share one physical QSFP port or two NIC ports share an L2 segment, default Linux ARP lets either interface answer for both local IPs. TCP and ICMP pings succeed while RoCE on the second subnet sends frames to the wrong HCA GID and fails with `IBV_WC_RETRY_EXC_ERR`.

```yaml
machine:
  sysctls:
    net.ipv4.conf.all.arp_ignore: "1"
    net.ipv4.conf.all.arp_announce: "2"
```

### Missing rdma_ucm hides /dev/infiniband/rdma_cm

Base Talos kernels ship inbox `mlx5` and InfiniBand drivers, while loading only modules declared in machine config. Omitting `rdma_ucm` prevents `/dev/infiniband/rdma_cm` creation and breaks `k8s-rdma-shared-dev-plugin`, native-verbs engines (Tessera and `gr8`), and NCCL RoCE; omitting `ib_umad` breaks `ibstat` and perftest diagnostics. List all seven modules explicitly (see [multi-node RDMA and NCCL](08-multi-node-rdma-and-nccl.md)).

### cpufreq sysfs reads hang node-exporter on GB10

The default `cpufreq` collector in `prometheus-node-exporter` blocks on GB10 sysfs reads and causes HTTP 503 scrape timeouts. Pass `--no-collector.cpufreq` in your `node-exporter` arguments.

### Disabling IPv6 on cloud VPS nodes hangs apid

Setting `net.ipv6.conf.all.disable_ipv6: "1"` and `net.ipv6.conf.default.disable_ipv6: "1"` prevents IPv6 registry timeouts on IPv4-only LAN workers. Avoid those sysctls on cloud VPS workers whose provider metadata pushes an IPv6 address onto `eth0`; Talos `AddressSpecController` fails with `EPERM` and hangs `apid` during boot.
