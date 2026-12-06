# Model catalog sync

`catalog.yaml` pins models independently of serving deployments. `model-sync` runs
on each GPU node labeled `ai.homelab/models-volume=true` and writes
`/var/mnt/models/catalog-status.json`. It never deletes model files. Catalog or
script edits change the ConfigMap name hash and roll the DaemonSet. Serving
workloads keep running without a restart.

## Memory policy

The PID 1 supervisor uses only the Python standard library. Each cycle starts a
new downloader process and waits for it to exit. Successful cycles wait six hours;
failed cycles retry after five minutes. SIGTERM stops the child or idle wait.
Only the short-lived child imports download libraries, so process exit releases
native allocations before the six-hour idle interval.

Defaults:

- `HF_HUB_DISABLE_XET=1`, `HF_HUB_ENABLE_HF_TRANSFER=0`: single-stream HTTP.
- `MODEL_DOWNLOAD_WORKERS=1`: download one file at a time.
- Memory request: 128 MiB. Container memory limit: 512 MiB, including file cache.
- `SYNC_INTERVAL_SECONDS=21600`: normal interval; retry interval stays 300 seconds.

Hugging Face Hub 0.36.0 streams HTTP data in bounded chunks. This trades parallel
transfer throughput for predictable memory and keeps pinned revisions,
resumable HTTP downloads, and atomic status publication. Raising worker count or
enabling native acceleration requires a fresh cold-download memory test and a
higher container limit.

By default, `huggingface_hub` blocks plain-HTTP downloads of individual files
above 50 GB. `sync.py` overrides `constants.MAX_HTTP_DOWNLOAD_SIZE = 1 << 42`
(4 TiB) because the Hub serves full HTTP GET requests on >50 GB shards cleanly.
`model-sync` stays on single-stream bounded memory even for large checkpoints.

The operating system may retain downloaded data as reclaimable file cache. Inspect
`memory.stat` and process RSS alongside container memory totals to separate
anonymous downloader memory from page cache. Lowering a memory request alone does
not release resident memory.

## Verification

Run offline lifecycle and status tests:

```bash
python3 -m unittest discover -s manifests/k8s/model-sync -p 'test_*.py' -v
kubectl kustomize manifests/k8s/model-sync
```

For download acceptance, use an isolated disk-backed `emptyDir` and the exact
source, Python image, library version, environment, and memory limit. Run a pinned
model from an empty cache, check file sizes and weight hashes against Hub
metadata, then run a second cycle to check cached reuse. Measure downloader peak
RSS, cgroup anonymous and file memory separately, OOM events, and supervisor-only
idle memory. Never delete production weights to create a cold cache.

`python3 sync.py --once` runs one cycle and exits with status 0 or 1. For isolated
tests, set `MODEL_CATALOG_PATH` to a test catalog and point `HF_HOME` at a
temporary cache directory. These overrides leave production defaults unchanged.
