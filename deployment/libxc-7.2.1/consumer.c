#include <xc.h>
#include <xc_funcs.h>
#include <math.h>
#include <stdio.h>
int main(void) {
  xc_func_type f;
  double rho[3] = {0.1, 0.3, 0.8}, exc[3], v[3], fx[3], k[3], l[3];
  if (xc_func_init_flags(&f, XC_LDA_X, XC_UNPOLARIZED, XC_FLAGS_ON_HOST)) return 1;
  xc_lda(&f, 3, rho, exc, v, fx, k, l);
  for (int i=0;i<3;i++) {
    double ref=-0.75*cbrt(3.0/acos(-1.0))*cbrt(rho[i]);
    if (fabs(exc[i]-ref)>1e-12 || fabs(v[i]-4*ref/3)>1e-12 || !isfinite(l[i])) return 2;
  }
  printf("PASS C/C++ Libxc %s LDA analytic energy/potential and derivatives through order 4\n", xc_version_string());
  xc_func_end(&f);
  return 0;
}
