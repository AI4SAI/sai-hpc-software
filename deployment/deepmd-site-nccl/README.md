# Optional site NCCL for native DeePMD-kit 3.2.0

Some PyTorch distributions resolve a bundled NCCL through their embedded
library search path. A site build can have the same version string.
Load `deepmd-site-nccl/3.2.0` explicitly after `deepmd-kit/3.2.0` to select
a reviewed site build for new processes in that shell. The native module,
its owner and permissions, direct environment activation and SIF workflows
stay unchanged.

## Install

Use Linux with Tcl-capable Lmod, Python 3, GNU readelf and sha256sum. In this
directory, set `MODULE_ROOT` to the absolute module tree containing
`deepmd-kit/3.2.0`, `LIBRARY` to the absolute path of an immutable
`libnccl.so.2` and `SHA256` to its independently reviewed lowercase digest.
Use a compatible build in a shared, read-only release directory.

```bash
pin=(--library "$LIBRARY" --sha256 "$SHA256")
site=(--module-root "$MODULE_ROOT" "${pin[@]}")
python3 -B install.py "${site[@]}" --check
python3 -B install.py "${site[@]}" --install
python3 -B install.py "${site[@]}" --verify
```

The default check is read-only. Installation publishes a new companion module
with mode 0644 and refuses to replace existing edits. Follow the usual site
cache refresh procedure. Each load checks the library digest and rejects a
pre-existing NCCL preload. Other preload entries stay in place.

## Test

Use a shell with that module tree on `MODULEPATH` and the `pin` array above.
The mapping
check compares the Linux device and inode of the loaded library with the
reviewed file. It requires no GPU.

```bash
module load deepmd-kit/3.2.0
module load deepmd-site-nccl/3.2.0
python -B probe.py "${pin[@]}"
```

Only in an allocated two-GPU test environment, run the following separately
for normal transport selection and forced InfiniBand.

```bash
python -m torch.distributed.run --standalone --nproc-per-node=2 probe.py "${pin[@]}" --transport auto
python -m torch.distributed.run --standalone --nproc-per-node=2 probe.py "${pin[@]}" --transport ib
```

Both ranks must verify the mapped library and the results of a tensor
broadcast, all-reduce and object broadcast. The IB check also requires a
data channel using NET/IB in each rank's own NCCL log. These checks cover
single-host communication. Training, checkpoint restart and multi-host
validation remain separate.

## Remove

Unload the companion before changing the base module. Retire the companion
file only after active shells have unloaded it. Rollback accepts the matching
configuration even if the library has already gone away.

```bash
module unload deepmd-site-nccl/3.2.0
python3 -B install.py "${site[@]}" --rollback
```
