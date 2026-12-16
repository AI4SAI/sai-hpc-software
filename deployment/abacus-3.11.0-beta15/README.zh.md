# ABACUS beta15 + Libxc 7.2.1

四个分区均已通过编译、科学验收、原生导出及私有安装验收；A100 未验收。

详见 [中文交付报告](REPORT.zh.md)，对应的[英文报告](REPORT.en.md)内容一致。

完整管理员包包含固定的镜像、验收证据、release.json 和 runtime-plan.json，不能只运行仓库中的安装器源码。prepare-release.py 支持明确指定已通过的分区，并列出待交付分区。prepare-native-reference.py、private-rehearsal.py 和 verify-rehearsal.py 用于重现私有原生验收，不写公共 /opt。

扩展包而不重跑未改变的分区：使用 `private-rehearsal.py submit --partitions 16V100`，随后 `verify-rehearsal.py --inherit-package 冻结三分区包路径`。验收器重读原始结果，镜像、科学证据、运行库清单、模块、参考或安装器有变化均拒绝继承；继承结果会明确标记。

## 显式选择与冻结验收

固定源码为 `deepmodeling/abacus-develop` 的 `v3.11.0-beta15`，提交
`e592db8e9651bd2eb69a571c3cc9728418f03267`。新构建必须显式传入
`--deployment abacus-beta15-libxc721`，才能选择已验收的 Libxc 7.2.1：

```bash
export SAI_SOFTWARE_ROOT=/org/org-open-sai/proj-sai-hpc-software
python3 controller/software_controller.py submit abacus UNIQUE_RUN_ID \
  e592db8e9651bd2eb69a571c3cc9728418f03267 v3.11.0-beta15 4v100-avx512 \
  --track release --source-ref v3.11.0-beta15 --deployment abacus-beta15-libxc721 \
  --jobs 6 --minutes 240 --overlay-mb 32768
```

控制器只接受上述精确源码、标签、版本及四个 CPU/V100 目标；在规范身份和提交回执
中记录选择，分配独立安装/镜像路径，并贯穿重新打包、功能检查、运行库清单、模块生成
与 XC 验收。构建检查已加载的 Libxc 根路径必须符合选择，不根据现有模块可用性推断。
`identity` 和 `lookup` 使用同一参数。中断后先查看 `job.id` 和队列，勿重复提交。

不传该参数时仍选择 `libxc/7.0.0-auto`，包括通用 beta15、ABACUS 日常构建和其他
软件现有环境策略；默认构建选项不新增 `ENABLE_LIBXC_CUDA` 或固定 `Libxc_DIR`。
显式选定的 CPU 构建关闭 Libxc CUDA，V100 构建启用。应用物理默认值不变：
`device_xc` 仍默认 `cpu`。生成模块先加载 Libxc，再加载 CUDA 12.9.1，确保后者
优先于 Libxc 带入的 CUDA 12.4.1 路径。GPU XC 须同时设置 `device gpu` 和
`device_xc gpu`；覆盖 LDA/GGA 势及 HSE 半局域部分，Meta-GGA、响应核和独立
力/应力计算仍走 CPU 路径。OFR2 边界诊断保留，不放宽容差。

有日期的报告对应**既有冻结**四分区包，配方指纹为
`0c1edb01046cc5ff9c87644db50f7f742b315d2dc2dd06dee64e34b34c113b60`。
其旧身份产生于显式选择参数之前；XC 工具只将这组精确源码/配方识别为历史记录，
拒绝未显式选择的新配方。固定管理员安装器和模块仍绑定已验收镜像与原有前缀。
本次整合后的源码具有新的配方身份；未来重建须重新验收，并在新前缀生成对应安装器
和模块。本地/CI 检查不等于新 SIF 验收。

## 安装布局与管理员提取

完整模块原文为 [3.11.0-beta15-auto](3.11.0-beta15-auto)，安装位置如下：

```text
/opt/apps/abacus/abacus-release-v3.11.0-beta15-ge592db8e9651-r0c1edb01046c/
  {DSPRHBM,4V100,16V100,8V100V0}/
    bin/abacus
    dependencies/nep/lib/libnep_cpu.so
    dependencies/libtorch/lib/
    # 其余运行库和数据逐项记录于 runtime-plan.json。
/opt/modules/modulefiles/apps/abacus/3.11.0-beta15-auto
```

已验收的 home 副本为 `/home/stardust/abacus-beta15-libxc721-admin-four-r1`；
原项目包仍冻结保留于报告所列路径。有目标写权限的管理员执行：

```bash
cd /home/stardust/abacus-beta15-libxc721-admin-four-r1
sha256sum -c SHA256SUMS
bash install.sh --check
bash install.sh --install
bash install.sh --verify
```

须保留**完整**目录：`images/*.sif`、`evidence/`、`release.json`、
`runtime-plan.json`、`native-reference.json`、私有验收记录、完整模块、
`install.py`、`install.sh` 和 `SHA256SUMS`。安装工具要求 Python 3.11 及以上、
`unsquashfs` 和 `/opt/devtools/apptainer/1.4.4/bin/apptainer`。
安装器校验固定 SIF 与清单，通过 `unsquashfs -offset` 提取选定运行文件，逐字节
检查后最后发布模块；提取步骤不执行镜像程序。不同内容拒绝覆盖，相同内容可复用。
开发头文件与流程证据保留在包内。完整模块列出的外部依赖须保持在记录路径可用，
包括各分区 Libxc 7.2.1。

在匹配的 Slurm 分配中使用：

```bash
source /etc/profile.d/lmod.sh
module use /opt/modules/modulefiles/apps
module load abacus/3.11.0-beta15-auto
abacus --info
mpirun -np "$SLURM_NTASKS" abacus
module unload abacus/3.11.0-beta15-auto
```

计算输入和 MPI 资源须匹配实际分配。A100、新配方构建以及公共安装的当前状态
均不属于历史验收结论；失败尝试、恢复证据、数值界限和继承验收详见有日期的报告。
