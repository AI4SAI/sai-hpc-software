# 修订版正在验收

主人要求 DSPRHBM 只装 CPU、GPU 分区只装 CUDA，并以 M80 -> M40 相对目录软链接替代 module 别名映射。原二进制不变；新版私有安装尚待验收。以下保留上一版已验收交付记录。

# Libxc 7.2.1 预装交付验收 — 2026-12-15

已完成五个分区的实际构建、SIF/原生导出和管理员私有安装验收。8A100M80 按主人决定复用 8A100M40 产物，没有独立的 Libxc 构建或科学测试。本任务未写公共安装、未使用 saiuser01。

## 交付与安装

SAI 统一目录：
`/org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/unified-bundle`

目录内包含 `release.json`、`export.py`、`install-libxc-7.2.1.sh`、双语报告、配方说明、原始验收证据及 `SHA256SUMS`；清单引用项目 runs 目录中的五个不可变 SIF，安装时须保留这些镜像。

管理员在 SAI 执行：
```bash
cd /org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/unified-bundle
bash install-libxc-7.2.1.sh check
bash install-libxc-7.2.1.sh install
```
脚本默认只检查，只有 `install` 才写公共路径。它核验清单、镜像及导出文件，拒绝覆盖不同内容的现有安装或模块，不改变默认版本。

最终库路径：`/opt/devtools/libxc/7.2.1/<实编分区>/{cpu,cuda}-gnu13`。
模块路径：`/opt/modules/modulefiles/devtools/libxc/7.2.1-{cpu,cuda}-auto.lua`。
模块按 `SLURM_JOB_PARTITION` 选择库，并检查实际 CPU 型号；M80 指向 M40 路径。
```bash
module use /opt/modules/modulefiles/devtools
module load libxc/7.2.1-cpu-auto
# 明确支持 Libxc 主机/设备初始化的程序可改用：
# module load libxc/7.2.1-cuda-auto
```
GNU Fortran 使用普通 include/lib；NVHPC 26.3 使用 `LIBXC_NVFORTRAN_ROOT` 下独立的 include/lib。两种编译器的 `.mod` 不可混用。CUDA 版须由程序明确选择 `XC_FLAGS_ON_HOST` 或 `XC_FLAGS_ON_DEVICE`，不能仅凭链接 CUDA 库认为程序已使用 GPU。

## 分区验收

| 分区 | 原生 CPU 目标 | 上游 CPU/CUDA 测试 | 构建/恢复作业 | 管理员私有验收 |
| --- | --- | --- | --- | --- |
| DSPRHBM | sapphirerapids，AVX-512 | 24/24；无 CUDA | 3650987、3651220 | 3651313、3653705 |
| 4V100 | znver4，AVX-512 | 24/24、20/20 | 3651069 → 3653231 | 3653704 |
| 16V100 | znver3，AVX2 | 24/24、20/20 | 3652395 | 3658434 |
| 8A100M40 | znver3，AVX2 | 24/24、20/20 | 3652399 | 3658435 |
| 8V100V0 | skylake-avx512，AVX-512 | 24/24、20/20 | 3661463 | 3664025 |
| 8A100M80 | 复用 M40 | 无独立 Libxc 测试 | 无独立构建 | 模块映射复用；无独立实测 |

五个实编分区均在计算节点原生优化，构建在 SIF overlay 的最终路径完成，随后校验不可变 SIF 及导出产物。表中管理员作业均成功退出；最终私有目录为同级 `private-unified`，各分区导出文件与已验收清单逐项一致。前四个分区继承相同镜像和文件清单的既有管理员证据；新 8V100V0 在最终统一私有目录重验，并验证相同安装重复执行及模块加载/卸载。

3661463 使用 2 GPU 对应的 12 核、92 GiB，以六路编译在 59 分 16 秒内完成整个构建与三路验收；MaxRSS 32,438,952 KiB（约 30.94 GiB）。这不是严格配对的编译性能基准。8V SIF SHA256：`2b7cbc3f15da140759f48f932d8920c279e340f92f39981b3af48d85f41f3529`。

M80 硬件依据为历史 GPU4PySCF 作业 3618932 的原始 lscpu 日志：8a100m80n01 与 M40 构建节点同为 AMD Ryzen Threadripper PRO 5975WX 32-Cores，支持 AVX2。该记录仅证明硬件背景，不能替代 M80 的 Libxc 数值实测。清单以 `partition_aliases` 单列复用；模块保留严格 CPU 型号检查。GCC 13 将 4V100 的实际 9950X3D 识别为 znver4；编译器标签不等同于物理 CPU 代际。

## 接口、数值与适用范围

- GCC/GFortran 13.3.0、CUDA 12.4.1、NVHPC 26.3；共享 CPU/CUDA 库，MAXORDER=4；CUDA 内含 SM70 和 SM80 原生设备代码。
- C/C++、GNU 和独立 NVHPC Fortran 的实际程序通过；GPU 分区包含真实设备分配、复制和 Libxc 设备调用，CPU/CUDA CMake 消费者分别 3/3、5/5。
- LDA、PBE、HSE06、LC-wPBE、SCAN、TPSS 的 common 套件共 12 泛函、两种自旋模式、404 数组通过，按泛函能力验证导数，容差未放宽。GPU device 相对容差占用最大约 0.04870，低于判定失败的 1；8V 为 0.03104。
- HSE06 仅验证 Libxc 的贡献，不包含完整精确交换，也不代表 ABACUS beta15 或 CP2K 端到端验收；跨节点、任意泛函和其他 Fortran 编译器未覆盖。

## 来源、云端配方与保留记录

官方 7.2.1 源码提交 `f5607cc42224b6bfcba61c04d938f4fbee918cc9`；源码包 SHA256 `fc85672f1bc617152075732e64590fc5120526d726a4aa9b6b8489a341783455`。使用 `-O3 -march=native -mtune=native`，不启用 fast-math，关闭浮点收缩；未修改上游泛函。

可复用配方在 AI4SAI/sai-hpc-software 的 `Stardust0831/libxc-7.2.1-sif` 分支、`deployment/libxc-7.2.1`。构建快照 r10 对应 81b6d6b，含 M80 映射的交付快照 r11 对应 8ac8768。13 项专项 Python 测试及 12 个 Lua 模块模拟场景通过；8ac8768 两项云端 CI 49501826277、49501826195 成功。提交作者和提交者已核对 Jiacheng Xu / Stardust0831。

保留 OFR2 人工低密度、零梯度高阶导数诊断；CPU/GPU 均可偏离上游高精度参考，按主人决定不阻塞预装，不更改上游泛函。旧 8V 作业 3652418 超时，3658688 因损坏 overlay 挂载失败；只读 fsck 日志保留，没有复用该缓存。最终演练 3663780 在 n14 无验收输出且诊断步骤遇到 Slurm 启动错误，取消后由 3664025 重验。其他历史接口、内存及只读容器失败和恢复记录保留在 CONTINUE.md 与原项目运行目录。
