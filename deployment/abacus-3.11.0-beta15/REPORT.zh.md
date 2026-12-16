# ABACUS beta15 + 公共 Libxc 7.2.1：四分区交付

核实时间：北京时间 2026-12-15 23:45。

4V100、8V100V0、DSPRHBM、16V100 均已通过构建、科学验收、原生导出和管理员私有安装验收，可以由管理员安装。公共 /opt 未写入，未使用 saiuser01。A100 未验收，不在本次交付范围。

| 分区 | 构建作业 | 真实 GPU XC | 私有原生演练 |
| --- | --- | --- | --- |
| 4V100 | 3671637 | 3672214，通过 | 3672607，双节点 5/5，复用并重核原证据 |
| 8V100V0 | 3671629 | 3672220，通过 | 3672608，双节点 5/5，复用并重核原证据 |
| DSPRHBM | 3671631 | CPU 分区，不适用 | 3672609，双节点 3/3，复用并重核原证据 |
| 16V100 | 3671640 | 3672234，通过 | 3673712，16v100n05/06，双节点 5/5，本次新增 |

源码固定为 v3.11.0-beta15，e592db8e9651bd2eb69a571c3cc9728418f03267；配方指纹为 0c1edb01046cc5ff9c87644db50f7f742b315d2dc2dd06dee64e34b34c113b60。各分区在计算节点按 native CPU 优化构建，V100 使用 SM70。沿用公共 Libxc 7.2.1 旧布局，没有重新安装或修改它。

16V100 多节点 3673606、cuSOLVERMp/NCCL 3673607、HSE 3673609、PW 恢复 3673642、DeePKS 恢复 3673643 均由现有验收器独立核实通过。构建、XC 及新验收使用主人指定的 rush-1o2gpu；已有构建和 XC 作业原地改 QOS，没有重提。

SIF 内对 PBE、LDA、HSE 比较同一程序的 device_xc cpu/gpu，并用测试专用审计库确认公共 Libxc 的实际设备指针调用。16V100 能量最大差为 1.6371e-11 eV，力 5.8e-9 eV/Å，应力 9.93e-8 kbar，均在原验收限内。原生演练覆盖 PW、HSE、DeePKS 和 GPU 分区的 cuSOLVERMp/NCCL；四分区已核实的原生能量最大误差为 7.13371e-8 eV，小于 1e-5 eV。module 加载/卸载、公共 Libxc 及私有 LibTorch/NEP 动态库解析均通过。原生演练不是再次进行 GPU XC 指针审计，也不是公共安装完成的证明。

完整包使用同一安装器重新私有提取四分区并检查文件。旧三分区没有重复提交计算作业：冻结 admin-three-r1 的原生结果由其原始验收器重新读取，并逐项确认镜像、科学证据、运行库清单、模块、原生参考及安装脚本不变后继承；清单明确记录 inherited_from。只对新增 16V100 提交 3673712。旧包保持冻结。14 项安装器与证据继承测试通过；原 8c68e7b4 的 CI 49567030136/49567030075 和新增验收代码 fe55707d 的 CI 49578507755/49578507485 均成功。

## 管理员安装

完整包：
`/org/org-open-sai/proj-sai-hpc-software/tasks/abacus-beta15-libxc721-20261215/admin-four-r1`

保留整个目录，包括 images/、evidence/ 和各清单。由有目标目录写权限的管理员运行：

```bash
cd /org/org-open-sai/proj-sai-hpc-software/tasks/abacus-beta15-libxc721-20261215/admin-four-r1
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

应用位置：
`/opt/apps/abacus/abacus-release-v3.11.0-beta15-ge592db8e9651-r0c1edb01046c/{4V100,8V100V0,DSPRHBM,16V100}`

模块：`/opt/modules/modulefiles/apps/abacus/3.11.0-beta15-auto`。
在匹配的 Slurm 分配内执行 `module load abacus/3.11.0-beta15-auto`，用主机 mpirun 启动。如果前三分区已按原包安装且内容一致，本包会复用它们并补齐 16V100；不同内容会被拒绝覆盖，不调整默认版本。

模块先加载 Libxc，再加载 cuda/12.9.1，确保 CUDA 12.9.1 优先于 Libxc 带入的 CUDA 12.4.1。

## 使用范围和恢复记录

GPU XC 必须同时设置 `device gpu` 和 `device_xc gpu`；beta15 默认 device_xc 为 cpu。覆盖 LDA/GGA 势和 HSE 半局域部分，不代表整个 HSE 精确交换在 GPU：ENABLE_LIBRI_GPU=OFF。meta-GGA、响应核及独立力/应力求值仍走 CPU。保留原有功能配置，没有启用全部可选后端。OFR2 人工边界诊断按主人决定不阻塞预装，未改上游泛函。

16V100 首轮 PW 3673608、DeePKS 3673610 在系统参考程序预热的 MPI 启动阶段报 PRTE/srun 61440，尚未进入 ABACUS 计算；保留日志，临时排除这些分配涉及的部分节点后，恢复作业 3673642/3673643 在 n05/06 和 n58/60 通过，未改二进制。这不证明所有被排除节点都有硬件故障。

此前 4V/8V 的 PRTE 启动失败、8V 排除 n02 后的恢复，以及私有演练检查器误用 libnep.so 名称导致的计算前失败 3672583/84/85 均保留；正确库名是 libnep_cpu.so。原始日志位于项目 runtime-tests/、admin-three-r1-rehearsal/ 和 admin-four-r1-rehearsal/。

release.json 的 pending_partitions 为空；runtime-plan.json 固定运行时文件；evidence/ 固定科学与 GPU XC 证据；private-install-acceptance.json 记录实际新增和继承的原生结果。release.json SHA-256：9259a1e7f03f3e3e44441a9560eaf315ee04801cc3678c390871bea850277b6c。

云端复用配方：AI4SAI/sai-hpc-software，Stardust0831/abacus-beta15-libxc721 分支，deployment/abacus-3.11.0-beta15。未合入 main、未发布公共模块。
