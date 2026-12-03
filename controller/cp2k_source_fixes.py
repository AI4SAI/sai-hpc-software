#!/usr/bin/env python3
"""Apply guarded CP2K source repairs and record the exact changed bytes."""
import hashlib
import json
from pathlib import Path
import sys

UPSTREAM = 'https://github.com/cp2k/cp2k/pull/6261'
COMMIT = '8d7e2e4a022e56b628f89b206a0b2877c498fac2'
DECLARATION = '                                                  nblk, neig, io_unit, &\n                                                  success\n'
ANCHOR = '      END SELECT\n\n      IF (.NOT. elpa_one_stage) THEN\n'
SETUP = '''      ! Finalize GPU setup when a GPU kernel is used. Ensure ELPA does not flood output with
      ! debug messages by temporarily turning debug off
      CALL elpa_obj%get("debug", debug_value, success)
      CPASSERT(success == ELPA_OK)

      CALL elpa_obj%set("debug", 0, success)
      CPASSERT(success == ELPA_OK)

      success = elpa_obj%setup_gpu()
      CPASSERT(success == ELPA_OK)

      CALL elpa_obj%set("debug", debug_value, success)
      CPASSERT(success == ELPA_OK)

'''

# v2026.2 initializes NCCL separately in three solver routines. Upstream #6465
# (ca8d286b8450cd59e3d8e31029a498985a473c46) shares one initialization in
# get_context(), using ctx->comm. Keep both reviewed layouts and exact hashes;
# further upstream changes still require review before modifying the source.
NCCL_SOURCE_SHA256 = '379cda72ac8c18e18f30ffd019b37ae0e8216572c40f5e6ad2fbceb6decd4ad8'
NCCL_REPAIRED_SHA256 = 'eb22082437dbee127fedd77a8f7e2f7cb05444b507b2a4be29843cc1fa9ceff3'
NCCL_CONTEXT_SOURCE_SHA256 = '9f68fe666f1f1c9da411c8bd6dd7810dd8572c39c486efbe4afb4a3c15e14b31'
NCCL_CONTEXT_REPAIRED_SHA256 = '6fa681c45d5dce92eeb33a7047a851d5bcc5146133e4e50d48804a30f1fa7b40'
# #6611 replaces assertions without changing NCCL initialization. #6701
# changes complex generalized input uploads, also leaving get_context intact.
# Both still need MPI progress on the duplicated context communicator between
# the unique-ID broadcast and blocking ncclCommInitRank. Cached contexts return
# before this site; the CAL branch and solver/upload routines remain unchanged.
NCCL_ASSERT_SOURCE_SHA256 = '8953ed28c2dc261c00e55e8d5a51ff9dc26050de28934ae54fc7f102a1386c23'
NCCL_ASSERT_REPAIRED_SHA256 = '8dd2ad5635cdbc4069b499c2fdc69e71eb7e8a012441345104bdedb2deccfaaf'
NCCL_UPLOAD_SOURCE_SHA256 = 'a183434c133d66ac29632e24463af26cbbb40961d008c6480311a36c95a73980'
NCCL_UPLOAD_REPAIRED_SHA256 = 'c4825a9a3e81b68b821d141efbf9b61740e94e1136ed019ef3bd61dbd4721996'
NCCL_BROADCAST = '  MPI_Bcast(&nccl_id, sizeof(nccl_id), MPI_BYTE, 0, comm);\n'
NCCL_PROGRESS = '''  // Drain outstanding MPI traffic before entering blocking NCCL bootstrap.
  // ScaLAPACK peers can still require MPI progress after this rank returns.
  MPI_Barrier(comm);
'''


# #6569 correctly guards Libxc GPU support with package capabilities, but
# option() interprets its quoted "ON OR " default as one false Boolean value.
# Repair only the reviewed declaration, retaining the package/accelerator
# guards and explicit user choices. Record the source edit in every image.
LIBXC_GPU_DEFAULT = '"${Libxc_ENABLE_CUDA} OR ${Libxc_ENABLE_HIP}"'
LIBXC_GPU_BLOCK = r'''  if(Libxc_ENABLE_CUDA OR Libxc_ENABLE_HIP)
    cmake_dependent_option(
      CP2K_ENABLE_LIBXC_GPU "Enable the GPU backend of libxc."
      "${Libxc_ENABLE_CUDA} OR ${Libxc_ENABLE_HIP}"
      "CP2K_USE_ACCEL MATCHES \"CUDA|HIP\"" OFF)
  endif()
'''


def fix_libxc_gpu_default(source, metadata):
    path = Path(source) / 'CMakeLists.txt'
    before = path.read_bytes()
    text = before.decode()
    applied = LIBXC_GPU_DEFAULT in text
    if applied:
        if text.count(LIBXC_GPU_DEFAULT) != 1 or text.count(LIBXC_GPU_BLOCK) != 1:
            raise ValueError('unrecognized CP2K Libxc GPU default; review package capability guards')
        text = text.replace(LIBXC_GPU_BLOCK,
                            LIBXC_GPU_BLOCK.replace(LIBXC_GPU_DEFAULT, 'ON'))
        path.write_bytes(text.encode())
    record = dict(applied=applied, source_file='CMakeLists.txt',
                  upstream='https://github.com/cp2k/cp2k/pull/6569',
                  before_sha256=hashlib.sha256(before).hexdigest(),
                  after_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                  repair='Boolean ON default inside the existing Libxc GPU capability guard')
    metadata = Path(metadata)
    metadata.mkdir(parents=True, exist_ok=True)
    (metadata / 'libxc-gpu-default-fix.json').write_text(json.dumps(record, sort_keys=True) + '\n')
    return record


def fix_nccl_progress(source, metadata):
    path = Path(source) / 'src/fm/cp_fm_cusolver.c'
    before = path.read_bytes()
    digest = hashlib.sha256(before).hexdigest()
    layouts = (
        (NCCL_SOURCE_SHA256, NCCL_REPAIRED_SHA256, 'comm', 3),
        (NCCL_CONTEXT_SOURCE_SHA256, NCCL_CONTEXT_REPAIRED_SHA256, 'ctx->comm', 1),
        (NCCL_ASSERT_SOURCE_SHA256, NCCL_ASSERT_REPAIRED_SHA256, 'ctx->comm', 1),
        (NCCL_UPLOAD_SOURCE_SHA256, NCCL_UPLOAD_REPAIRED_SHA256, 'ctx->comm', 1),
    )
    for source_digest, repaired_digest, communicator, sites in layouts:
        if digest not in (source_digest, repaired_digest):
            continue
        applied = digest == source_digest
        after = before
        if applied:
            broadcast = NCCL_BROADCAST.replace('comm);', communicator + ');')
            progress = NCCL_PROGRESS.replace('comm);', communicator + ');')
            text = before.decode()
            if text.count(broadcast) != sites:
                raise ValueError('unrecognized CP2K NCCL bootstrap sites')
            after = text.replace(broadcast, broadcast + progress).encode()
            if hashlib.sha256(after).hexdigest() != repaired_digest:
                raise ValueError('CP2K NCCL progress repair differs from reviewed bytes')
            path.write_bytes(after)
        break
    else:
        raise ValueError('unrecognized CP2K cuSOLVER source SHA-256 ' + digest +
                         '; review MPI progress repair')
    record = dict(applied=applied, source_file='src/fm/cp_fm_cusolver.c',
                  before_sha256=digest, after_sha256=hashlib.sha256(after).hexdigest(),
                  bootstrap_sites=sites, repair='MPI progress barrier before blocking NCCL bootstrap')
    metadata = Path(metadata)
    metadata.mkdir(parents=True, exist_ok=True)
    (metadata / 'nccl-mpi-progress-fix.json').write_text(json.dumps(record, sort_keys=True) + '\n')
    return record


def fix(source, metadata):
    path = Path(source) / 'src/fm/cp_fm_elpa.F'
    before = path.read_bytes()
    text = before.decode()
    if 'elpa_obj%setup_gpu()' in text:
        applied = False
    else:
        if text.count(DECLARATION) != 1 or text.count(ANCHOR) != 1:
            raise ValueError('unrecognized CP2K ELPA setup; review upstream repair')
        text = text.replace(DECLARATION, DECLARATION.replace('success\n', 'success, debug_value\n'))
        text = text.replace(ANCHOR, '      END SELECT\n\n' + SETUP + '      IF (.NOT. elpa_one_stage) THEN\n')
        path.write_text(text)
        applied = True
    record = dict(upstream=UPSTREAM, upstream_commit=COMMIT, applied=applied,
                  source_file='src/fm/cp_fm_elpa.F',
                  before_sha256=hashlib.sha256(before).hexdigest(),
                  after_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    metadata = Path(metadata)
    metadata.mkdir(parents=True, exist_ok=True)
    (metadata / 'elpa-gpu-setup-fix.json').write_text(json.dumps(record, sort_keys=True) + '\n')
    return record


if __name__ == '__main__':
    print(json.dumps(fix(*sys.argv[1:])))
    print(json.dumps(fix_nccl_progress(*sys.argv[1:])))
    print(json.dumps(fix_libxc_gpu_default(*sys.argv[1:])))
