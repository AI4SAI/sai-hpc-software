# Libxc 7.2.1 验收进度 — 北京时间 2026-12-15 15:53

DSPRHBM CPU 与 4V100、16V100、8A100M40 的 CPU/CUDA 已完成 SIF、原生导出及管理员私有安装验收，可交付这四个分区。其余分区仍在编译或排队，尚未公共安装。OFR2 人工边界诊断不阻塞预装。

## 验收范围

检查构建、未改断言的上游测试、C/C++、GNU 13.3 与 NVHPC 26.3 Fortran、真实 GPU 调用，以及 LDA/PBE/HSE06/LC-wPBE/SCAN/TPSS。common 套件覆盖 12 个泛函、两种自旋模式、404 个数组，保留原容差和可用导数阶数。HSE06 仅检查 Libxc 贡献，不代表完整精确交换或 ABACUS/CP2K 端到端验收。

OFR2 低密度、零梯度高阶导数问题保留为上游数值诊断；未修改或删除泛函、未放宽 common 容差。历史 OFR2 发布阻塞结论已被主人最新范围取代。

## SIF 与管理员导出

| 分区 | 作业 | 状态 |
| --- | --- | --- |
| DSPRHBM | 3650987、3651220、3651313、3653705 | CPU 上游 24/24；SIF、原生导出、管理员私有复制及模块加载/卸载通过 |
| 4V100 | 3651069 → 3653231、3653704 | CPU 24/24、CUDA 20/20；overlay、SIF、原生导出及管理员私有安装均通过 |
| 16V100 | 3652395、3658434 | CPU 24/24、CUDA 20/20；三条验收路径与管理员私有安装通过 |
| 8A100M40 | 3652399、3658435 | CPU 24/24、CUDA 20/20；三条验收路径与管理员私有安装通过 |
| 8V100V0 | 3652418 | CPU 24/24；CUDA 约 69%，仍运行 |
| 8A100M80 | 3652455 | 排队，尚未实测 |

4V100 恢复 3653231 在 4v100n21 成功完成（10 分 27 秒），CPU 型号核对通过。原节点排期过长，故解除了待运行作业的节点绑定，没有重复提交。r7 配方复制原 overlay 至新目录，保留旧日志，不重编 Libxc。SIF 和原生导出 common 404 数组通过，device 最大容差比 0.0310382；管理员演练 3653704（4v100n32，52 秒）及 3653705（d9470n03，3 秒）均 COMPLETED 0:0，模块加载/卸载和私有产物实际消费者通过。

项目运行目录：runs/libxc721-sif-20261215-{r1-DSPRHBM,r3-4V100,r7-recovery-4V100,r6-<partition>}。CPU 试验包位于 tasks/libxc-7.2.1-sif-delivery-20261215/cpu-pilot，不含 GPU 分区。最终清单只纳入三条验收路径及 Slurm 均通过的分区；公共路径由管理员手动复制，本任务不使用 saiuser01、不写公共安装。

## 新增 16V100 与 A100M40 验收

3652395（3:05:32）和 3652399（2:57:36）均成功，CPU/CUDA 上游各 24/24、20/20；overlay、SIF、导出原生三条路径的 C/C++、GNU/NVHPC Fortran、真实 GPU 和 common 404 数组通过，device 最大容差比均 0.0486903。新私有安装演练 3658434（16v100n77，15 秒）及 3658435（8a100m40n01，10 秒）通过模块加载/卸载及实际消费者，3658434 另验证重复安装。原 DSPRHBM/4V100 使用相同已验收 SIF，沿用 3653705/3653704 的证据，不重复构建。

## 当前管理员包

SAI 路径：/org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/four-partition-bundle。release.json 含 DSPRHBM CPU，以及 4V100、16V100、8A100M40 CPU/CUDA；不含 8V100V0 或 8A100M80。管理员在该目录先运行 sha256sum -c SHA256SUMS，再运行 python3 export.py 检查，最后手动执行 python3 export.py --install 复制到公共 /opt；本任务未执行公共复制。私有演练目录为同级 private-four-partition。

4V100 SIF SHA256：da2297a5629e08210aa83ff7e8e7c29d6ea07965b46e0940fe4b2456ef63894b。SIF 文件仍在 release.json 指向的项目 runs 目录，须保留。未来扩展分区会改变自动模块内容，现脚本会拒绝覆盖不同模块；管理员需另行审核模块更新，不应盲目覆盖。

## 原生参考与优化

原生参考不能替代 SIF 验收。证据位于 /org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-native-20261215。

- 3652379（4V100）、3652380（8A100M40）、3652381（8V100V0）成功完成，CPU、CUDA host/device 各 404 个 common 数组通过；设备最大容差比依次为 0.03104、0.04869、0.03104。
- 3651940（V100）、3651941（A100）通过 CPU CMake 3/3、CUDA CMake 5/5，包含真实 C/C++ 设备 LDA 至四阶导数、GNU/NVHPC Fortran GPU LDA、SM70/SM80 检查。
- DSPRHBM、16V100、4V100、8V100V0、8A100M40 原生 CPU 各通过 24/24 上游测试。

| 分区 | GCC 原生架构 | AVX2 | AVX512F |
| --- | --- | --- | --- |
| DSPRHBM | sapphirerapids | 开 | 开 |
| 4V100 | znver4 | 开 | 开 |
| 8V100V0 | skylake-avx512 | 开 | 开 |
| 16V100、8A100M40 | znver3 | 开 | 关 |
| 8A100M80 | 未实测 | 未实测 | 未实测 |

以上是实际节点的编译器设置，不是性能测试。GCC 13 的 znver4 名称不等于实际 CPU 代际；模块另核对实测 CPU 型号。

## 保留失败及恢复

OFR2 旧失败 3649941、3649943、3650213、3651069 保留。密度 1e-8、零 sigma/lapl 的非极化 v2sigma2，上游 50/100/200 位参考约 -1.226e10，CPU 约 -6.714e13，GPU 约 1.539e14；CPU 也偏离参考。这一边界高阶导数不属于预装门槛。

原生 16V100 3649844 内存不足，SIF 改用单路编译。只读 SIF 的 NVHPC 初始化由私有 NVLOCALRC 修复，错误选项尝试 3651193 保留，3651220 恢复通过；接口测试的模块目录和 Fortran 整数组传参修复由 3651940/3651941 验证。

## 配方检查与待办

恢复代码 be3a225489be8cf3c088ea4afd0c0d479532b94d 已推送分支 Stardust0831/libxc-7.2.1-sif，9 项本地专项测试及 shell 语法通过。作者和提交者均核对为 Jiacheng Xu / Stardust0831。两项云端 CI 通过：
[CP2K](https://github.com/AI4SAI/sai-hpc-software/actions/runs/49467785765)、
[HPC software](https://github.com/AI4SAI/sai-hpc-software/actions/runs/49467785767)。

早期本地全仓 3 项失败、17 项错误与原基线一致，涉及权限和临时路径限制，不称全仓通过。后续继续其余分区的构建、SIF/导出和私有安装验收；A100M80 仍须实际分区证据。16:20 北京时间在同对话自动跟进。文档提交 3d7e498 的 CI 49474143576 已通过。8V100V0 作业限时四小时，若超时应保存 overlay 并增量续编；M80 尚在排队。
