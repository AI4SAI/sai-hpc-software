#include <xc.h>
#include <xc_funcs.h>
#include <cuda_runtime_api.h>
#include <math.h>
#include <stdio.h>

#define CUDA_OK(call) do { cudaError_t status = (call); if (status != cudaSuccess) { \
  fprintf(stderr, "%s: %s\n", #call, cudaGetErrorString(status)); return 3; } } while (0)

int main(void) {
  const double rho[3] = {0.1, 0.3, 0.8};
  double result[5][3];
  double *device = NULL;
  xc_func_type functional;
  CUDA_OK(cudaMalloc((void **)&device, 18*sizeof(double)));
  CUDA_OK(cudaMemcpy(device, rho, sizeof(rho), cudaMemcpyHostToDevice));
  if (xc_func_init_flags(&functional, XC_LDA_X, XC_UNPOLARIZED, XC_FLAGS_ON_DEVICE)) return 1;
  xc_lda(&functional, 3, device, device+3, device+6, device+9, device+12, device+15);
  CUDA_OK(cudaGetLastError());
  CUDA_OK(cudaDeviceSynchronize());
  CUDA_OK(cudaMemcpy(result, device+3, sizeof(result), cudaMemcpyDeviceToHost));
  for (int i=0; i<3; ++i) {
    const double energy = -0.75*cbrt(3.0/acos(-1.0))*cbrt(rho[i]);
    const double reference[5] = {energy, 4*energy/3, 4*energy/(9*rho[i]),
      -8*energy/(27*rho[i]*rho[i]), 40*energy/(81*rho[i]*rho[i]*rho[i])};
    for (int order=0; order<5; ++order) {
      if (!isfinite(result[order][i]) || fabs(result[order][i]-reference[order]) > 1e-11*(1+fabs(reference[order]))) {
        fprintf(stderr, "GPU LDA mismatch: order %d point %d actual %.17g reference %.17g\n",
                order, i, result[order][i], reference[order]);
        return 2;
      }
    }
  }
  xc_func_end(&functional);
  CUDA_OK(cudaFree(device));
  printf("PASS C/C++ device Libxc %s LDA analytic derivatives through order 4\n", xc_version_string());
  return 0;
}
