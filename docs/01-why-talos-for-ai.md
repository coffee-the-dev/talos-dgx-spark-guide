# 1. Why Talos Linux for an AI home lab

## Bottom line

Talos Linux is an immutable, API-driven operating system built solely to run Kubernetes. For an AI home lab, it eliminates host-level `apt` and DKMS driver breakage, keeps x86_64 and arm64 GPU workers under one declarative workflow, and minimizes OS memory overhead on unified-memory machines.

## Why Talos beats traditional Linux and hypervisors

AI home labs break most often at the boundary between the Linux kernel, GPU drivers, container runtimes, and host packages. Running Ubuntu Server, Proxmox VE, or vendor-specific Linux distributions on GPU nodes leaves mutable state on every box.

### Immutable OS and build-time pinned drivers

On Ubuntu or Debian, an unattended kernel security update triggers DKMS rebuilds of NVIDIA or AMD kernel modules. When a DKMS build fails against a newer kernel header or pulls a mismatched `nvidia-container-toolkit` version, the node boots without a GPU.

Talos moves driver assembly to build time through [Image Factory](https://factory.talos.dev). You declare a short YAML schematic listing the kernel arguments and system extensions (such as `siderolabs/nvidia-open-gpu-kernel-modules-lts`, `siderolabs/nonfree-kmod-nvidia-lts`, or `siderolabs/amdgpu`). Image Factory compiles and signs a squashfs root image whose kernel, GPU modules, and container runtime match by hash. The root filesystem mounts read-only, so runtime package drift cannot occur.

### Declarative machine configuration

Every host setting lives in versioned YAML patches: network interfaces, sysctls, kernel modules, kubelet flags, NVMe partitions, udev rules, and node labels. Rebuilding a dead drive or adding a second identical GPU worker applies the same base config and patches. Configuration lives in Git (with secrets injected at render time), which replaces ad-hoc shell history on individual hosts.

### Mixed x86_64 and arm64 fleets under one API

Modern AI home labs rarely stay homogeneous. A typical cluster combines x86_64 mini-PCs for control planes and storage, an x86_64 discrete NVIDIA box, a unified-memory AMD APU running ROCm, and arm64 NVIDIA GB10 workstations. Every node runs the same Talos release and answers the same `talosctl` gRPC API regardless of CPU architecture or vendor hardware.

### Atomic upgrades and low host overhead

Talos uses an A/B boot partition scheme. An upgrade writes the next schematic image to the inactive partition, reboots into it, and rolls back cleanly if health checks fail.

Userspace contains roughly a dozen static binaries, `containerd`, and `kubelet`. There is no systemd unit sprawl, desktop manager, snap daemon, or package cache competing for RAM. On 128 GB unified-memory boxes where every gigabyte of host RAM directly governs context window length and KV cache capacity, a minimal host footprint leaves more memory for inference.

## Comparing host platforms

| Dimension | Talos Linux (bare metal) | Ubuntu Server + kubeadm/k3s | Proxmox VE + GPU passthrough VM | Vendor OS (such as DGX OS) |
|---|---|---|---|---|
| GPU driver lifecycle | Pinned in Image Factory squashfs | `apt` + DKMS per host | Passthrough to guest OS + guest DKMS | Vendor apt repo, host-local |
| Unified-memory APU / GB10 | Supported natively on bare metal | Supported natively on bare metal | Passthrough impractical or unsupported | Supported on single vendor box |
| Config reproducibility | Full declarative YAML + `talosctl` | Ansible / cloud-init + manual drift | Hypervisor config + guest config | Manual setup or custom scripts |
| Upgrade rollback | Atomic A/B partition switch | Manual kernel/package downgrade | VM snapshot + host upgrade | Manual recovery or full re-image |
| Host RAM and CPU overhead | Minimal (~300-500 MB host RSS) | Moderate (systemd, snap, timers) | Hypervisor + guest RAM reservation | High (desktop + vendor services) |
| Local interactive shell | None (gRPC API + `kubectl debug`) | Full SSH + bash | Full SSH on host and guest | Full SSH + bash |

Bare-metal Talos also sidesteps Proxmox PCIe passthrough headaches: IOMMU group splitting, ACS override patches, vendor reset bugs on AMD GPUs, and SR-IOV configuration for ConnectX NICs. Unified-memory architectures such as NVIDIA GB10 and AMD Ryzen AI Max+ APUs share system RAM directly between CPU and GPU, so hypervisor passthrough fits poorly.

## Honest trade-offs

Talos imposes strict operational constraints. Understand these before wiping a working machine.

### No SSH and no local shell

There is no `sshd`, no bash, and no package manager on a Talos node. Routine inspection uses `talosctl` (`dmesg`, `logs`, `get links`, `get disks`, `ls`, `read`). Deeper diagnostics such as `lspci -vvv`, `dmidecode`, or `ib_write_bw` run inside ephemeral privileged pods launched via `kubectl debug node/<name> --profile=sysadmin`. Expect an adjustment period if your troubleshooting muscle memory relies on SSH.

### Extension lag on brand-new releases

When a new Talos minor or patch release lands, official NVIDIA or AMD system extensions can trail by days, or a new Linux kernel point release can temporarily break an out-of-tree GPU module. Always check the Image Factory catalog before bumping versions, and pin GPU workers to a validated release while control planes upgrade first.

### Explicit extraMounts and partition sizing

Kubelet runs inside a container on Talos. Host volumes mounted under `/var/mnt` remain invisible to pods using `hostPath` unless `machine.kubelet.extraMounts` explicitly bind-mounts `/var/mnt` with `rshared`. Declarative disk sizes in `VolumeConfig` and `UserVolumeConfig` apply only when partitions are first created, so changing `EPHEMERAL` or `/var/mnt/models` later requires wiping `EPHEMERAL` or reprovisioning the disk.

### Warm kexec reboots and GPU firmware

By default, Talos uses `kexec` to reboot rapidly without passing through BIOS or UEFI. Some GPU and NPU hardware wedges across warm kexec transitions: NVIDIA drivers can log `NVRM: RmInitAdapter failed!` and AMD XDNA 2 NPUs can fail initialization with `PSP_ERROR_BAD_STATE`. Setting `kernel.kexec_load_disabled: "1"` in sysctls or upgrading with `--reboot-mode powercycle` resolves this at the cost of slower full firmware reboots.

### Host firmware updates

BIOS, embedded controller (EC), and SoC firmware updaters rarely ship as containers. Update board firmware under the vendor OS or via UEFI flash media before installing Talos on bare metal. You can still inspect installed firmware versions later through `/sys/firmware/efi/esrt` inside a debug pod.

## When Talos is a poor fit

Skip Talos on a machine when any of these conditions apply:

- **Shared desktop or gaming workstation.** Talos has no display stack or local desktop session. Keep Ubuntu, Fedora, or Windows on a dual-use workstation.
- **Single-box ad-hoc experimentation.** If you want Docker Compose, host-level Python packages, local Jupyter notebooks on the host, and quick kernel hacking without running Kubernetes, a standard Linux install gets you running faster.
- **Brand-new hardware lacking kernel or extension support.** Pre-release GPUs, experimental vendor SDKs, or custom out-of-tree NIC drivers that require daily kernel recompilation are painful to iterate on through immutable images.
- **Mandatory proprietary host daemons.** Hardware that depends on closed-source host agents writing across `/etc` and `/usr` will fight Talos's read-only root filesystem.

## Hardware profiles covered in this guide

Every operational pattern in this guide targets four hardware classes that commonly appear in AI home labs:

1. **Single discrete NVIDIA GPU (x86_64).** Standard Turing, Ampere, Ada, or Blackwell cards (8 GB to 32 GB dedicated VRAM) running Kindling AI [Tessera](https://github.com/kindlingai/tessera) (a compact Rust and NVRTC/HIP binary with a fraction of the 10-20 GB image size of Python and PyTorch stacks), upstream vLLM or SGLang, quantized speech recognition, object detection, or diffusion workloads on a single worker.
2. **Unified-memory NVIDIA GB10 (arm64).** Compact systems such as NVIDIA DGX Spark with 128 GB unified host/GPU memory and dual-root ConnectX-7 200 GbE NICs, used standalone or paired for multi-node tensor parallelism with Tessera over native RoCEv2 verbs, Kindling AI `gr8`, or upstream vLLM over NCCL. See the full worked build in [DGX Spark case study](case-study-dgx-spark.md).
3. **Unified-memory AMD APU (x86_64 ROCm + NPU).** High-memory APUs such as AMD Ryzen AI Max+ 395 (Strix Halo, 128 GB shared RAM, RDNA 3.5 GPU, XDNA 2 NPU) serving multimodal embeddings and ROCm inference with the same multi-arch Tessera image alongside GPU CI jobs.
4. **Multi-node heterogeneous clusters.** A 3-node HA control plane on low-power mini-PCs, dedicated storage workers, multiple GPU tiers isolated with labels and taints, optional WireGuard cloud VPS workers, and an optional high-speed RoCEv2 RDMA rail.

Next: [Cluster architecture](02-cluster-architecture.md) covers control-plane quorum, node isolation, memory models, network planes, GitOps, and secrets hygiene.
