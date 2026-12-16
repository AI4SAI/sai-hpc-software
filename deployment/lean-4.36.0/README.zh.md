# SAI DSPRHBM 的 Lean 4.36.0 + Mathlib

本配方在私有 SIF 中组装官方通用 x86_64 Lean/Lake 4.36.0 和固定版本 Mathlib 4.36.0 离线缓存。接受 DSPRHBM 实机验收，不代表原生指令集重编译或已测得 HBM 加速。不需要 CUDA/MPI。公共安装只由管理员执行。

最终路径：`/opt/apps/lean/4.36.0/DSPRHBM`。
Module：`/opt/modules/modulefiles/apps/lean/4.36.0-dsprhbm`。

## 复现

1. 联网工作站运行 `python3 prepare-inputs.py WORK`，核对官方 Lean SHA-256，固定 Mathlib/依赖并下载缓存。重新准备请使用新工作目录。
2. 把 `WORK/inputs` 和包含本目录及 `controller` 的冻结仓库快照传到 SAI 项目私有目录。
3. 运行 `python3 -B deployment/lean-4.36.0/build.py submit --input INPUTS --run-id UNIQUE_ID`，申请 DSPRHBM、rush-cpu、8 核、32 GiB、120 分钟。提交结果不明确时先检查现有回执和 Slurm 状态。
4. 作业在最终路径组装，验证证明/Lake 编译，打包 SIF，再在禁网只读 SIF 复验，检查导出内容及原生使用，最后私有演练管理员安装，包括 module 加载/卸载、重复执行、冲突拒绝。
5. 只有 `admin-rehearsal/accepted.json` 确认成功才能交付。`results/completed.json` 仅覆盖 SIF/导出验收。

保留原始 Mathlib 清单。`lean-mathlib-new DIRECTORY` 创建可写项目，使用固定安装的路径依赖。用户源码与构建结果留在新项目。不要在共享安装目录运行 `lake update` 或 `lake exe cache get`；需要改依赖时使用自己可写的环境。

## 安装和使用

需要完整生成的 `administrator` 目录，包括 SIF 和清单。安装模板单独不能用于安装。

```bash
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

不同的已有文件会被拒绝覆盖。`--private-root DIR` 重定向提取用于演练；其中 module 保留正式路径，演练使用只替换该路径的独立 module 副本。

在 DSPRHBM 分配内：

```bash
module load lean/4.36.0-dsprhbm
lean --version
lean-mathlib-new "$PWD/my-proofs"
cd my-proofs
lake build
lake env lean -j4 Proofs.lean
```

Lean 线程和 Lake 并发不能超出分配的 CPU。测试覆盖正确/错误证明、求值、原生可执行程序及 Mathlib 的 ring/linarith/norm_num，不测量扩展性或 HBM 性能，也不代表从源码重新检查整个 Mathlib。

## 共享权限

安装目录必须允许所有用户读取/遍历，且不允许组和其他用户写入；SIF、原生和安装脚本各环节均检查。原始私有权限验收完成后，可运行 `python3 -B deployment/lean-4.36.0/finalize-permissions.py submit --source SOURCE_RUN --run-id NEW_RUN` 单独完成权限封装；仅在原 Slurm 作业成功结束后提交，不修改原冻结配方。保留并校验原镜像和内容，仅改变访问权限，随后重跑只读 SIF、原生及管理员私有验收。最终记录明确保留原始 overlay 验收证据。

## 已完成交付与安装参考

DSPRHBM 验收已完成。[有日期的交付报告](REPORT.zh.md)记录修正共享权限后的 r2 SIF、
成功作业 3675009，以及私有管理员安装和模块验收。原始 r1 与证据保持保留。
这些是历史集群结果；仓库/CI 测试不等于新的 Lean 构建或公共安装。

安装布局如下：

```text
/opt/apps/lean/4.36.0/DSPRHBM/
  bin/                         # 官方 Lean/Lake 工具及 lean-mathlib-new
  include/                     # 官方可移植工具链头文件
  lib/                         # 官方工具链库
  src/                         # 附带工具链源码
  share/mathlib/
    Mathlib.lean
    Mathlib/
    lake-manifest.json         # 原始固定上游锁定文件
    .lake/build/              # 离线编译缓存
    .lake/packages/           # 固定依赖源码和缓存
  share/sai/inputs.json        # 固定输入来源
/opt/modules/modulefiles/apps/lean/4.36.0-dsprhbm
```

完整模块原文见 [4.36.0-dsprhbm](4.36.0-dsprhbm)。模块在 DSPRHBM 分配中将固定工具链
加入 PATH 并设置 LEAN_ROOT，无 CUDA/MPI 依赖，不改变默认模块。

管理员执行以下完整命令校验并从 SIF 提取安装：

```bash
cd /home/stardust/lean-4.36.0-DSPRHBM-admin
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

所需输入为完整已验收管理员目录：`lean-4.36.0-mathlib-DSPRHBM.sif`、
`release.json`、`payload.json`、`completed.json`、`cpu.json`、模块文件、
`install.py`、`install.sh`、`inventory.py`、`verify.sh`、校验和及验收证据。
工具要求 Python 3.11 及以上、`unsquashfs` 和
`/opt/devtools/apptainer/1.4.4/bin/apptainer`。安装器读取 SIF 表，使用
`unsquashfs -offset` 提取精确前缀，校验内容和共享权限后发布模块，提取时不执行
镜像内 Lean 程序。所有用户必须可读/遍历安装目录，拒绝组/其他用户可写权限；
不同的现有文件/模块以及祖先目录软链接均拒绝。

**新组装**时，`prepare-inputs.py` 需要官方 `lean-4.36.0-linux.tar.zst`，SHA-256 为
`2b7ab1ed8b92d2e6abfaf41344823b510064dbc9c0260cac73eb496ab2dea6eb`；
Mathlib 固定提交 `fc4f59e577feb1a4956671bc04ac18aaaf8cd842`，以及其未修改清单
固定的全部依赖与离线缓存。脚本生成 `mathlib-4.36.0-offline.tar.zst`、
`provenance.json`、`SHA256SUMS`，与官方 Lean 二进制归档一起供组装使用。
这组输入与上述已验收管理员包不同。二进制、运行负载和私有日志不进入 Git。
