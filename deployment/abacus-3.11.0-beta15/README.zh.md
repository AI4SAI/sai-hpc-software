# ABACUS beta15 + Libxc 7.2.1

三个分区已通过编译、科学验收、原生导出及私有安装演练。16V100 仍排队，未包含；A100 未验收。

详见 [中文交付报告](REPORT.zh.md)，对应的[英文报告](REPORT.en.md)内容一致。

完整管理员包包含固定的镜像、验收证据、release.json 和 runtime-plan.json，不能只运行仓库中的安装器源码。prepare-release.py 支持明确指定已通过的分区，并列出待交付分区。prepare-native-reference.py、private-rehearsal.py 和 verify-rehearsal.py 用于重现私有原生验收，不写公共 /opt。
