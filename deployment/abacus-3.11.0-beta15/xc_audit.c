#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <cuda_runtime_api.h>
#include <xc.h>

/* Test-only interposition: forward every call unchanged and count actual
 * host/device density pointers. This library is never installed with ABACUS. */
static unsigned long host_calls = 0;
static unsigned long device_calls = 0;
static unsigned long device_points = 0;
static const char *library_path = NULL;

static void record_call(const double *rho, size_t points, void *symbol)
{
    struct cudaPointerAttributes attributes = {0};
    cudaError_t status = cudaPointerGetAttributes(&attributes, rho);
    if (status == cudaSuccess && attributes.type == cudaMemoryTypeDevice) {
        ++device_calls;
        device_points += points;
    } else {
        ++host_calls;
        if (status != cudaSuccess) (void)cudaGetLastError();
    }
    if (library_path == NULL) {
        Dl_info info;
        if (dladdr(symbol, &info) && info.dli_fname) library_path = info.dli_fname;
    }
}

void xc_lda_exc_vxc(const xc_func_type *p, size_t n, const double *rho,
                    double *exc, double *vrho)
{
    typedef void (*function_type)(const xc_func_type *, size_t, const double *, double *, double *);
    function_type real_function = (function_type)dlsym(RTLD_NEXT, "xc_lda_exc_vxc");
    if (real_function == NULL) abort();
    record_call(rho, n, (void *)real_function);
    real_function(p, n, rho, exc, vrho);
}

void xc_gga_exc_vxc(const xc_func_type *p, size_t n, const double *rho,
                    const double *sigma, double *exc, double *vrho, double *vsigma)
{
    typedef void (*function_type)(const xc_func_type *, size_t, const double *, const double *,
                                  double *, double *, double *);
    function_type real_function = (function_type)dlsym(RTLD_NEXT, "xc_gga_exc_vxc");
    if (real_function == NULL) abort();
    record_call(rho, n, (void *)real_function);
    real_function(p, n, rho, sigma, exc, vrho, vsigma);
}

__attribute__((destructor)) static void report(void)
{
    fprintf(stderr, "LIBXC_AUDIT host_calls=%lu device_calls=%lu device_points=%lu library=%s\n",
            host_calls, device_calls, device_points, library_path ? library_path : "none");
}
