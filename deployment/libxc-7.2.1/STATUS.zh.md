# Libxc 7.2.1 简化预装包 — 2026-12-15

按主人最新决定：DSPRHBM 仅安装 CPU 版；四个 GPU 实编分区仅安装 CUDA 版；8A100M80 用相对目录软链接复用 M40。GNU/NVHPC Fortran 接口均保留。没有重编库，也没有执行公共安装。

## 安装结构

```text
/opt/devtools/libxc/7.2.1/
├── DSPRHBM/cpu-gnu13/
├── 4V100/cuda-gnu13/
├── 16V100/cuda-gnu13/
├── 8V100V0/cuda-gnu13/
├── 8A100M40/cuda-gnu13/
└── 8A100M80 -> 8A100M40
```

每套包含 include、lib/libxc.so、lib/libxcf03.so、lib/cmake/Libxc、lib/pkgconfig、bin，以及独立的 fortran/nvhpc26.3/include 和 lib。均为共享库；GNU .mod 和 NVHPC .mod 不能混用。CUDA 版同时支持 Host 与 Device 路径，程序须使用相应初始化接口。

两个模块位于 `/opt/modules/modulefiles/devtools/libxc/`：`7.2.1-cpu-auto.lua` 只用于 DSPRHBM；`7.2.1-cuda-auto.lua` 用于 GPU 分区。模块直接按 SLURM_JOB_PARTITION 组成路径，不再做 M80→M40 别名转换，并保留 CPU 型号检查。软链接由安装器创建且为相对路径。模块仍须在匹配的计算分区作业内加载。

## 管理员安装

新版目录：`/org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/minimal-bundle`。
旧 unified-bundle 保留历史证据，请使用新版目录。

```bash
cd /org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/minimal-bundle
bash install-libxc-7.2.1.sh check
bash install-libxc-7.2.1.sh install
```

默认只检查；install 才复制到公共路径。安装器核验 SIF 与文件清单，只提取所选后端，拒绝不同内容的现有目录、模块或软链接；相同安装可重复执行。不修改默认模块，不使用 saiuser01。本次检查时公共 `/opt/devtools/libxc/7.2.1` 尚不存在。安装期间保留清单引用的五个原始 SIF。

## 验收证据

| 分区 | 本次安装 | 原 SIF 构建/恢复 | 既有管理员验收 |
| --- | --- | --- | --- |
| DSPRHBM | CPU | 3650987、3651220 | 3651313、3653705 |
| 4V100 | CUDA | 3651069 → 3653231 | 3653704 |
| 16V100 | CUDA | 3652395 | 3658434 |
| 8A100M40 | CUDA | 3652399 | 3658435 |
| 8V100V0 | CUDA | 3661463 | 3664025 |
| 8A100M80 | 指向 M40 的软链接 | 无独立构建 | 无独立 Libxc 实测 |

原 SIF 的 CPU 上游各 24/24、GPU 的 CUDA 上游各 20/20 通过，overlay/SIF/原生导出已验收。原 GPU SIF 内的 CPU 库保留为历史对照，但新版不导出它。新版所选文件逐项匹配原验收清单；五个分区均已实际导出到 `private-minimal`，重复安装检查通过。

新增作业 **3665063** 在 **8a100m40n01** 成功退出 0:0，用时 **11 秒**。它检查 GPU 分区不存在 cpu-gnu13、DSPRHBM 不存在 cuda-gnu13、M80 是相对软链接、M40/M80 路径指向同一文件；实际 Lmod 对 M40 和模拟 M80 分区名均加载/卸载正确。CPU 模块在 GPU 分区被拒绝是预期负向测试，日志中的该错误不是验收失败。

同一 M40 作业通过 M80 目录软链接运行实际 C/C++、GNU/NVHPC Fortran 和 GPU 消费程序，CUDA Host、Device 的 common 404 数组均通过；最大容差占比分别为 0.00018110、0.04869028（失败阈值为 1）。CPU 数值参考来自旧已验收私有目录，仅用于测试，不是新版 GPU 安装的依赖。该作业不是物理 M80 节点实测。M80 既有硬件记录 3618932 与 M40 构建同为 Threadripper PRO 5975WX；CPU 型号保护继续生效。

14 项 Python 专项测试、10 个 Lua 模块场景通过；代码 39ea74cf7f32566d9edbf868d1ffb83f222455ca 的两项云端 CI 49519474126、49519474250 成功。冻结配方为 r12-minimal，云端分支 Stardust0831/libxc-7.2.1-sif，目录 deployment/libxc-7.2.1；作者和提交者归属 Jiacheng Xu / Stardust0831 已核。

## 编译使用与范围

Libxc 7.2.1 官方源码提交 f5607cc42224b6bfcba61c04d938f4fbee918cc9，源码包 SHA256 fc85672f1bc617152075732e64590fc5120526d726a4aa9b6b8489a341783455。GCC/GFortran 13.3、CUDA 12.4.1、NVHPC 26.3；MAXORDER=4，SM70/SM80；原生 -march=native、无 fast-math、关闭浮点收缩。DSPRHBM/4V100/8V100V0 使用 AVX-512，16V100/M40 使用 AVX2。

ABACUS beta15 可链接同一 CUDA 库，通过 ENABLE_LIBXC_CUDA 选择 XC 的 Host/Device 路径。当前 CP2K 开发版支持 CUDA Libxc；接入时显式设置相关开关并调整旧版依赖选择配方。CMake 导出的 Fortran 目标默认指向 GNU 接口；使用 nvfortran 编译 CP2K 仍需接入独立 NVHPC 配置，不能仅加载模块就混用 GNU .mod。

这是 Libxc 安装与消费者验收，不是 ABACUS/CP2K 整程序端到端验收。常用泛函包含 LDA/PBE/HSE06/LC-wPBE/SCAN/TPSS，共 12 泛函、两种自旋、404 数组；HSE06 不包含完整精确交换。OFR2 人工边界高阶导数仅保留诊断，不阻塞预装，未修改上游泛函或放宽容差。历史失败、恢复和原交付记录保留在原 runs、unified-bundle 和 CONTINUE.md。
