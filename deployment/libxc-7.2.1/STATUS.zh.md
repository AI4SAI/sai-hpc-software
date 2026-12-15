# 验收状态 — 北京时间 2026-12-15 11:13

已生成 CPU 试验交付清单；完整 GPU 版本仍被阻塞，尚未进行公共安装。

## SIF 流程

- DSPRHBM 试构建 **3650987** 通过 24/24 上游测试和 overlay 验收，随后在只读 SIF 内
  因家目录不可写而无法初始化 NVHPC。r5 快照的重验 **3651220** 通过 SIF 与导出原生的
  C/C++/GNU/NVHPC Fortran 消费者及全部 484 个数值数组检查。保留原 r1 镜像和全部失败日志，
  无须重编 Libxc；中间试验 3651193 使用了错误的编译器选项，已被替代。
- 4V100 试构建 **3651069** 已提交，冻结快照为
  `operations/libxc-7.2.1-sif-20261215-r3`，采用单路编译。
- 运行目录位于 `/org/org-open-sai/proj-sai-hpc-software/runs/`，分别为
  `libxc721-sif-20261215-r1-DSPRHBM` 和 `libxc721-sif-20261215-r3-4V100`。
- 中间 r2 提交申请六小时，超过 GPU QoS 四小时上限，分配资源前被拒绝。
  配方已改为 GPU 四小时、CPU 三小时。
- 管理员演练 **3651313** 已通过：私有导出、相同内容重复复制、模块加载/卸载及原生消费者。
  CPU 试验包位于 SAI 项目的 `tasks/libxc-7.2.1-sif-delivery-20261215/cpu-pilot`。
  GPU SIF 验收仍未完成。

## 独立的原生参考构建

这些结果不代表 SIF 流程已验收。证据保存在
`/org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-native-20261215`。

- DSPRHBM、16V100、4V100、8V100V0、8A100M40 的 CPU 构建各通过全部 24 项上游 CTest。
  DSPRHBM 扩展验收作业 3649939 通过。
- 4V100 CUDA 构建 3649855 通过上游测试。扩展验收 3649941 在 OFR2 交换泛函的零梯度
  CPU/GPU 对照中失败：两种自旋模式的 `v2sigma2` 和 `v3rhosigma2`，共 48 个值。
  非自旋极化 `v2sigma2[0,0]`，CPU 约为 `-6.7136992701e13`，GPU 约为 `1.5385560827e14`。
  本测试网格的能量和一阶导数数组通过对照；其他输入和根因尚未验证。没有放宽容差，
  此结果阻止 GPU 验收放行。
- 16V100 原生 CUDA 构建 3649844 以 `OUT_OF_MEMORY` 结束，Slurm MaxRSS 为
  13,902,936 KiB。新 GPU SIF 配方采用单路编译。
- A100 构建 3649856 通过，但验收 3649943 复现相同 OFR2 设备计算差异。
  其他分区尚未完整验收。转为 SIF 流程后取消了排队中的原生 M80 作业 3649739、3650214，
  不声称已覆盖 M80。

## 配方检查

七项部署/重验测试和 shell 语法检查通过。首次全仓本地测试共 1,558 项，有 3 项失败、17 项错误、
44 项跳过；未加入本次测试的基线 1,553 项有完全相同的失败/错误项，包括文件权限、受限的
组归属修改，以及已有测试对 `/tmp` 下工作区路径的拒绝。全仓测试未全部通过。
首个云端提交的两条 Actions 验证已通过：
[CP2K](https://github.com/AI4SAI/sai-hpc-software/actions/runs/49451096265)、
[HPC software](https://github.com/AI4SAI/sai-hpc-software/actions/runs/49451096268)。

`prepare.py` 要求 Slurm 成功结束且三条运行路径的验收记录全部通过；数值对照失败不能生成
已验收发布清单。
