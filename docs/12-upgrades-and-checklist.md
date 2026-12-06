# 12. Upgrades, backups, and acceptance checklist

## Manual Talos upgrades

Follow this sequence whenever upgrading GPU workers manually:

1. Verify that the Image Factory catalog publishes your required extensions (`nvidia-open-gpu-kernel-modules-lts`, `nonfree-kmod-nvidia-lts`, or `amdgpu` and `amd-npu`) for the target Talos release.
2. Confirm the installer URI for your schematic: `factory.talos.dev/metal-installer/<SCHEMATIC_ID>:<NEW_VERSION>`.
3. Scale down active multi-node serving groups cleanly (tensor-parallel ranks restart together whenever one peer reboots).
4. Upgrade one node at a time with `--reboot-mode powercycle` to avoid kexec GPU and NPU initialization faults:

```bash
talosctl -n <NODE_IP> upgrade \
  --image factory.talos.dev/metal-installer/<SCHEMATIC_ID>:<NEW_VERSION> \
  --reboot-mode powercycle
```

5. Run the acceptance checks below on the upgraded node before starting the next peer.
6. Keep every node in a multi-node serving group on the exact same Talos and GPU driver version.

## Declarative upgrades with tuppr and Renovate

Once your cluster grows past two or three nodes, declarative upgrade controllers remove manual drift while protecting stateful workloads and sensitive GPUs.

### Scheduled Talos and Kubernetes rollouts with tuppr

- Enable `machine.features.kubernetesTalosAPIAccess` scoped strictly to the `system-upgrade` namespace with role `os:admin`.
- Define `TalosUpgrade` and `KubernetesUpgrade` CRDs with weekly maintenance windows, `parallelism: 1`, and `drain.enabled: true`.
- Configure CEL `healthChecks` on both `TalosUpgrade` and `KubernetesUpgrade` so the controller waits before draining the next node until every Kubernetes Node reports `Ready`, every CloudNativePG `Cluster` reports `readyInstances == spec.instances`, and every attached Longhorn volume reports healthy replication state.
- Hold GPU nodes on validated Talos versions using the node annotation `tuppr.home-operations.com/version: "<version>"` until you verify new kernel extensions on a test node.
- Keep `tuppr`'s `talosctl` image tag aligned with your cluster's Talos minor version.

### Dependency hygiene with Renovate

- Pin OCI Helm charts by `sha256` digest and Git-sourced charts by 40-character commit SHA.
- Enforce `minimumReleaseAge: "3 days"` and disable automerge so fresh releases soak before touching the cluster.
- Keep Talos and Kubernetes minor and patch PRs separate, and advance one version step at a time.

## GPU Operator upgrades

1. Keep `driver.enabled: false` and `toolkit.enabled: false` (when using the Talos container toolkit extension) in [`manifests/k8s/gpu-operator/values.yaml`](../manifests/k8s/gpu-operator/values.yaml).
2. Diff upstream chart defaults for CDI paths, NFD PCI/USB class whitelists, and time-slicing ConfigMap schemas before applying.
3. Re-run the CUDA smoke test after the Operator pods settle (see [GPU and accelerator sharing](05-gpu-and-accelerator-sharing.md)).

## Backup and disaster recovery basics

- **Automated etcd snapshots**: schedule periodic `talosctl etcd snapshot` backups to off-node storage and practice restoring a snapshot into a scratch VM before you ever need it in anger.
- **Database WAL archiving**: configure CloudNativePG `ScheduledBackup` and continuous WAL archiving for every stateful Postgres cluster. Crash-consistent block snapshots alone leave relational databases exposed to partial-transaction recovery gaps.
- **Off-site replication and per-bucket credentials**: replicate etcd snapshots, database WAL archives, and Longhorn backups to an off-site bucket separate from your primary on-prem NAS. Issue separate S3 credentials per backup bucket so a compromised application pod can never read or delete cluster-wide infrastructure backups.
- **Machine secrets and PKI**: store Talos machine secrets, CA keys, and Age recovery keys in an encrypted password manager or offline vault outside Git, and render configs on demand into a gitignored output directory.

## Acceptance checklist

### Core cluster checks

- Every upgraded node boots cleanly, reports `Ready`, and shows expected extensions (`talosctl get extensions`) and kernel args (`talosctl read /proc/cmdline`).
- Control plane etcd reports healthy quorum and `kubePrism` answers on `127.0.0.1:7445`.
- `EPHEMERAL`, `/var/mnt/models`, `local-path`, and Longhorn volumes mount cleanly and pass read/write tests.
- `kube-network-policies` mounts `/var/run/nri` and enforces egress rules on newly created pods.
- `node-exporter` and Prometheus scrape cleanly without `rootfs` false alarms.

### GPU and serving checks

- `talosctl dmesg` contains zero `NVRM`, `amdgpu`, or `amdxdna` initialization errors.
- `kubectl get nodes` advertises expected `nvidia.com/gpu` (or `amd.com/gpu` / `squat.ai/amdgpu`) counts above `0`.
- CUDA vector-add (or ROCm device check) passes on every GPU worker.
- Offline model sync reports `ready` for pinned revisions, and serving pods start cleanly with `HF_HUB_OFFLINE=1`.
- Streaming SSE replies pass through the Gateway and inference router without response buffering.
- A short matched-decode run lands within 5% of your prior baseline, and host `MemAvailable` holds safe headroom after warm-up (at least 5 GiB on unified-memory nodes).
- Running versions are recorded: Talos (and `talos-dgx-kernel` variant if used), schematic ID, GPU driver, GPU Operator, LWS, firmware, `model-loader`, Tessera (or `gr8` / NCCL / ROCm / vLLM), and serving container image digests.

### Optional RDMA and GB10 checks

- ConnectX functions bind `mlx5_core`, fabric links report `Up` at MTU `9000`, and `/dev/infiniband/rdma_cm` exists.
- Jumbo ping (`ping -M do -s 8972`) succeeds across all RDMA subnets in both directions.
- `lspci` shows `MaxPayload 512 bytes` on ConnectX-7 functions with `pci=pcie_bus_safe` present in `/proc/cmdline`.
- Host-memory `ib_write_bw` reaches ~97 Gb/s per ConnectX-7 function (~182 Gb/s across both functions).
- Multi-node serving confirms RDMA transport: Tessera binds active `--verbs` HCAs cleanly with `--sums arx`, and NCCL `all_reduce_perf` across both roots reaches 178-189 Gb/s at 256 MiB using default 8 channels (`NET/IB`).
- Nodes upgraded with `--reboot-mode powercycle` return with GPUs intact and zero `RmInitAdapter` faults.

## Operating rules

1. Install and upgrade every node using the Image Factory installer that matches its hardware schematic.
2. Reboot and upgrade kexec-sensitive GPU and NPU nodes with `--reboot-mode powercycle` (or `kernel.kexec_load_disabled=1`).
3. Treat GPU time-slice replicas as admission tickets that share compute, memory, and fault domains.
4. Pin multi-node tensor-parallel ranks one per host via explicit `nodeSelector` or required hostname anti-affinity.
5. Judge node capacity by host `MemAvailable`, request latency, and tokens per second.
