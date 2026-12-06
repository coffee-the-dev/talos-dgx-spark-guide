# 2. Cluster architecture

## Bottom line

Run a 3-node control plane on general-purpose machines, isolate GPU and storage nodes with explicit labels and taints, keep management, pod, and optional RDMA traffic on distinct planes, and manage cluster state through GitOps with externalized secrets.

## Control-plane high availability

Etcd requires an odd number of voting members to survive a reboot or disk failure. Three control-plane nodes tolerate one node down for upgrades or hardware faults. A two-node control plane provides zero fault tolerance because losing either member breaks quorum.

Keep etcd off GPU workers. Heavy model loading, memory pressure on unified-memory nodes, and frequent GPU driver experiments introduce latency spikes that stall etcd heartbeats. Low-power x86_64 mini-PCs or small workstations make reliable control planes.

Configure two Talos native HA features on every cluster:

- **External API VIP (`Layer2VIPConfig`).** Assign a dedicated LAN IP (for example `10.0.0.10`) as the cluster control-plane VIP across all three control-plane nodes. Standardize `cluster.controlPlane.endpoint` on `https://10.0.0.10:6443` in every control-plane and worker config, and include both the VIP and each control-plane node IP in `cluster.apiServer.certSANs`. Splitting endpoints across individual node IPs creates a silent single point of failure during maintenance.
- **Local API proxy (`kubePrism`).** Enable `machine.features.kubePrism.enabled: true` on port `7445` on all nodes. KubePrism runs a local load balancer on `127.0.0.1:7445` inside every Talos node so `kubelet` and system pods keep healthy Kubernetes API access even while the external VIP fails over.

```yaml
machine:
  features:
    kubePrism:
      enabled: true
      port: 7445
---
apiVersion: v1alpha1
kind: Layer2VIPConfig
name: 10.0.0.10
link: eth0
```

## Heterogeneous multi-arch node roles

A mixed x86_64 and arm64 AI home lab stays predictable when every node declares its hardware role through labels and taints. Without explicit isolation, general cluster workloads schedule onto GPU workers and consume unified memory, while distributed block storage replicates terabytes across 1 GbE WAN links or inference NVMe drives.

| Node tier | Typical hardware | Labels | Taints | Primary workloads |
|---|---|---|---|---|
| Control plane / general | 3x x86_64 mini-PCs | Default control-plane labels | Optional (allow general scheduling if RAM permits) | etcd, API server, ArgoCD, Prometheus, Gateway, LiteLLM router |
| Storage workers | x86_64 LAN nodes with fast NVMe | `storage.home/longhorn=true`, `node.longhorn.io/create-default-disk=true` | None | Longhorn replicas, databases (CloudNativePG), stateful apps |
| Discrete NVIDIA GPU | x86_64 box (8-32 GB VRAM) | `accelerator=nvidia-gpu`, `hardware.nvidia.com/gpu=true`, `ai.homelab/models-volume=true`, optional `gpu.role=ancillary` | `nvidia.com/gpu=present:NoSchedule` | Single-node Tessera (LLM, ASR, embeddings), upstream vLLM or SGLang, object detection |
| Unified-memory NVIDIA GB10 | arm64 DGX Spark (128 GB) | `accelerator=nvidia-gb10`, `hardware.nvidia.com/gpu=true`, `hardware.nvidia.com/gb10=true`, `ai.homelab/models-volume=true`, optional `hardware.nvidia.com/rdma=true` | `nvidia.com/gpu=present:NoSchedule` | Multi-node TP inference (Tessera, `gr8`, upstream vLLM), VLMs, TTS, diffusion, GPU CI |
| Unified-memory AMD APU | x86_64 Ryzen AI Max+ (128 GB) | `accelerator=amd-apu`, `hardware.amd.com/gpu=true`, `ai.homelab/models-volume=true` | `amd.com/gpu=present:NoSchedule` | Tessera ROCm embeddings and inference, ROCm CI runners |
| Remote burst / egress worker | Cloud VPS over WireGuard | `topology.kubernetes.io/region=remote`, `node.role/remote=true` | Optional or excluded via `nodeAffinity` | Public ingress relays, stateless web services, WAN egress |

Two placement rules prevent most homelab outages:

1. **Keep general pods and distributed storage off GPU nodes.** Taint every dedicated GPU node with `NoSchedule` and opt into Longhorn strictly by label (`storage.home/longhorn=true`). Only workloads that explicitly tolerate the GPU taint run on GPU hardware.
2. **Keep heavy platform infrastructure off constrained or remote nodes.** Add `nodeAffinity` exclusions on ArgoCD, Prometheus, Loki, Grafana, Tempo, NGINX Gateway Fabric (both controller and data-plane DaemonSet), MetalLB speakers, Redis, KEDA, and `csi-nfs-node` so memory-heavy controllers and LAN-only daemons never land on small or WireGuard-attached remote workers.

## Discrete VRAM versus unified memory

Hardware memory architecture changes how you size workloads, configure Kubernetes Deployments, and alert on memory pressure.

On a **discrete NVIDIA GPU** (for example an 8 GB, 16 GB, or 24 GB card), VRAM sits behind PCIe and remains physically separate from host RAM. `nvidia-smi` reports exact per-process VRAM usage. Out-of-memory faults inside CUDA usually kill only the offending GPU process while leaving the host OS intact. When sharing an 8 GB discrete card across lightweight speech and vision services, cap each framework's allocator explicitly (such as PyTorch memory fraction limits) so one model cannot starve its neighbor.

On **unified-memory nodes** (128 GB NVIDIA GB10 or 128 GB AMD APU), model weights, KV caches, CUDA or HIP graphs, OS page cache, container RSS, and kernel slabs share one physical RAM pool:

- **Pod cgroup limits miss GPU allocations.** Neither `resources.limits.memory` nor `kubectl top` accounts for unified GPU allocations. A seemingly small utility container or `kubectl exec python3` on a loaded node can push the host into the kernel OOM killer and terminate an active inference rank.
- **`nvidia-smi` omits memory usage on GB10.** It prints `Memory-Usage: Not Supported`. Monitor host `MemAvailable` and Linux PSI memory pressure through `node-exporter` and per-process attribution exporters (covered in [Observability and benchmarking](09-observability-and-benchmarking.md)).
- **Loading strategy dictates stability.** Eagerly staging safetensors weights in anonymous RAM doubles peak memory and OOM-kills large models. Lazy `mmap` loading reads weights through reclaimable page cache.
- **Rolling updates fail under tight memory.** Always set `strategy: {type: Recreate}` on GPU Deployments so Kubernetes terminates the old pod and releases its unified memory before starting the replacement.
- **High steady-state utilization is normal.** A healthy serving node often sits above 90% host memory utilization. Exclude unified-memory nodes by Kubernetes node label from default 90% host-memory alerts and alert near exhaustion (for example 98% or sustained PSI stalls).

## Network planes

Separating traffic by role prevents high-bandwidth model transfers or public egress from destabilizing cluster control traffic.

```text
  LAN / Management (10.0.0.0/24, MTU 1500)
    Control planes, kubelet, MetalLB L2/BGP, Gateway API, NAS NFS
         |
  Pod Overlay (Flannel VXLAN, bound via --iface-can-reach=10.0.0.1)
    kube-network-policies + /var/run/nri mount fix
         |
  Optional Remote Tunnel (WireGuard, explicit static routes)
    Cloud VPS workers (excluded from MetalLB & LAN Gateway)
         |
  Optional RDMA Rail (10.100.0.0/24 + 10.101.0.0/24, MTU 9000, no default route)
    GPU-to-GPU RoCEv2 + NCCL tensor parallelism
```

### Management and host DNS

Pin static router and public DNS servers in `machine.network.nameservers` (for example `10.0.0.1`, `1.1.1.1`, `9.9.9.9`) on every Talos node. Never point host-level `nameservers` solely at an in-cluster DNS Service, because node boot and `containerd` image pulls must succeed before CoreDNS or in-cluster DNS pods are healthy.

### Flannel CNI, NetworkPolicies, and the NRI mount fix

Talos ships with Flannel enabled by default. Passing `--iface-can-reach=<lan-gateway>` (for example `--iface-can-reach=10.0.0.1`) in Flannel args guarantees Flannel binds the management or tunnel interface on multi-homed GPU nodes with secondary RDMA or public NICs.

Enable standard Kubernetes `NetworkPolicy` enforcement by setting `cluster.network.cni.flannel.kubeNetworkPoliciesEnabled: true`.

**Critical Talos NRI gotcha:** Talos omits mounting `/var/run/nri` into the `kube-network-policies` container. Without the Node Resource Interface socket, `kube-network-policies` learns about new pods asynchronously through the API server, which leaves brand-new pods bypassing egress NetworkPolicies for their first seconds (Kubernetes issue `#85966`). Fix this with a small Server-Side Apply partial patch on the `kube-network-policies` DaemonSet (`Prune=false,Delete=false` in ArgoCD) that mounts hostPath `/var/run/nri`:

```yaml
apiVersion: apps/v1
kind: DaemonSet
metadata:
  name: kube-network-policies
  namespace: kube-system
spec:
  template:
    spec:
      containers:
        - name: kube-network-policies
          volumeMounts:
            - name: nri
              mountPath: /var/run/nri
      volumes:
        - name: nri
          hostPath:
            path: /var/run/nri
            type: DirectoryOrCreate
```

Avoid leaving temporary allow-all compatibility NetworkPolicies active once namespace rules are written. Because Kubernetes NetworkPolicies are additive, a single permissive policy silently cancels strict ingress rules protecting secret bridges or unauthenticated services.

### MetalLB L2 and BGP load balancing

MetalLB exposes `LoadBalancer` Services on bare metal using per-namespace `IPAddressPool` resources. Running `L2Advertisement` and `BGPAdvertisement` side by side serves both local and routed networks:

- **`L2Advertisement`** announces VIPs on the local broadcast domain. Set `gratuitousARPInterval: 30` so failover heals stale ARP caches on consumer routers.
- **`BGPPeer` and `BGPAdvertisement`** advertise `/32` host routes to a BGP-capable router for ECMP and fast routed-VLAN failover. When the router lacks BFD, tighten timers (`keepaliveTime: 3s`, `holdTime: 9s`) and configure an inbound prefix-list on the router accepting only your MetalLB CIDR.
- Exclude remote cloud VPS workers from both MetalLB speaker DaemonSets and advertisements so WAN nodes never claim LAN VIPs.

### Gateway API and cert-manager

Use Kubernetes Gateway API with NGINX Gateway Fabric and `cert-manager` for unified HTTPS ingress:

- Issue a single wildcard `Certificate` (`*.ai.example.com`) via Let's Encrypt DNS-01. Pass `--dns01-recursive-nameservers=1.1.1.1:53,8.8.8.8:53` and `--dns01-recursive-nameservers-only` to `cert-manager` so local split-horizon DNS never breaks ACME TXT record verification.
- Set `externalTrafficPolicy: Local` on the Gateway data-plane Service to preserve true client source IPs for LAN allowlist policies (`SnippetsPolicy` or `SnippetsFilter`).
- Redirect every HTTP listener to HTTPS so API keys and web control-plane logins never travel in cleartext on the LAN.

If you run in-cluster HA DNS behind MetalLB, separate the stateful configuration origin from a 3-replica stateless serving `StatefulSet` (`emptyDir`, `dnsPolicy: Default` to avoid CoreDNS loops, `PodDisruptionBudget`, `externalTrafficPolicy: Local`, and a sentinel-record readiness probe). Services exposing both TCP and UDP on port 53 require `ServerSideApply=true` in ArgoCD.

### Optional WireGuard remote workers

You can join remote cloud VPS workers to a home Talos cluster over WireGuard for burst CPU or public egress workloads. Two Talos behaviors matter:

1. **Explicit routes are mandatory.** Unlike `wg-quick`, Talos does not install kernel routes from WireGuard `allowedIPs`. Declare every remote pod, service, and LAN subnet explicitly under `machine.network.interfaces[].routes`.
2. **Pin kubelet node IPs.** Set `machine.kubelet.nodeIP.validSubnets` so remote workers advertise their WireGuard address (or LAN address when `wg0` carries management traffic exclusively).

### Optional dedicated RDMA rail

Multi-node tensor-parallel inference benefits from a dedicated 100-200 GbE RoCEv2 fabric on non-routed subnets (`10.100.0.0/24`, `10.101.0.0/24`) with MTU 9000 jumbo frames. Keep the management and Flannel NIC at standard MTU 1500. See [Multi-node RDMA and NCCL](08-multi-node-rdma-and-nccl.md) for switched mesh and direct-cable topologies.

## GitOps with ArgoCD

An App-of-Apps structure keeps both infrastructure and AI services reproducible:

- **Root Application** watches `k8s/*/app.yaml` with `prune: true` and `selfHeal: true`.
- **Separate `AppProject` boundaries** isolate core platform services (`core-infra`) from AI workloads (`ai-workloads`). Restrict `clusterResourceWhitelist` per project and block nested `Application` and `ApplicationSet` creation inside `namespaceResourceBlacklist`.
- **`syncWindows`** restrict automatic syncs on disruptive multi-node LLM deployments to a weekly maintenance window while keeping manual syncs open.
- **`ignoreDifferences`** prevents GitOps fights against dynamic controllers: ignore `/spec/replicas` for KEDA-scaled deployments, list operational UI controllers under `managedFieldsManagers` so live scaling via `/scale` stays clean, and add `resource.exclusions` for Actions Runner Controller `AutoscalingListener` resources to stop infinite prune-recreate loops.
- **Size the controller memory.** Clusters approaching 80-100 Applications can OOM `argocd-application-controller` during startup cache sync at 2 GiB; set `requests.memory: 2Gi` and `limits.memory: 4Gi`.

## Secrets hygiene

Treat Git as strictly public-safe even in private repositories.

1. **Never commit Talos PKI, `talosconfig`, or WireGuard private keys.** Keep Talos base secrets (`talosctl gen secrets`) in a password manager or SOPS-encrypted store. Render node configs with a small script into a gitignored `out/` directory and run `talosctl validate` on the rendered output before every apply.
2. **Bootstrap ESO with SOPS and Age.** Store only the credentials needed to authenticate to your External Secrets Operator (ESO) backend using SOPS + Age. Deliver all workload secrets (Hugging Face tokens, API keys, TLS credentials, database passwords) through `ExternalSecret` objects.
3. **Restrict shared `ClusterSecretStore` access with CEL.** When one `ClusterSecretStore` serves many namespaces, enforce a per-namespace secret path allowlist with a native Kubernetes `ValidatingAdmissionPolicy`. Include a `matchConditions` exemption for terminating finalizer updates (when `object.metadata.deletionTimestamp` is set and `object.spec == oldObject.spec`) so deleting a namespace never deadlocks on finalizer cleanup.

```yaml
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata:
  name: restrict-externalsecret-paths
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - apiGroups: ["external-secrets.io"]
        apiVersions: ["v1", "v1beta1"]
        operations: ["CREATE", "UPDATE"]
        resources: ["externalsecrets"]
  matchConditions:
    - name: allow-terminating-finalizer-cleanup
      expression: "!(has(object.metadata.deletionTimestamp) && object.spec == oldObject.spec)"
  validations:
    - expression: "object.spec.data.all(d, d.remoteRef.key.startsWith(object.metadata.namespace + '/'))"
      message: "ExternalSecret remoteRef keys must match the owning namespace prefix."
```

## Pull-through registry mirror

Compact Rust-based serving images such as Kindling AI Tessera (`ghcr.io/kindlingai/tessera`) stay well below the 10-20 GB footprint of Python and PyTorch containers, yet clusters running upstream vLLM, SGLang, ComfyUI, CUDA, or ROCm images still pull tens of gigabytes across nodes and risk Docker Hub rate limits during restarts.

Deploy an in-cluster pull-through mirror (for example two `distribution/registry` containers proxying Docker Hub and GHCR) backed by a shared PVC or storage volume. Mount separate `subPath` directories (`docker` and `ghcr`) for each mirror container so concurrent `uploadpurging` jobs never corrupt shared blobs, pin the registry image tag, and run periodic garbage collection.

Pin a static `spec.clusterIP` on the mirror Service (for example `10.96.0.200`) and list it ahead of upstream endpoints in every Talos node config:

```yaml
machine:
  registries:
    mirrors:
      docker.io:
        endpoints:
          - http://10.96.0.200:5000
          - https://registry-1.docker.io
      ghcr.io:
        endpoints:
          - http://10.96.0.200:5001
          - https://ghcr.io
```

Pinning a static `ClusterIP` avoids circular DNS failures when host `nameservers` point strictly to external and router DNS, and recreating the Service keeps the exact IP already baked into node configs. If the mirror pod is down during bootstrap, `containerd` falls back directly to the upstream registry.

Next: [Talos images and drivers](03-talos-images-and-drivers.md) details Image Factory schematics, kernel arguments, sysctls, and container runtime limits for NVIDIA, AMD, and general-purpose hardware.
