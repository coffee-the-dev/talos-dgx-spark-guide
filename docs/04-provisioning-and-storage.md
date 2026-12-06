# 4. Provisioning and storage

## Bottom line

Discover disks and NICs in maintenance mode, render machine configs from layered patches without committing PKI or keys to Git, partition local NVMe storage declaratively at install time, and match each storage class to its I/O workload.

## Maintenance-mode hardware discovery

Prepare the host before booting the Image Factory ISO:

1. Update board firmware under the vendor OS or UEFI media while convenient.
2. Disable Secure Boot unless you maintain a custom signed Talos boot chain.
3. Connect the management NIC to the cluster LAN (and any dedicated RDMA cables if present).
4. Write the hardware-matched Image Factory ISO to USB, boot it, and note the DHCP IP shown on the console.

```bash
export MAINT_IP=<dhcp-ip-from-console>
```

### Discover disks

```bash
talosctl -n "$MAINT_IP" --insecure get disks
```

Identify the internal NVMe drive (commonly `/dev/nvme0n1`) and distinguish it from the USB installer (`/dev/sda`). Double-check the target device path before applying config because installation overwrites it.

### Discover and pin NICs

```bash
talosctl -n "$MAINT_IP" --insecure get links
talosctl -n "$MAINT_IP" --insecure get links <iface> -o yaml
```

Record each interface's `driver`, `permanentAddr`, `busPath`, and link state:

- Pin single-role management NICs by `driver` (for example `r8169` or `igc`) when all other NICs use a different driver.
- Pin multi-port or RDMA fabric NICs by `permanentAddr`. Avoid selecting interfaces by Linux device name or `hardwareAddr`, because names shift across firmware updates and bonded or virtual MACs can change.

## Declarative machine configs and layered patches

Keep cluster secrets out of Git. Generate one secrets bundle per cluster (`talosctl gen secrets -o secrets.yaml`) and store it in a password manager or SOPS-encrypted file. Keep only non-secret node patches in Git, then render final machine configs into a gitignored `out/` directory with a wrapper script:

```bash
mkdir -p out

# Generate base worker.yaml from your stored secrets bundle
talosctl gen config ai-lab https://10.0.0.10:6443 \
  --with-secrets secrets.yaml \
  --talos-version v1.13 \
  --output-types worker \
  --output out/worker.yaml

# Layer the hardware-class patch and per-node patch
talosctl machineconfig patch out/worker.yaml \
  --patch @manifests/talos/patches/gpu-worker.patch.yaml \
  --patch @out/gpu-0-net.patch.yaml \
  --output out/gpu-0.yaml
```

`talosctl` v1.14+ defaults to multi-document machine configs, so passing `--talos-version v1.13` keeps `out/worker.yaml` in single-document `machine.*` format when layering these patches and satisfies `talosctl validate --mode metal --strict`.

Ready-to-use hardware patches live in this repository:

- Generic NVIDIA GPU worker: [`manifests/talos/patches/gpu-worker.patch.yaml`](../manifests/talos/patches/gpu-worker.patch.yaml)
- Unified-memory AMD APU worker: [`manifests/talos/patches/amd-apu-worker.patch.yaml`](../manifests/talos/patches/amd-apu-worker.patch.yaml)
- 2x DGX Spark worked example: [`manifests/talos/examples/dgx-spark/worker-dgx-spark.patch.yaml`](../manifests/talos/examples/dgx-spark/worker-dgx-spark.patch.yaml), [`spark-0-fabric.yaml`](../manifests/talos/examples/dgx-spark/spark-0-fabric.yaml), and [`spark-1-fabric.yaml`](../manifests/talos/examples/dgx-spark/spark-1-fabric.yaml)

### Validate and apply

Always run strict validation before pushing config to bare metal:

```bash
talosctl validate --mode metal --strict --config out/gpu-0.yaml
talosctl apply-config -n "$MAINT_IP" --insecure --file out/gpu-0.yaml
```

Check five items before applying: correct `install.disk`, schematic-pinned `install.image`, unique hostname, accurate `permanentAddr` selectors, and zero default routes on secondary RDMA interfaces. Never run `talosctl bootstrap` on a worker node.

Once the node installs and joins, change `machine.install.wipe` to `false` in the rendered config so future configuration reconciliations never carry a wipe instruction.

## Tiered AI storage architecture

AI clusters combine multi-hundred-gigabyte read-only weights, disposable kernel caches, small relational databases, and shared media archives. No single storage tier fits all four.

| Storage tier | Backing technology | Target workloads | Avoid storing here |
|---|---|---|---|
| Local NVMe declarative volumes | Talos `VolumeConfig` + `UserVolumeConfig` (XFS `/var/mnt/models`) + optional `SwapVolumeConfig` | Active model weights, read-only `hostPath` mounts, host CPU swap | Cluster-wide stateful apps that must migrate across nodes |
| Local disposable PVCs | `local-path-provisioner` on `/var/mnt` | `TESSERA_KERNEL_CACHE` (NVRTC/HIP), Python engine caches (`TRITON_CACHE_DIR`, `TORCHINDUCTOR_CACHE_DIR`, `FLASHINFER_WORKSPACE_BASE`, `PYTHONPYCACHEPREFIX`), NVMe KV checkpoints, temporary scratch | Irreplaceable databases or stateful data |
| Replicated block storage | Longhorn (scoped to LAN storage nodes) | CloudNativePG databases, Grafana/Prometheus/Loki/Tempo state, small persistent apps | Multi-hundred-GB model weights, WAN VPS replicas, GPU node disks |
| Shared NAS storage | `csi-driver-nfs` (`Delete` and `Retain` StorageClasses) | Master model archive for multi-node sync, datasets, generated images/audio, bulk media | Prometheus TSDB, Loki indexes, Tempo traces, SQLite databases |

### Local NVMe declarative volumes

Split the internal NVMe drive on GPU workers using Talos volume documents so container images and logs cannot starve model storage, and model downloads cannot fill `/var`:

```yaml
apiVersion: v1alpha1
kind: VolumeConfig
name: EPHEMERAL
provisioning:
  maxSize: 500GiB
---
apiVersion: v1alpha1
kind: UserVolumeConfig
name: models
provisioning:
  diskSelector:
    match: system_disk
  minSize: 3TiB
  maxSize: 3TiB
filesystem:
  type: xfs
---
apiVersion: v1alpha1
kind: SwapVolumeConfig
name: swap
provisioning:
  diskSelector:
    match: system_disk
  minSize: 32GiB
  maxSize: 32GiB
```

- **Cap `EPHEMERAL` (`/var`)** at 300-500 GiB depending on disk capacity.
- **Pin `UserVolumeConfig/models`** with matching `minSize` and `maxSize` (XFS) so partition creation order never lets one volume crowd out the other. Talos mounts user volumes at `/var/mnt/<name>` (`/var/mnt/models`). XFS also supports zero-copy reflink deduplication when syncing model revisions.
- **Optional `SwapVolumeConfig` + `LimitedSwap`:** Adding a 32 GiB swap partition paired with `machine.kubelet.extraConfig.memorySwap.swapBehavior: LimitedSwap` allows cold host CPU pages to swap under memory pressure while pinned unified GPU allocations stay resident in RAM.

### Provision-time sizing gotcha

Talos honors `VolumeConfig` and `UserVolumeConfig` sizes only when partitions are first created. Editing `maxSize` on an already installed node changes nothing on disk.

To apply a new `EPHEMERAL` cap and create `/var/mnt/models` on an existing node, drain it and reset `EPHEMERAL` one node at a time:

```bash
talosctl -n <NODE_IP> reset --system-labels-to-wipe EPHEMERAL --reboot --graceful=true
```

Node identity, Kubernetes labels, taints, and static network config survive an `EPHEMERAL` wipe. Set the internal NVMe drive first in UEFI boot order before resetting, because some motherboards drop into PXE boot after a partition reset.

### Kubelet extraMounts for /var/mnt

Kubelet runs containerized on Talos. Without an explicit bind mount, pods mounting `/var/mnt/models` via `hostPath` see an empty directory:

```yaml
machine:
  kubelet:
    extraMounts:
      - destination: /var/mnt
        type: bind
        source: /var/mnt
        options:
          - bind
          - rshared
          - rw
```

### Disposable caches with local-path-provisioner

Deploy Rancher `local-path-provisioner` pointing at `/var/mnt` as the default StorageClass for node-local caches (`TESSERA_KERNEL_CACHE`, Python engine JIT and bytecode caches, disk-backed prefix KV stores). Label its namespace `pod-security.kubernetes.io/enforce: privileged` so helper pods can provision host directories.

Keep in mind that `local-path-provisioner` does not enforce PVC capacity quotas on the host filesystem. Set PVC requests honestly to match actual disk budgets (for example `16Gi` for compiler caches or `64Gi` for a KV cache store) so a later switch to quota-enforced storage never breaks boots.

### Replicated block storage with Longhorn

Scope Longhorn strictly to dedicated LAN storage nodes with opt-in labels (`storage.home/longhorn=true`, `node.longhorn.io/create-default-disk=true`). This keeps distributed block replication off GPU worker NVMe drives and off remote WireGuard VPS links.

Recommended homelab Helm settings:

- `preUpgradeChecker.jobEnabled: false` (avoids GitOps sync hangs in ArgoCD)
- `defaultSettings.nodeDownPodDeletionPolicy: delete-both-statefulset-and-deployment-pod` (allows fast failover on single-host outages)
- `defaultSettings.nodeDrainPolicy: block-if-contains-last-replica` (prevents data loss during rolling upgrades)
- `defaultSettings.defaultDataLocality: best-effort`
- `defaultSettings.guaranteedInstanceManagerCPU: 6` (lowered from the 12% default for modest homelab CPUs)
- `defaultSettings.concurrentReplicaRebuildPerNodeLimit: 2` (protects 1 GbE links during rebuilds)
- Define a 2-replica `longhorn-db` StorageClass for self-replicating databases such as CloudNativePG so you avoid triple-replicating at both Postgres and block layers.
- Omit `resources-finalizer.argocd.argoproj.io` from the Longhorn ArgoCD `Application` so an accidental app deletion cannot cascade into volume destruction.

### Shared NAS storage with csi-driver-nfs

Use `csi-driver-nfs` for bulk shared artifacts (central model library, datasets, ComfyUI outputs, media). Define both a `Delete` StorageClass and a `Retain` StorageClass, and mount critical model archives as inline NFS volumes or `Retain` PVs so a pruned PVC never deletes terabytes of weights. Set explicit memory requests and limits on `csi-nfs-node` so the OOM killer does not treat it as BestEffort, and exclude remote WAN workers from scheduling it.

Never place Prometheus TSDB, Loki filesystem indexes, Tempo traces, or SQLite databases (such as Grafana or ComfyUI asset databases) on NFS. POSIX locking and `mmap` WAL traffic over NFS cause corruption and I/O stalls. Put observability state on Longhorn and ephemeral SQLite indexes on local NVMe or `/tmp`.

## Kubelet systemReserved and evictionHard

Control planes running workloads and memory-constrained workers need explicit kubelet reservation and eviction thresholds:

```yaml
machine:
  kubelet:
    extraConfig:
      systemReserved:
        cpu: 500m
        memory: 1Gi
        ephemeral-storage: 2Gi
      evictionHard:
        memory.available: 500Mi
        nodefs.available: 5%
        nodefs.inodesFree: 5%
        imagefs.available: 15%
        imagefs.inodesFree: 5%
      evictionSoft:
        memory.available: 1Gi
        nodefs.available: 10%
      evictionSoftGracePeriod:
        memory.available: 1m30s
        nodefs.available: 2m
```

**Critical kubelet gotcha:** Overriding `evictionHard` silently drops any default signal you omit. If you specify only `memory.available` and `nodefs.available`, kubelet stops protecting `nodefs.inodesFree`, `imagefs.available`, and `imagefs.inodesFree`. Always list all five signals explicitly, and keep every `evictionSoft` threshold strictly above its matching `evictionHard` threshold so soft eviction fires first.

## Node labels, taints, and safe node join

Verify each joined GPU worker before scheduling inference pods:

```bash
kubectl get nodes -o wide
talosctl -n <NODE_IP> get extensions
talosctl -n <NODE_IP> dmesg | grep -Ei 'nvidia|NVRM|amdgpu|amdxdna|mlx5'
talosctl -n <NODE_IP> get links
talosctl -n <NODE_IP> ls /var/mnt/models
```

Two Kubernetes node-registration rules prevent hard-to-spot scheduling bugs:

1. **Set taints with `kubectl` on already-joined nodes.** Kubernetes forbids a kubelet from mutating its own taints after initial registration. Machine-config `nodeTaints` take effect only at first join. On an existing node, apply the taint once manually:
   ```bash
   kubectl taint node <gpu-node> nvidia.com/gpu=present:NoSchedule
   # or for AMD APU workers:
   kubectl taint node <apu-node> amd.com/gpu=present:NoSchedule
   ```
2. **Avoid renaming a joined node.** Changing a node's hostname in Talos machine config causes kubelet to register a brand-new Kubernetes `Node` object that lacks any manually applied taints or annotations.

After tainting GPU workers, add matching tolerations to infrastructure DaemonSets that belong on GPU nodes (`prometheus-node-exporter`, GPU device plugins, RDMA device plugin, clock-cap DaemonSet) while leaving unrelated cluster DaemonSets off GPU hardware.

Next: [GPU and accelerator sharing](05-gpu-and-accelerator-sharing.md) covers NVIDIA GPU Operator configuration on Talos, AMD ROCm device slicing, PriorityClasses, admission guardrails, and thermal clock capping.
