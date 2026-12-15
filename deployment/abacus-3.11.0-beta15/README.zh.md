# ABACUS beta15 + Libxc 7.2.1

四个分区均已通过编译、科学验收、原生导出及私有安装验收；A100 未验收。

详见 [中文交付报告](REPORT.zh.md)，对应的[英文报告](REPORT.en.md)内容一致。

完整管理员包包含固定的镜像、验收证据、release.json 和 runtime-plan.json，不能只运行仓库中的安装器源码。prepare-release.py 支持明确指定已通过的分区，并列出待交付分区。prepare-native-reference.py、private-rehearsal.py 和 verify-rehearsal.py 用于重现私有原生验收，不写公共 /opt。

扩展包而不重跑未改变的分区：使用 `private-rehearsal.py submit --partitions 16V100`，随后 `verify-rehearsal.py --inherit-package 冻结三分区包路径`。验收器重读原始结果，镜像、科学证据、运行库清单、模块、参考或安装器有变化均拒绝继承；继承结果会明确标记。
