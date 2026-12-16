program consumer
  use xc_f03_lib_m
  use xc_f03_funcs_m
  use iso_c_binding
  implicit none
  type(xc_f03_func_t) :: f
  real(c_double) :: rho(3), exc(3), ref
  integer :: i, ierr
  rho = [0.1_c_double, 0.3_c_double, 0.8_c_double]
  call xc_f03_func_init_flags(f, XC_LDA_X, XC_UNPOLARIZED, XC_FLAGS_ON_HOST, ierr)
  if (ierr /= 0) stop 1
  call xc_f03_lda_exc(f, 3_c_size_t, rho(1), exc(1))
  do i=1,3
    ref=-0.75_c_double*(3.0_c_double/acos(-1.0_c_double))**(1.0_c_double/3.0_c_double) &
         *rho(i)**(1.0_c_double/3.0_c_double)
    if (abs(exc(i)-ref)>1e-12_c_double) stop 2
  end do
  call xc_f03_func_end(f)
  print *, 'PASS Fortran Libxc host analytic LDA'
end program consumer
