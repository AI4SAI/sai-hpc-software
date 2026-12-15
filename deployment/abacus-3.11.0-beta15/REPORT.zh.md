# ABACUS beta15 + 公共 Libxc 7.2.1 交付报告

核实时间：北京时间 2026-12-15 22:44。

已可安装：4V100、8V100V0、DSPRHBM。16V100 构建 3671640 仍因 Priority 排队，依赖它的 GPU XC 作业 3672234 等待；本包不含该分区。A100 未验收，不在本次包内。

| 分区 | 构建作业 | 真实 GPU XC | 管理员私有原生演练 |
| --- | --- | --- | --- |
| 4V100 | 3671637，通过 | 3672214，通过 | 3672607，双节点 5/5 |
| 8V100V0 | 3671629，通过 | 3672220，通过 | 3672608，双节点 5/5 |
| DSPRHBM | 3671631，通过 | CPU 分区，不适用 | 3672609，双节点 3/3 |

固定源码：v3.11.0-beta15，e592db8e9651bd2eb69a571c3cc9728418f03267。配方指纹：0c1edb01046cc5ff9c87644db50f7f742b315d2dc2dd06dee64e34b34c113b60。各分区在计算节点按 native CPU 优化构建；GPU 二进制为 SM70。沿用已公开安装的 Libxc 7.2.1，未改变其布局。

各分区已通过原有 PW、HSE、DeePKS、MPI 多节点验收；V100 还通过 cuSOLVERMp/NCCL。SIF GPU XC 验收对 PBE、LDA、HSE 比较同一二进制的 device_xc cpu/gpu，并通过测试专用审计库确认实际 device 指针调用公共 Libxc。私有提取后又在物理节点以原生程序复验 PW、HSE、DeePKS，以及 GPU 分区的 cuSOLVERMp/NCCL 算例。原生能量相对参考的最大误差约 7.14e-8 eV，小于 1e-5 eV 验收限。原生模块加载/卸载、Libxc 路径和私有 LibTorch/NEP 动态库解析通过。

安装器 13 项完整性测试通过。私有演练与公共安装使用同一安装器，模块仅替换私有应用前缀；公共 /opt 未写入，未使用 saiuser01。原生演练不是公共安装完成的证明。

## 管理员安装

完整包在 SAI：
`/org/org-open-sai/proj-sai-hpc-software/tasks/abacus-beta15-libxc721-20261215/admin-three-r1`

由拥有目标目录写权限的管理员执行；保留整个包及其 images/evidence，不要只复制 install.sh：

```bash
cd /org/org-open-sai/proj-sai-hpc-software/tasks/abacus-beta15-libxc721-20261215/admin-three-r1
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

安装位置：
`/opt/apps/abacus/abacus-release-v3.11.0-beta15-ge592db8e9651-r0c1edb01046c/{4V100,8V100V0,DSPRHBM}`

模块：`/opt/modules/modulefiles/apps/abacus/3.11.0-beta15-auto`。在对应 Slurm 分配内 `module load abacus/3.11.0-beta15-auto`，用主机 mpirun 启动。16V100 尚无目录时模块会明确报缺失；不会错误回退到另一分区。安装器拒绝覆盖不同内容，不调整默认版本。

模块先加载 Libxc，再加载 cuda/12.9.1，原生 ldd 已核实 CUDA 12.9.1 优先于 Libxc 模块带入的 CUDA 12.4.1。

GPU XC 需 INPUT 中同时设置 `device gpu` 和 `device_xc gpu`；beta15 默认 device_xc 为 cpu。GPU XC 覆盖 LDA/GGA 势和 HSE 的半局域部分，不代表整个 HSE 精确交换在 GPU：ENABLE_LIBRI_GPU=OFF。meta-GGA、响应核及独立力/应力求值仍走 CPU。保留原有功能配置；未启用全部可选后端。OFR2 人工边界诊断不阻塞预装，未改上游泛函。

## 可追溯证据与恢复

本包 `release.json` 明列交付分区和 pending_partitions；`runtime-plan.json` 固定运行时文件；`evidence/` 固定科学验收、GPU XC 和清单；`private-install-acceptance.json` 记录独立重读的原生结果。原始作业、日志及失败保留在同项目 runtime-tests/ 和相邻 admin-three-r1-rehearsal/。

4V/8V 早期多节点失败为 PRTE 启动错误，8V 显式排除 8v100v0n02 后在 n03/04 通过；未改二进制。私有演练首轮 3672583/3672584/3672585 在计算前因检查器误用 libnep.so 停止，实际依赖为正确加载的 libnep_cpu.so；修正检查器后上述新作业通过。两次提交在分配前被 SAI 内存/QOS 策略拒绝，已按单卡 QOS 修正并保留诊断。

云端复用配方：AI4SAI/sai-hpc-software 的 Stardust0831/abacus-beta15-libxc721 分支，deployment/abacus-3.11.0-beta15。未合入 main、未发布公共模块。
