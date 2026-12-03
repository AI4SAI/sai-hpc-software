# Libxc GPU default regression fixtures

`cp2k_libxc_gpu_3d5d2e53.cmake.gz` contains the unmodified root CMakeLists.txt
from CP2K `3d5d2e53f790f2bb141e53f5828b042784dd6017`. Uncompressed SHA256:
`33d2f8dcf5e86b367a5aa680bd25d2982423d3adba4b89afe04ef20bc8b2b1e3`.

`libxc_7_1_2_cuda_config.cmake` is the actual package export from the accepted
SAI 16V100 auxiliary cache used by the current CP2K image. SHA256:
`4018fb2ecc2937987dacdec26c06172e25c627edd2dfffed507b89c89e55ca0c`.
Cache key: `0bc82cb837696ca85eca8a5cbdfc4640d6878094ad4978dfec5ccdd47bc6fd67`.
It exports CUDA=ON and HIP empty. Its recorded Libxc library SHA256
`8b058723364bc76b7c6b9aed7a17304cf990934c9f4a18dc2e69e733c6109466`
was independently matched to the old successful and both new delivered SIFs.

The tests execute an isolated CMake project with no languages enabled, a
placeholder imported target, this exact package export, and the relevant
conditional block extracted from the real CP2K source before/after repair.
The CPU-library negative case explicitly substitutes OFF capability values;
it is a synthetic negative case, not a claim about the delivered library.
