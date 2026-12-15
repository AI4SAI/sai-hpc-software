# 基于公共 Libxc 7.2.1 的 ABACUS beta15

源码固定为 `deepmodeling/abacus-develop` 的 `v3.11.0-beta15`，提交
`e592db8e9651bd2eb69a571c3cc9728418f03267`。

保留 SAI 原有 ABACUS 构建和科学验收流程，使用当前公共 Libxc 7.2.1，
不修改它的安装布局。DSPRHBM 链接 `cpu-gnu13`；V100 分区分别链接自己的
`cuda-gnu13`，开启 `ENABLE_LIBXC_CUDA=ON`。检查并记录 CMake 发现路径、
动态库实际加载路径、模块和 Libxc 动态库哈希。沿用现有 SAI MPI、
CUDA 12.9.1、ELPA 和可选功能配置。

构建在私有 SIF overlay 内、最终带版本的应用路径下执行。本任务不写公共
应用或模块目录；科学验收及原生验收通过后才生成管理员安装包。

使用冻结的仓库副本，提交方法如下（控制器负责申请实际构建节点）：

```bash
export SAI_SOFTWARE_ROOT=/org/org-open-sai/proj-sai-hpc-software
python3 controller/software_controller.py submit abacus UNIQUE_RUN_ID \
  e592db8e9651bd2eb69a571c3cc9728418f03267 v3.11.0-beta15 4v100-avx512 \
  --track release --source-ref v3.11.0-beta15 --jobs 6 --minutes 240 --overlay-mb 32768
```

提交中断后先核对 `job.id` 与队列，禁止重复提交。当前候选覆盖 DSPRHBM、
4V100、16V100 和 8V100V0。现有 ABACUS ELPA 模块未支持 A100，不能仅凭
Libxc 已安装就认定 ABACUS 在 A100 上通过验收。

验收须包含原有 PW、HSE、DeePKS、分布式 GPU 检查，以及同一程序的
`device_xc cpu/gpu` 对照，显式使用 Libxc 泛函并记录设备指针调用。
单设 `device gpu` 不会开启 Libxc GPU 计算。beta15 的 `device_xc` 默认
为 `cpu`；GPU 选项覆盖 LDA/GGA 势及 HSE 半局域部分，meta-GGA、响应核
及独立力/应力计算仍走 CPU。Libxc OFR2 边界诊断不阻塞本次预装。

状态（2026-12-15）：DSPRHBM、4V100、8V100V0 编译和原生导出回读通过；
4V100、8V100V0 的 PBE、LDA、HSE 主机/设备对照通过。DSPRHBM、4V100
原有科学验收通过；8V100V0 多节点恢复和排队中的 16V100 构建尚未完成。

`install.sh`、`install.py`、`3.11.0-beta15-auto` 是管理员安装包模板。
11 项安装完整性检查已通过，但尚未生成通过验收的四分区 `release.json`
和 `runtime-plan.json`，私有安装演练也待完成。仅有这些脚本还不能安装；
缺少固定的清单、科学证明及镜像时脚本会拒绝执行。脚本不覆盖已有的不同文件。
最终模块先加载 Libxc，再加载 CUDA 12.9.1，避免 Libxc 的 CUDA 12.4
运行库路径优先于应用所需的新版 CUDA 运行库。
