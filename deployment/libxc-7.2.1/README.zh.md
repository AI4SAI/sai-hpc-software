# Libxc 7.2.1：SIF 构建与管理员手动预装

最终最小安装布局已完成验收，见[有日期的验收记录及其边界](STATUS.zh.md)。
这里记录私有验收结果，不代表公共安装的当前状态。

主人确认的预装验收范围为构建、上游测试、C/C++/GNU/NVHPC Fortran 接口、实际 CUDA 调用，
以及 LDA、PBE、HSE06、LC-wPBE、SCAN、TPSS 的数值检查。`check_grid.py --suite common`
执行这组门槛，保留原有容差和可用导数阶数。这里的 HSE06 检查限 Libxc 负责的部分，
不代表整个 HSE 精确交换或 ABACUS 端到端验证。

OFR2 的人工低密度、零梯度高阶导数网格属于额外诊断，不阻塞通用预装。
`--suite ofr2-diagnostic` 仍可独立复现并如实返回失败；已有原始数组和高精度诊断保留。
当前不修改上游泛函、不放宽常用泛函容差，也不承诺修复 OFR2。没有删除库中的 OFR2 功能。

本配方在真实 SAI 计算节点上，**于文件型可写 overlay 内编译**，直接安装到最终路径：

`/opt/devtools/libxc/7.2.1/<PARTITION>/{cpu,cuda}-gnu13`

然后封装不可变 SIF。管理员再从镜像复制完整安装目录到公共路径。
有配方或容器构建通过，均不等于公共安装已经完成。

## 配置与覆盖

- 官方 7.2.1 标签、提交和源码包 SHA256 固定于 `lock.json`。
- GCC/GFortran 13.3.0、CUDA 12.4.1，另提供 NVHPC 26.3 Fortran 包装接口。
- C/C++ 使用 C API；GNU 和 NVHPC 的 Fortran 模块分别提供。
- CPU/CUDA 共享库，`MAXORDER=4`；实际导数阶数仍取决于各泛函的实现能力。
- CUDA 内含 SM70、SM80 原生设备代码，面向 V100、A100。
- 各计算节点原生求值 `-O3 -march=native -mtune=native`；关闭浮点收缩，不启用 fast-math。
- 独立构建并验收的分区为 DSPRHBM、4V100、16V100、8V100V0、8A100M40。
  8A100M80 通过相对目录软链接复用 M40，没有独立构建或物理 M80 节点实测。
  构建覆盖以 `release.json` 的已验收条目为准。

GNU 与 NVHPC 的 `.mod` 不可互换。GNU 消费者链接 `Libxc::xcf03` 或 `lib/libxcf03.so`；
NVHPC 消费者使用 `fortran/nvhpc26.3/include` 和其 `lib/libxcf03.so`，
再链接同一份 `lib/libxc.so`。其他 Fortran 编译器尚未验收。

## 复用

在 SAI 使用本仓库的冻结快照。在登录/控制端下载 `lock.json` 指定源码并核对 SHA256，
用 `test-requirements.txt` 准备私有 Python 3.12 测试环境；它只服务验收，不是安装后 C 库的运行依赖。
运行期间保持输入源码与测试环境不变。编译容器禁网，不在其中下载依赖。

```bash
python3 deployment/libxc-7.2.1/build.py submit \
  --run-id libxc721-sif-YYYYMMDD-r1 --partition 4V100 \
  --input /absolute/source-cache --test-env /absolute/private-test-env
```

对所需分区分别提交，重试使用新 run ID。GPU 作业申请一张卡，由平台配 CPU/内存；
CPU 作业申请八核、16 GiB，并发三路编译；GPU 作业单路编译，控制 CUDA 四阶导数编译的峰值内存。
源码、构建、安装、SquashFS 打包均在 overlay 内；
只有日志与最终镜像文件写到宿主。编译器/CUDA 目录只读挂载，
**不把整个 `/opt/devtools` 挂入而遮住镜像内的安装目录**。

配方复用仓库 `cp2k_image_driver.py`、固定校验和的 overlay 驱动、
`remote_controller.container_command` 和 `create_rootfs.sh`。
提交时记录配方文件哈希、源码及基础镜像身份、测试依赖版本；提交后改动配方会被拒绝。
应保留已提交快照，用另一快照修订后续配方。

## 验收

先运行未改断言的上游 CTest，再检查安装后的 CMake C/C++/Fortran 消费者、
GNU/NVHPC Fortran 和 CPU/GPU 泛函值及导数。数值网格包含 LDA、PBE、HSE06、
LC-wPBE、SCAN、TPSS，自旋/非自旋、精确自旋分界点、小梯度及低密度。
CUDA 路径使用真实设备数组；Fortran GPU 测试检查显存分配、复制返回值和解析 LDA 结果。
同样的检查分别在最终 SIF 和私有导出的原生目录执行；导出文件须与编译产物逐字节一致。

这不代表 ABACUS 端到端验收、多 GPU 性能或所有科学输入均已验证。失败阶段与 overlay 保留，
测试失败阻止生成发布清单。

若已生成镜像、但运行验收失败，可以在新的冻结工作区修正验收器，复用校验和相同的镜像。
在相同分区和原生 CPU 型号的 Slurm 分配中执行：

```bash
python3 deployment/libxc-7.2.1/build.py qualify /absolute/original-run
```

要求构建阶段验收已通过、原作业已结束；重新运行 SIF 和导出原生验收，保留早先失败，记录
新配方哈希和验收作业号。NVHPC 配置在私有临时目录生成，通过 `NVLOCALRC` 选择，无须可写家目录。

## CUDA 增量续编

若 CUDA 构建超时、CPU 测试已通过，在相同分区、相同 CPU 型号的新 Slurm 分配中执行
`build.py resume <原运行目录> --run-id <新标识> --jobs 6`。原作业必须先停止。它复制
overlay 和历史记录，核对缓存源码/编译器/配置，保留 CPU 安装及已有 CUDA 对象文件，
再完成 CUDA 编译、上游测试和三条验收路径；已完成验收的运行会被拒绝，避免重复构建。
当前 8V100V0 六路编译配置申请两张卡、12 核和约 92 GiB 内存；卡数用于获得资源配额
及后续 GPU 测试，编译本身在 CPU 上运行。不要修改运行中作业使用的冻结配方。

## 管理员交付

若构建和上游 CTest 已完成，仅后续验收失败，可在相同分区、相同 CPU 型号的 Slurm
分配中执行 `build.py recover <原运行目录> --run-id <新唯一标识>`。它拒绝仍运行的构建和
失败或跳过的上游测试，复制原 overlay 后重新验收、封装并验证导出；原镜像、日志和失败记录保留。
这条路径不重编 Libxc，也不允许跳过当前验收门槛。

实际作业成功结束后生成交付目录，例如：

```bash
python3 deployment/libxc-7.2.1/prepare.py \
  --run /org/org-open-sai/proj-sai-hpc-software/runs/<run-id>-4V100 \
  --run /org/org-open-sai/proj-sai-hpc-software/runs/<run-id>-16V100 \
  --output /absolute/new/administrator-bundle
```

只加入已完整验收的构建。按主人批准复用 M40 时，加入已验收的 M40 作业并传入
`--reuse-m80`。清单用独立的 `partition_links: {"8A100M80": "8A100M40"}`
记录复用，与实测条目分开。安装器创建相对目录软链接 `8A100M80 -> 8A100M40`；module 直接使用分区名，保留严格的
CPU 型号检查；不声称 M80 独立编译或通过 Libxc 验收。历史作业 3618932 记录的
Threadripper PRO 5975WX 与 M40 构建 CPU 相同。

目录包含 `release.json`、校验和、证据和导出脚本；保留其引用的 SIF。
管理员确认路径后手动执行：

```bash
cd /absolute/administrator-bundle
sha256sum -c SHA256SUMS
python3 export.py                 # 只检查
python3 export.py --install       # 手动复制到 /opt，最后安装版本模块
```

私有演练增加 `--install --root /absolute/private-trial`，module 中保留最终 `/opt` 路径。
管理员脚本不执行镜像中的程序，只读 SIF 元数据并使用 `unsquashfs`，核对文件哈希和相对链接，
拒绝覆盖不同内容，最后写模块。不改默认模块，也不删除旧版。

版本模块为 `libxc/7.2.1-cpu-auto`，GPU 分区验收通过后才加入 `libxc/7.2.1-cuda-auto`。
模块按分区选择并拒绝不同于验收机器的 CPU 型号。
CUDA 消费者须显式选择 `XC_FLAGS_ON_HOST` 或 `XC_FLAGS_ON_DEVICE`，使用匹配地址。
未适配初始化接口的程序应使用 CPU 模块。

管理员安装后，在计算节点以公共路径重新执行 `verify.sh` 并检查 module 加载/卸载，随后再宣布可用。
公共安装是独立步骤，本配方不会登录 saiuser01。

需要增加编译资源时，向 `build.py submit` 传入 `--gpus 2 --jobs 6`，创建全新 GPU 构建。SAI 两卡分配对应 12 核 CPU 和 92 GiB，编译并行数受内存预算限制。可用 `--exclude <node>` 排除已知异常节点。若文件系统损坏，保留诊断证据，从固定校验和的源码压缩包开始新作业，不复用损坏缓存。

导出时 DSPRHBM 只选择 cpu-gnu13，GPU 分区只选择 cuda-gnu13，各自保留两种 Fortran 接口。原 SIF 内保留参考 CPU 构建，但不安装到 GPU 分区。私有 CUDA-only 验收时，verify.sh 的可选第五参数可指定已验收 CPU 参考库路径，仅用于测试对照。

## 最终安装参考

已验收私有最小安装中的完整模块原文为
[7.2.1-cpu-auto.lua](modulefiles/7.2.1-cpu-auto.lua) 和
[7.2.1-cuda-auto.lua](modulefiles/7.2.1-cuda-auto.lua)，安装位置为
`/opt/modules/modulefiles/devtools/libxc/`。导出器根据已验收清单生成模块；
仅复制模块不等于安装 Libxc。

```text
/opt/devtools/libxc/7.2.1/
  DSPRHBM/cpu-gnu13/
  {4V100,16V100,8V100V0,8A100M40}/cuda-gnu13/
  8A100M80 -> 8A100M40
  # 每个选定后端包含：
    bin/
    include/
    lib/{libxc.so*,libxcf03.so*,cmake/Libxc/,pkgconfig/}
    fortran/nvhpc26.3/{include/,lib/libxcf03.so*}
/opt/modules/modulefiles/devtools/libxc/
  7.2.1-cpu-auto.lua
  7.2.1-cuda-auto.lua
```

对于已交付包，管理员使用以下完整命令校验并从原始 SIF 提取选定目录，最后发布模块：

```bash
cd /org/org-open-sai/proj-sai-hpc-software/tasks/libxc-7.2.1-sif-delivery-20261215/minimal-bundle
sha256sum -c SHA256SUMS
/usr/bin/python3 -B export.py --release release.json
/usr/bin/python3 -B export.py --release release.json --install
```

所需输入是完整 minimal-bundle（`release.json`、`export.py`、`inventory.py`、
验收证据和 `SHA256SUMS`），以及 `release.json` 绝对路径引用的五个已验收原始 SIF。
包的校验和文件 SHA-256 为
`169fdf0baccd1fc71f70dd7b3b9b62ce70e0c22e4c721426c4c8fa8e46f8bd68`。
管理员工具要求 Python 3.11 及以上、`unsquashfs` 和
`/opt/devtools/apptainer/1.4.4/bin/apptainer`；安装器读取 SIF 元数据并使用
`unsquashfs -offset` 提取，不执行镜像内程序。清单固定每个 SIF 的校验和、
选定后端文件清单和已验收 CPU 型号。GCC 13.3.0，以及 CUDA 消费者所需的
CUDA 12.4.1，应在记录的 `/opt/devtools` 路径可用。
安装器拒绝冲突文件，允许相同内容重复安装。旧 `unified-bundle` 保留作历史证据。
