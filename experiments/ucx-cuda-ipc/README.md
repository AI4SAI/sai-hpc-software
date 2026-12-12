# CUDA IPC allocation reuse in UCX

Use this experiment to separate correctness of CUDA-aware MPI transfers from
evidence that an allocator reused an address range. It makes no changes to UCX.
The corresponding upstream discussion is [openucx/ucx#12292](https://github.com/openucx/ucx/pull/12292).

## Transfer check

Build with a CUDA-aware MPI implementation and a CUDA toolkit.

```sh
mpicc -std=c11 -O2 -Wall -Wextra -I"$CUDA_HOME/include" mpi_repro.c \
  -L"$CUDA_HOME/lib64" -lcudart -o mpi_repro
```

In an allocated test environment, use the site's MPI launcher to run two
local ranks, with one distinct GPU visible to each. Ensure the MPI build
supports CUDA buffers and select its UCX transport before launch.

Each round transfers a 32 KiB allocation, frees it and a lower allocation,
then transfers a 64 KiB replacement. The receiver checks the length and every
byte before the sender can reuse memory. Exit 0 requires correct data and at
least one replacement starting below and overlapping the old range. Check the
reported count out of 30 rounds. Exit 77 indicates correct data but no observed
lower overlap. Allocation order is up to the driver. The count alone cannot
identify the MPI transport or prove that a cache entry was evicted.

## Offline trace analysis

For existing legacy CUDA IPC traces, provide a directory containing one
`ipc-*.log` per process from a single run.

```sh
python3 analyze_trace.py "$TRACE_DIRECTORY"
```

Sample exporter records follow. Handles are opaque hexadecimal identifiers.
Keep raw input logs private.

```text
1 export result=0 address=0x1100 context=a device=0 handle=aa
  exported_range base=0x1100 size=128 buffer_id=1
2 export result=0 address=0x1000 context=a device=0 handle=bb
  exported_range base=0x1000 size=512 buffer_id=2
```

A second process might record the following events.

```text
1 open result=0 address=0x8000 context=b device=1 handle=aa
2 open result=208 address=0x0 context=b device=1 handle=bb
3 close result=0 address=0x8000 context=b device=1 handle=
4 open result=0 address=0x9000 context=b device=1 handle=bb
```

The JSON report correlates each failed open with the next attempt for that
handle within that process, context and device. The example shows a successful
retry with a prior mapping closed in between. Ranges are compared only within
one exporting process, context and device. Unknown or ambiguous attribution
yields `null` for overlap. An observed retry is a correlation, not proof of its
cause. Process numbers follow sorted filenames. The report omits filenames,
handles, caller details and raw addresses.
