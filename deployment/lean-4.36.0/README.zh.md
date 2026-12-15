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
