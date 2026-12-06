# 3. Talos images and drivers

## Bottom line

Use one Image Factory schematic per hardware class so kernel modules, firmware, and boot arguments are pinned inside the immutable OS image. Always point `.machine.install.image` at the installer image from that exact schematic.

## Building images with Image Factory

[Talos Image Factory](https://factory.talos.dev) turns a YAML schematic into a content-addressed schematic ID. Identical schematics always produce the same ID across builds.

```bash
export TALOS_VERSION=v1.14.7
export ARCH=amd64   # or arm64
export SCHEMATIC=manifests/talos/schematics/gpu-x86_64-open.yaml

ID=$(curl -fsS -X POST -H 'Content-Type: application/yaml' \
  --data-binary @"$SCHEMATIC" \
  https://factory.talos.dev/schematics | jq -r .id)
echo "schematic: $ID"

curl -fL -o "talos-${ARCH}-${TALOS_VERSION}.iso" \
  "https://factory.talos.dev/image/${ID}/${TALOS_VERSION}/metal-${ARCH}.iso"

echo "installer: factory.talos.dev/metal-installer/${ID}:${TALOS_VERSION}"
```

Before selecting a Talos release, verify that the Image Factory catalog has published matching NVIDIA or AMD system extensions for that exact version.

## Schematics by hardware class

### Discrete NVIDIA GPU on x86_64

For Turing, Ampere, Ada, and Blackwell discrete GPUs (RTX 20-series through 50-series and datacenter equivalents), start with the open kernel module schematic in [`manifests/talos/schematics/gpu-x86_64-open.yaml`](../manifests/talos/schematics/gpu-x86_64-open.yaml):

```yaml
customization:
  systemExtensions:
    officialExtensions:
      - siderolabs/nvidia-open-gpu-kernel-modules-lts
      - siderolabs/nvidia-container-toolkit-lts
```

For older Pascal or Maxwell cards, or when a specific driver build requires the proprietary module, use [`manifests/talos/schematics/gpu-x86_64-nonfree.yaml`](../manifests/talos/schematics/gpu-x86_64-nonfree.yaml) (`siderolabs/nonfree-kmod-nvidia-lts` plus `siderolabs/nvidia-container-toolkit-lts`). Add `siderolabs/iscsi-tools` and `siderolabs/util-linux-tools` only on nodes that also host Longhorn storage.

### Unified-memory NVIDIA GB10 on arm64

On stock Talos for Grace Blackwell (GB10 / DGX Spark), use the proprietary driver schematic in [`manifests/talos/schematics/dgx-spark-nonfree.yaml`](../manifests/talos/schematics/dgx-spark-nonfree.yaml):

```yaml
customization:
  extraKernelArgs:
    - arm64.nobti
    - pci=pcie_bus_safe
  systemExtensions:
    officialExtensions:
      - siderolabs/nonfree-kmod-nvidia-lts
      - siderolabs/nvidia-container-toolkit-lts
```

This schematic hashes to `2c3e2f033ecf0565e7700c66011e47fc3f0c68a83b6b76afd5fb8d106e8fb052`. It installs NVIDIA driver `580.178.04` on Talos `v1.14.1` and `580.196.07` on Talos `v1.14.6`-`v1.14.7`.

**Why stock open modules fail on GB10:** Although NVIDIA ships open modules on DGX OS, the stock Talos `siderolabs/nvidia-open-gpu-kernel-modules-lts` build hits an RCU stall on CPU 0 during boot before the Talos API comes up. The failed schematic stays in the repo as [`manifests/talos/schematics/dgx-spark-open-DO-NOT-USE.yaml`](../manifests/talos/schematics/dgx-spark-open-DO-NOT-USE.yaml) as a warning. Using the stock proprietary extension costs zero features on GB10 because GPUDirect RDMA is unsupported on unified memory.

**64 KiB open-driver installer (`talos-dgx-kernel`):** For higher decode throughput on DGX Spark (GB10), Kindling AI publishes a Talos `v1.14.7` arm64 installer series at [`kindlingai/talos-dgx-kernel`](https://github.com/kindlingai/talos-dgx-kernel) (`ghcr.io/kindlingai/talos-dgx-kernel/installer:v1.14.7-dgx1022.12-open-64k`, alongside `open-4k` and `proprietary-4k` variants). It pairs the unmodified Talos 6.18.65 kernel compiled for 64 KiB CPU pages with open-driver ATS TLB-flush and GPU leaf-table packing patches, the `dispram` service, and startup race fixes for `nvidia-persistenced` and `nvidia-cdi-gen` (see [DGX Spark case study](case-study-dgx-spark.md)).

Omit these extensions on GB10:

- `nvidia-gdrdrv-device` (targets GPUDirect RDMA, unsupported on GB10)
- `nvidia-fabricmanager-*` (targets NVSwitch fabrics)
- External Mellanox or `mlx5` extensions (`mlx5_core`, `mlx5_ib`, and the RoCE RDMA stack are already compiled into the base Talos arm64 kernel)

### Unified-memory AMD APU with ROCm and NPU

For high-memory AMD APUs such as Ryzen AI Max+ 395 (Strix Halo, RDNA 3.5 GPU + XDNA 2 NPU), use [`manifests/talos/schematics/amd-apu-rocm.yaml`](../manifests/talos/schematics/amd-apu-rocm.yaml). Include these official extensions:

- `siderolabs/amd-ucode`
- `siderolabs/amdgpu`
- `siderolabs/amd-npu` (requires Talos `v1.14.6` or newer)
- `siderolabs/realtek-firmware` and `siderolabs/thunderbolt` (when the chassis carries Realtek NICs or USB4/Thunderbolt controllers)

Pass unified-memory TTM limits and IOMMU mode on the kernel command line inside `extraKernelArgs`:

```yaml
customization:
  extraKernelArgs:
    - iommu=pt
    - ttm.pages_limit=29360128
    - ttm.page_pool_size=29360128
```

- **Use `iommu=pt` and avoid `amd_iommu=off`.** Disabling the AMD IOMMU outright (`amd_iommu=off`) breaks `amdxdna` NPU initialization. Passthrough mode (`iommu=pt`) preserves NPU DMA translation while avoiding unnecessary IOMMU overhead on GPU memory.
- **Set `ttm.pages_limit` and `ttm.page_pool_size` via cmdline.** Values are counts of 4 KiB pages (`GiB * 1024 * 1024 / 4`). On a 128 GiB host, `29360128` pages (~112 GiB) caps GPU GTT allocation while reserving ~16 GiB for Talos, Kubernetes, and host page cache. Placing these arguments on the kernel command line guarantees `ttm.ko` receives the cap before `udev` probes `amdgpu`.

### General-purpose mini-PCs and Realtek NICs

Control-plane and storage mini-PCs also benefit from hardware-specific schematics:

- **AMD mobile mini-PCs with Realtek RTL8125B NICs:** include `siderolabs/amd-ucode` and `siderolabs/realtek-firmware`, plus stability kernel args `pcie_aspm=off`, `idle=nomwait`, `nvme_core.default_ps_max_latency_us=0`, and `processor.max_cstate=1` to eliminate PCIe link drops and C-state freezes.
- **Intel mini-PCs:** include `siderolabs/intel-ucode`, `siderolabs/i915`, and `siderolabs/mei` (add `siderolabs/iscsi-tools` and `siderolabs/util-linux-tools` for Longhorn storage nodes).
- **Legacy GRUB installations:** set `machine.install.grubUseUKICmdline: true` in the machine config on older GRUB-booted nodes so `extraKernelArgs` baked into a schematic actually apply during upgrades.

## Kernel arguments

| Kernel argument | Target hardware | Effect |
|---|---|---|
| `pci=pcie_bus_safe` | GB10 and PCIe Gen4/Gen5 RDMA hosts | Negotiates safe PCIe MaxPayload up to 512 B (Talos defaults to 128 B on some UEFI firmware). Raises dual-root 200 GbE ConnectX-7 NCCL all-reduce bandwidth to 178-189 Gb/s (up from 131-163 Gb/s). |
| `arm64.nobti` | arm64 NVIDIA nodes (GB10) | Prevents ARM Branch Target Identification faults inside the NVIDIA kernel module. |
| `iommu=pt` | AMD APUs with XDNA 2 NPU | Keeps IOMMU active for `amdxdna` NPU probing while reducing GPU DMA translation cost. |
| `ttm.pages_limit` / `ttm.page_pool_size` | AMD unified-memory APUs | Sets maximum GPU-allocatable host RAM before `amdgpu` probes. |
| `iommu.passthrough=1` | **Do NOT use on GB10** | Breaks GB10 GPU initialization with `NVRM: RmInitAdapter failed! (0x62:...:2631)` across multiple cold power cycles. |
| `amd_iommu=off` | **Do NOT use on AMD NPU nodes** | Breaks `amdxdna` NPU device probing. |

Verify PCIe MaxPayload from a privileged debug pod after applying `pci=pcie_bus_safe`:

```bash
lspci -vvv -s 0000:01:00.0 | grep -E 'MaxPayload [0-9]+ bytes, MaxReadReq'
# Expected output -> MaxPayload 512 bytes, MaxReadReq 512 bytes
```

## Sysctls and kernel modules

### Unified-memory compaction and warm reboots

All three worker patches (`gpu-worker.patch.yaml`, `amd-apu-worker.patch.yaml`, and `worker-dgx-spark.patch.yaml`) set `vm.compaction_proactiveness: "0"`. The kexec-sensitive unified-memory patches (`amd-apu-worker.patch.yaml` and `worker-dgx-spark.patch.yaml`) also set `kernel.kexec_load_disabled: "1"`:

```yaml
machine:
  sysctls:
    vm.compaction_proactiveness: "0"
    kernel.kexec_load_disabled: "1"
```

- **`vm.compaction_proactiveness: "0"`** stops background kernel memory compaction threads from stalling active token decode on GB10 and AMD APU hosts under high memory utilization.
- **`kernel.kexec_load_disabled: "1"`** forces full BIOS/UEFI reboots where warm `kexec` transitions leave hardware firmware wedged. It prevents AMD APU XDNA 2 NPU `PSP_ERROR_BAD_STATE` failures, AMD mini-PC warm-reboot hangs, and NVIDIA `RmInitAdapter` faults.

### Multi-NIC ARP and IPv6 on LAN versus cloud VPS

- **Multi-NIC L2 ARP fix:** On any node with two interfaces sharing one L2 link or fabric (such as dual-root ConnectX-7 cards), set `net.ipv4.conf.all.arp_ignore: "1"` and `net.ipv4.conf.all.arp_announce: "2"`. Without these sysctls, either NIC answers ARP for both IPs and RoCE traffic fails with `IBV_WC_RETRY_EXC_ERR`.
- **Disabling IPv6 on IPv4-only LAN nodes:** Setting `net.ipv6.conf.all.disable_ipv6: "1"` and `net.ipv6.conf.default.disable_ipv6: "1"` stops privileged containers and registry pulls from timing out on unreachable IPv6 AAAA records on IPv4-only Flannel LANs.
- **Cloud VPS IPv6 caveat:** Never disable IPv6 on cloud providers (such as Hetzner `hcloud`) whose instance metadata assigns an IPv6 address to `eth0`. Talos `AddressSpecController` fails with `EPERM` when applying the metadata address and hangs `apid` during boot.

### Kernel modules for GPU and RDMA

Declare required kernel modules under `machine.kernel.modules`:

- **NVIDIA GPUs:** `nvidia`, `nvidia_uvm`, `nvidia_modeset`, and `nvidia_drm` with `parameters: [modeset=1]`.
- **ConnectX / RoCE RDMA nodes:** `ib_core`, `ib_uverbs`, `rdma_cm`, `rdma_ucm`, `ib_umad`, `mlx5_core`, `mlx5_ib`. Omitting `rdma_ucm` removes `/dev/infiniband/rdma_cm` and breaks both the RDMA device plugin and NCCL over RoCE.

## Unlimited RLIMIT_MEMLOCK via CRIBaseRuntimeSpecConfig

RDMA memory registration, pinned unified GPU pages, and AMD XDNA 2 NPU buffers require containers to lock large regions of memory. Override the default `RLIMIT_MEMLOCK` container limit globally on GPU, RDMA, and NPU nodes with a Talos `CRIBaseRuntimeSpecConfig` document:

```yaml
apiVersion: v1alpha1
kind: CRIBaseRuntimeSpecConfig
overrides:
  process:
    rlimits:
      - type: RLIMIT_MEMLOCK
        soft: 18446744073709551615
        hard: 18446744073709551615
```

This avoids setting `IPC_LOCK` or custom ulimit wrappers on every single inference Deployment. See complete patches in [`manifests/talos/patches/gpu-worker.patch.yaml`](../manifests/talos/patches/gpu-worker.patch.yaml) and [`manifests/talos/patches/amd-apu-worker.patch.yaml`](../manifests/talos/patches/amd-apu-worker.patch.yaml).

## Udev rules for non-root AMD GPU and NPU access

To run ROCm and XDNA 2 NPU containers as non-root users, grant group `44` (`video`) read-write access to DRM render nodes, `/dev/kfd`, and `/dev/accel/accel*` via `machine.udev.rules`:

```yaml
machine:
  udev:
    rules:
      - SUBSYSTEM=="drm", KERNEL=="renderD*", GROUP="44", MODE="0660"
      - SUBSYSTEM=="kfd", KERNEL=="kfd", GROUP="44", MODE="0660"
      - SUBSYSTEM=="accel", KERNEL=="accel*", GROUP="44", MODE="0660"
```

Workloads then run non-root with `securityContext.supplementalGroups: [44]`. Full example in [`manifests/talos/patches/amd-apu-worker.patch.yaml`](../manifests/talos/patches/amd-apu-worker.patch.yaml).

## Why the installer image pins extensions

The Image Factory ISO is solely the boot environment for maintenance mode. The machine config field `.machine.install.image` controls what Talos writes to the internal NVMe disk and what every upgrade pulls later:

```yaml
machine:
  install:
    image: factory.talos.dev/metal-installer/<SCHEMATIC_ID>:v1.14.7
```

If `.machine.install.image` points at the generic `ghcr.io/siderolabs/installer:v1.14.7`, the installed node boots without any NVIDIA, AMD, or Realtek extensions even though it booted from a custom ISO. Check `talosctl -n <NODE_IP> get extensions` after every install and upgrade.

## Checking host firmware on Talos

Update BIOS, EC, and SoC firmware under the vendor OS or UEFI flash tools before installing Talos. After Talos is installed, read installed firmware versions without SSH through a temporary debug pod:

```bash
kubectl debug node/<node> --profile=sysadmin -it --image=alpine -- sh
# inside the pod
cat /sys/firmware/efi/esrt/entries/*/fw_version
apk add dmidecode && dmidecode -t 0
```

Next: [Provisioning and storage](04-provisioning-and-storage.md) covers maintenance-mode discovery, secret-safe config rendering, NVMe volume partitioning, kubelet mounts, and cluster storage tiers.
