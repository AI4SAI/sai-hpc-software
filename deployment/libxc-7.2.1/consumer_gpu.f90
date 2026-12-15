program gpu_consumer
  use xc_f03_lib_m
  use xc_f03_funcs_m
  use iso_c_binding
  implicit none
  interface
    integer(c_int) function cudaMalloc(ptr, n) bind(C, name='cudaMalloc')
      import :: c_ptr, c_size_t, c_int
      type(c_ptr) :: ptr
      integer(c_size_t), value :: n
    end function
    integer(c_int) function cudaMemcpy(dst, src, n, kind) bind(C, name='cudaMemcpy')
      import :: c_ptr, c_size_t, c_int
      type(c_ptr), value :: dst, src
      integer(c_size_t), value :: n
      integer(c_int), value :: kind
    end function
    integer(c_int) function cudaFree(ptr) bind(C, name='cudaFree')
      import :: c_ptr, c_int
      type(c_ptr), value :: ptr
    end function
  end interface
  type(xc_f03_func_t) :: f
  type(c_ptr) :: p_rho, p_exc
  real(c_double), target :: rho(3), exc(3)
  real(c_double), pointer, contiguous :: d_rho(:), d_exc(:)
  real(c_double) :: ref
  integer(c_int) :: rc
  integer :: i, ierr
  rho = [0.1_c_double, 0.3_c_double, 0.8_c_double]
  rc=cudaMalloc(p_rho, c_sizeof(rho))
  if (rc /= 0) stop 1
  rc=cudaMalloc(p_exc, c_sizeof(exc))
  if (rc /= 0) stop 2
  rc=cudaMemcpy(p_rho, c_loc(rho), c_sizeof(rho), 1_c_int)
  if (rc /= 0) stop 3
  call c_f_pointer(p_rho, d_rho, [3])
  call c_f_pointer(p_exc, d_exc, [3])
  call xc_f03_func_init_flags(f, XC_LDA_X, XC_UNPOLARIZED, XC_FLAGS_ON_DEVICE, ierr)
  if (ierr /= 0) stop 4
  call xc_f03_lda_exc(f, 3_c_size_t, d_rho, d_exc)
  rc=cudaMemcpy(c_loc(exc), p_exc, c_sizeof(exc), 2_c_int)
  if (rc /= 0) stop 5
  do i=1,3
    ref=-0.75_c_double*(3.0_c_double/acos(-1.0_c_double))**(1.0_c_double/3.0_c_double) &
         *rho(i)**(1.0_c_double/3.0_c_double)
    if (abs(exc(i)-ref)>1e-12_c_double) stop 6
  end do
  call xc_f03_func_end(f)
  rc=cudaFree(p_rho)
  if (rc /= 0) stop 7
  rc=cudaFree(p_exc)
  if (rc /= 0) stop 8
  print *, 'PASS Fortran Libxc GPU analytic LDA (device allocation and copies checked)'
end program gpu_consumer
