# 来源与许可

本项目是非官方开源实现，与华为技术有限公司及其关联公司无隶属、合作、授权或背书关系。

本目录是 Linux 上的华为分享协议实现，协议实现来自 anDrop：

- 项目：anDrop
- 作者：TakeruF 及 anDrop contributors
- 仓库：https://github.com/TakeruF/androp
- 固定提交：`20f64f144f3dc0d08b85a323589dcf01f0af0ccf`（2026-12-01）
- 许可证：GPL-3.0-only

原样复制的文件：

- `vendor/androp/Sources/huawei_runtime.py`
- `vendor/androp/Sources/huawei_tcp.py`
- `vendor/androp/scripts/huawei-auth-probe.py`
- `vendor/androp/scripts/huawei-transfer-probe.py`
- `vendor/androp/scripts/huawei-receive-probe.py`
- `vendor/androp/scripts/huawei-receive-channels.py`
- `vendor/androp/scripts/huawei-file-batch.py`

`platform_linux/`、`huawei_share_linux/` 和 `vendor/androp/Sources/engine.py` 是为 Linux 实现新写的宿主适配代码，同样按 GPL-3.0-only 分发。

本项目不包含华为官方 SDK、鸿蒙星河互联的任何二进制或反编译代码。协议事实来自 anDrop 的公开调研和 OpenHarmony 的公开 DFile 实现，详见 anDrop 仓库。
