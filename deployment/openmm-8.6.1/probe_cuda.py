#!/usr/bin/env python3
"""Check NVRTC PTX/driver compatibility by executing an allocated-device kernel."""
import ctypes as c
import json
import os
from pathlib import Path
import sys


def check(code):
    if code != 0:
        raise RuntimeError('CUDA/NVRTC operation failed with status ' + str(code))


def main():
    toolkit = Path(sys.argv[1])
    nvrtc = c.CDLL(str(toolkit / 'lib64/libnvrtc.so'))
    driver = c.CDLL('libcuda.so.1')
    major, minor, api = c.c_int(), c.c_int(), c.c_int()
    check(nvrtc.nvrtcVersion(c.byref(major), c.byref(minor)))
    check(driver.cuDriverGetVersion(c.byref(api)))
    program = c.c_void_p()
    source = b'extern "C" __global__ void check_openmm_cuda(double* result) { result[threadIdx.x] = 2.0 * (threadIdx.x + 1); }'
    check(nvrtc.nvrtcCreateProgram(c.byref(program), source, b'probe.cu', 0, None, None))
    options = (c.c_char_p * 1)(b'--gpu-architecture=compute_70')
    check(nvrtc.nvrtcCompileProgram(program, 1, options))
    length = c.c_size_t()
    check(nvrtc.nvrtcGetPTXSize(program, c.byref(length)))
    ptx = c.create_string_buffer(length.value)
    check(nvrtc.nvrtcGetPTX(program, ptx))
    check(nvrtc.nvrtcDestroyProgram(c.byref(program)))
    check(driver.cuInit(0))
    device = c.c_int()
    check(driver.cuDeviceGet(c.byref(device), 0))
    context = c.c_void_p()
    check(driver.cuCtxCreate_v2(c.byref(context), 0, device))
    module = c.c_void_p()
    check(driver.cuModuleLoadDataEx(c.byref(module), ptx, 0, None, None))
    function = c.c_void_p()
    check(driver.cuModuleGetFunction(c.byref(function), module, b'check_openmm_cuda'))
    pointer = c.c_uint64()
    check(driver.cuMemAlloc_v2(c.byref(pointer), c.c_size_t(8 * 8)))
    arguments = (c.c_void_p * 1)(c.cast(c.byref(pointer), c.c_void_p))
    check(driver.cuLaunchKernel(function, 1, 1, 1, 8, 1, 1, 0, None, arguments, None))
    check(driver.cuCtxSynchronize())
    result = (c.c_double * 8)()
    check(driver.cuMemcpyDtoH_v2(result, pointer, c.c_size_t(8 * 8)))
    if list(result) != [float(2 * (i + 1)) for i in range(8)]:
        raise RuntimeError('CUDA kernel result differs')
    check(driver.cuMemFree_v2(pointer))
    check(driver.cuModuleUnload(module))
    check(driver.cuCtxDestroy_v2(context))
    Path(sys.argv[2]).write_text(json.dumps(dict(accepted=True, toolkit=str(toolkit),
        nvrtc_version=[major.value, minor.value], driver_api_version=api.value,
        cuda_visible_devices=os.environ.get('CUDA_VISIBLE_DEVICES'), ptx_header=ptx.value[:200].decode(),
        result=list(result)), indent=2) + '\n')


if __name__ == '__main__':
    main()
