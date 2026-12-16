# Lean/Lake 4.36.0 + Mathlib：DSPRHBM 交付报告

2026-12-16，北京时间。已完成 DSPRHBM 资格验收；公共 /opt 安装由管理员执行，本次未进行公共安装，未使用 saiuser01。

## 交付路径

完整包：`/home/stardust/lean-4.36.0-DSPRHBM-admin`。
SIF：`/home/stardust/lean-4.36.0-DSPRHBM-admin/lean-4.36.0-mathlib-DSPRHBM.sif`。
安装脚本：`/home/stardust/lean-4.36.0-DSPRHBM-admin/install.sh`。
该包是实际文件副本；项目原包保留于 `/org/org-open-sai/proj-sai-hpc-software/runs/lean436-dsprhbm-r2/administrator`。

## 验收证据

- r1 作业 3673474：d9470n02，COMPLETED 0:0，用时 01:20:38。原始权限不适合共享，r1 不作为交付产物。
- r2 作业 3675009：d9470n01，COMPLETED 0:0，用时 00:52:09，冻结配方 2973183c。
- r2 修正共享权限，所有用户可读/遍历，组和其他用户不可写；修正前后逐文件内容清单完全相同。
- 正确证明通过，错误证明拒绝；Lake 原生程序与 Mathlib ring/linarith/norm_num 示例通过。重新封装后的只读禁网 SIF、原生导出均通过；overlay 证据继承自 r1。
- 管理员私有安装、模块加载/卸载、重复安装、冲突拒绝均通过，见 `evidence/admin-accepted.json`、`evidence/admin-module.log` 和 `evidence/sacct.txt`。
- SIF SHA256：`7d453c04028f55e413fe3b3ad9f05ede88960c65a1f5b93475aac008cae3f4e0`。
- 内容清单 SHA256：`165bc35d458c1b8e45aa4316ab4d4a93229ba6e56bae0d14de2da4712043ffde`。
- release.json SHA256：`22c61153b5978faa061f0a4f4c4b33ec4fd6d3045c93e78667eed6267d7b2255`。

## 管理员安装

以下命令由有公共目录写权限的管理员执行。脚本检查现有文件，不覆盖冲突内容。

```bash
cd /home/stardust/lean-4.36.0-DSPRHBM-admin
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

安装前缀：`/opt/apps/lean/4.36.0/DSPRHBM`。
模块文件：`/opt/modules/modulefiles/apps/lean/4.36.0-dsprhbm`。
工具依赖：Python 3.11 或更新版本、unsquashfs、`/opt/devtools/apptainer/1.4.4/bin/apptainer`。

## 使用与范围

在 DSPRHBM Slurm 分配内加载模块；线程数不得超过分配 CPU 数。模块设置 PATH 和 LEAN_ROOT。在可写工作目录创建项目：

```bash
module load lean/4.36.0-dsprhbm
lean --version
lake --version
lean-mathlib-new "$PWD/my-lean-project"
cd my-lean-project
lake build
```

环境使用官方可移植 x86_64 Lean 二进制和固定 Mathlib 4.36.0 依赖/缓存，不依赖 CUDA 或 MPI。此次是在 DSPRHBM 实际验证可用性，不代表本机 ISA 重编译或已测得 HBM 加速。复用 Mathlib 缓存，不宣称全量 Mathlib 从源码重新证明检查。最终目录的复制/校验回执另存为 delivery-receipt.json。
