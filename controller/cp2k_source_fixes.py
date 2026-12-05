#!/usr/bin/env python3
"""Apply guarded CP2K source repairs and record the exact changed bytes."""
import hashlib
import json
from pathlib import Path
import re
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
    text = before.decode()
    context = 'static cp_fm_cusolver_context *get_context('
    shared = context in text
    routines = (context,) if shared else (
        'void cp_fm_diag_cusolver(', 'void cp_fm_diag_cusolver_sygvd(', 'void cp_cfm_diag_cusolver_hegvd(',
    )
    comm = 'ctx->comm' if shared else 'comm'
    broadcast = NCCL_BROADCAST.replace('comm);', comm + ');')
    progress = NCCL_PROGRESS.replace('comm);', comm + ');')
    target = '&ctx->nccl_comm' if shared else '&nccl_comm'
    setup = '' if shared else '\n  ncclComm_t nccl_comm;\n'
    # Count the identifier independently of its wrapper and formatting. Any
    # unaccounted use must be reviewed before any of the sites are edited.
    sites = len(re.findall(r'\bncclCommInitRank\b', text))
    if sites != len(routines):
        raise ValueError('unrecognized CP2K NCCL bootstrap ' + digest)
    barrier = f'  MPI_Barrier({comm});\n'
    init = re.compile(re.escape(setup) + r'  NCCL_CHECK\s*\(\s*ncclCommInitRank\s*\(\s*'
                      + re.escape(target) + r',\s*nranks,\s*nccl_id,\s*rank\s*\)\s*\);\n#else\b')
    comm_setup = 'MPI_Comm_dup(comm, &ctx->comm);' if shared else 'MPI_Comm comm = MPI_Comm_f2c(fortran_comm);'
    rank_size = f'  MPI_Comm_rank({comm}, &rank);\n  MPI_Comm_size({comm}, &nranks);'
    insertions = []
    for routine in routines:
        body = re.search('^' + re.escape(routine) + r'[^;{]*\{.*?^\}', text, re.M | re.S)
        if not body:
            raise ValueError('unrecognized CP2K NCCL routine ' + digest)
        before_bcast, found, rest = body.group().partition(broadcast)
        setup_code, ranks, branch = before_bcast.partition(rank_size)
        if (not found or not ranks or '\n  ' + comm_setup + '\n' not in setup_code
                or not branch.rpartition('\n#')[2].startswith('if defined(__CUSOLVERMP_NCCL)\n')
                or re.search(r'\bMPI_Barrier\s*\(', before_bcast)):
            raise ValueError('unrecognized CP2K communicator setup ' + digest)
        # Accept either our barrier or an equivalent upstream barrier at this site.
        if init.match(rest):
            insertions.append(body.start() + len(before_bcast) + len(broadcast))
        elif not any(rest.startswith(prefix) and init.match(rest[len(prefix):]) for prefix in (progress, barrier)):
            raise ValueError('unrecognized CP2K NCCL bootstrap ' + digest)
    for offset in sorted(insertions, reverse=True):
        text = text[:offset] + progress + text[offset:]
    applied = bool(insertions)
    after = text.encode()
    if applied:
        path.write_bytes(after)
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
