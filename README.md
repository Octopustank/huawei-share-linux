# huawei-share-linux

> [!IMPORTANT]
> **非官方声明**：本项目是开源社区维护的华为分享（Huawei Share）兼容协议实现方案，不是华为官方产品，也不是华为分享的官方客户端或组件，与华为技术有限公司及其关联公司没有隶属、合作、授权或背书关系。“华为”“华为分享”“Huawei Share”等名称与商标归华为所有，此处仅用于说明本实现兼容的协议与功能，不代表华为官方认可或支持。项目不包含华为官方 SDK、专有二进制或反编译代码；协议实现基于公开资料和开源项目 anDrop（GPL-3.0-only）。

Linux 上的华为分享（Huawei Share）兼容协议实现。目标是在同一局域网里让华为 / 鸿蒙手机、平板与本机直接收发文件，手机端不需要安装额外应用。

协议实现来自 anDrop（GPL-3.0-only），Linux 宿主层、命令行和桌面集成是另写的。来源、固定提交和许可证见 `NOTICE.md`。分层见 `docs/architecture.md`，D-Bus 接口见 `docs/interface.md`，性能评估见 `docs/performance.md`。

## 现在能做什么

- `receive`：监听华为分享发现，接收手机发来的文件和文件夹；文件夹保留相对目录结构，整个传输成功后才发布到接收目录。
- `discover`：列出同一局域网里正在广播的华为设备，用来确认发现是否正常。
- `send`：发现设备后向手机发送文件或文件夹；文件夹递归展开并保留相对路径，空目录和符号链接不发送。整批都是图片或视频时按图库发送并带文件修改时间，其余批次按文件发送，加 `--as-file` 可强制按文件发送。超过 100 个文件会自动拆成多个 DFile 事务分批发送。
- `daemon`：常驻服务，暴露 D-Bus 接口，供 GNOME 扩展、Nautilus 脚本和剪贴板工具调用。
- `pick-file` / `clipboard-send`：文件选择器和剪贴板发送辅助程序。

支持普通文件和文件夹；空目录无法用当前协议表达，不会发送；符号链接和特殊文件不会发送。文本、链接、通讯录和华为账号配对也不支持。首次接收通常需要把手机上的华为分享设为“所有人可见”，之后可以改成“仅分享过的设备可见”。

## 环境

- Linux（本机 Fedora 验证），Python 3.10 以上
- Python 的 `cryptography` 模块（本机 `/usr/bin/python3` 已带）
- 桌面集成额外使用系统已有的 Python D-Bus 和 PyGObject/GTK4；不通过 pip 安装，也不要求 root
- 不需要 root，不需要改 Wi-Fi，不需要蓝牙配对，不需要 Wi-Fi Direct；本实现不主动使用 BLE，手机侧保持系统要求的蓝牙开关即可
- 防火墙需要放行 UDP 5684 和临时 TCP 端口。Fedora 默认的 `FedoraWorkstation` 区域已经放行 1025–65535 / UDP 和 TCP，通常不用改。

## 验证状态

- anDrop 的 `runtime_check()` 在 Linux 上通过（加密、身份派生）。
- 本机实际监听了 UDP 5684，并在局域网里发现了手机和平板设备。
- 用合成手机身份跑通了接收端的 opening、能力协商、RSA 交换和 offer 校验。
- 真实手机接收已验证：一张 6,186,037 字节的照片完整保存到默认下载目录（当时是 `~/Downloads/HuaweiShare`，现在默认改为 `~/Downloads`）。
- 发送路径已真机跑通：一张 6,186,037 字节的 JPEG 从本机发送到手机，DFile 完成。纯图片批次已验证会进入手机图库，且图库显示的时间是文件修改时间而不是传输时刻。
- 2026-12-29 实测向 MatePad Pro 发送 120 个文本文件：自动拆成 100 + 20 两批，手机与电脑两端都显示传输完成，文件名和数量一致。
- 2026-12-29 实测从 MatePad Pro 接收 120 个文本文件：手机同样拆成 100 + 20 两批并逐批重发预览，电脑按事务收齐并完成 DONE/DONE_ACK，120 个文件全部落盘。
- 2026-12-30 实测双向文件夹：电脑向 MatePad Pro 发送包含子目录、0 字节文件和中文空目录的文件夹，平板收到 3 个文件和 1 个顶层文件夹，空目录和符号链接未发送；平板向电脑发送文件夹保留目录层级。

## 运行

在项目目录执行：

```sh
cd huawei-share-linux
./bin/huawei-share receive --name "你的电脑名"
```

默认保存到 `~/Downloads`；用 `--folder` 可以指定其他目录。GNOME 扩展里选的目录会写进设置文件，重启后继续生效。每次手机发来文件时，电脑端会要求输入 `y` 确认；手机端也会弹出接收确认，两边都要确认。确认后文件写入保存目录。

自动接受（不建议在公共网络使用）：

```sh
./bin/huawei-share receive --auto
```

先确认发现是否正常：

```sh
./bin/huawei-share discover --seconds 30
```

向手机发送：

```sh
./bin/huawei-share send ~/Downloads/example.txt
```

发送文件夹（保留顶层目录名和各级子目录）：

```sh
./bin/huawei-share send ~/Downloads/example-folder
```

发送前请把手机解锁、打开华为分享页面并允许附近发现；命令会列出发现的设备，按序号选择。

发送按整批文件类型处理：整批都是图片或视频时，offer 的 `sendType` 填 `0`（图库），预览元数据带上文件真实修改时间，手机图库显示的就是文件时间；只要混有文档或其他普通文件，或者整批是普通文件，`sendType` 填 `3`，按文件发送。加 `--as-file` 可强制按文件发送。实测纯图片会进入图库（相册「鸿蒙星河互联」），其他文件进入「文件 → 华为分享」；视频按同一规则归类，尚未单独做真机验证。

超过 100 个文件时会自动分成多个 DFile 事务，每批最多 100 个文件，批与批之间停顿 500 毫秒；每批使用独立的文件 ID 和清单，并各自完成 DONE / DONE_ACK 收尾，避免手机接收界面停在 100%。

手机向电脑发送超过 100 个文件时也会按事务拆分，并在每个事务开始前重发一次预览名单。接收端按事务接收、校验和发布文件，跨事务累计核对 offer 里的总文件数和总字节数，最后确认所有事务的 DONE/DONE_ACK。

接收文件夹时，清单中的相对路径会还原成子目录；路径穿越、绝对路径、文件/目录冲突和非法路径段会被拒绝。文件夹在全部传输完成后一次性发布；接收目录中已有同名顶层文件夹时，新文件夹整体改名为 `名称 (1)`，不合并进旧目录；平铺文件仍按单文件加 ` (1)` 后缀，不覆盖已有文件。

如果自动选错了网卡（例如同时开着 VPN / Clash TUN），显式指定：

```sh
./bin/huawei-share receive --address 192.168.5.100 --prefix 24
```

## 常驻服务与桌面集成

命令行仍是主要入口，GNOME 扩展只是外壳。需要桌面集成时启动常驻服务：

```sh
./bin/huawei-share daemon --name "你的电脑名"
```

D-Bus 服务名是 `io.github.octopustank.HuaweiShare`，接口和版本约定见 `docs/interface.md`。GNOME 扩展在单独仓库 [huawei-share-gnome](https://github.com/Octopustank/huawei-share-gnome)，启动时检查 `api_version`；不匹配会禁用功能而不是猜测兼容。

安装 Nautilus 脚本（默认只装脚本，不安装用户服务）：

```sh
./scripts/install-nautilus.sh --dry-run
./scripts/install-nautilus.sh
```

安装脚本会按当前语言选择右键菜单名称：中文环境为“华为分享”，其他环境为“Huawei Share”。加 `--with-service` 会同时安装 `systemd --user` 单元、D-Bus activation 文件和 `~/.local/bin/huawei-share` 命令包装；需要用户自己确认后再执行，不使用 root。

```sh
./scripts/install-nautilus.sh --with-service
```

Nautilus 脚本只调用 `huawei-share request-send -- <选中的文件>`，不自己实现协议。GNOME 扩展的“发送文件…”和剪贴板快捷键会调用 `huawei-share pick-file` / `huawei-share clipboard-send`，使用时需要让 `huawei-share` 在 `PATH` 中（例如把 `bin/huawei-share` 链接到 `~/.local/bin/`）。

## 接收信任

默认接收模式是“所有人可请求”：已登记设备自动接受，陌生设备每次在电脑端点确认。

第一次要登记一台手机，用 `--learn` 接收一次，成功接收后程序会自动把手机公钥指纹加入信任列表：

```sh
./bin/huawei-share receive --learn
```

日常使用建议改成“仅信任模式”；未登记的设备直接拒绝，不会弹出接收提示，也不会下载文件：

```sh
./bin/huawei-share receive --trusted-only
```

信任列表和手动管理：

```sh
./bin/huawei-share trust list
./bin/huawei-share trust add huawei-key:<64位十六进制> --name "我的手机"
./bin/huawei-share trust remove huawei-key:<64位十六进制>
```

接收时会打印设备指纹（`huawei-key:` 加 64 位十六进制）。这个指纹是手机在加密 offer 中证明持有私钥的 RSA 公钥 SHA-256，不是名字、IP 或华为账号；它只代表“同一把设备密钥再次出现”，不是加密配对或账号认证。手机重置分享身份或换设备后需要重新登记一次。手机端是否把本机列为“分享过的设备”由手机自己的华为分享设置管理，本机的身份由 `identity.pem` 保持，不要在已配对后删除它。

## 文件与状态

- 身份文件：`~/.local/share/huawei-share-linux/identity.pem`，权限 0600。删掉它后手机会把本机当成新设备，需要重新在“所有人可见”下接收一次。
- 设置文件：`~/.config/huawei-share-linux/settings.json`，权限 0600。保存接收目录和“是否可被发现”两个开关，重启后继续生效。接收目录不可用时服务仍然启动，接收会被拒绝并在桌面端提示原因。
- 接收临时目录：保存目录下以 `.anDrop-Huawei-` 开头的隐藏目录；异常退出后可能留下，程序下次启动会清理超过 10 分钟的旧目录。
- 接收文件校验：DFile 层验证 AEAD、文件 ID、sequence 和 DONE/DONE_ACK，落盘前计算 SHA-256；同名文件自动加序号，不覆盖；同名顶层文件夹整体加序号。

## 协议范围

实现的是 anDrop 已经验证的“Apple 兼容路径”，不是 HarmonyOS 7 标准的 `RecvSessionV1`：

- UDP 5684 CoAP `/device_discover` 发现
- 24 字节 SoftBus 风格头，magic `0xBABEFACE`
- TLV（7-bit varint）控制字段
- RSA-2048 OAEP-SHA256 临时密钥交换 + AES-256-GCM
- command 4/5/10 通道协商、command 7 offer（tag 1：纯图片/视频批次为 0，普通文件为 3，含文件夹为 4；tag 5 为顶层文件夹数）、command 8 文件预览（tag 13 带文件修改时间）
- DFile type8 Settings、DFile 数据帧、DONE/DONE_ACK

电脑在广播里把自己报成 `type=12`（PC）加 `osType:2`，手机按 Apple 设备处理。标准 `RecvSessionV1` 在“所有人可见”下要求华为根证书链，第三方无法满足；本实现不实现那条路。

## 已知限制

- 只支持同一局域网；访客网络、AP 隔离、校园网客户端隔离会导致发现或传输失败。
- 手机需亮屏并打开华为分享页面（或最近分享过），息屏 / 锁屏发现不支持。
- 空目录不会随文件夹发送；符号链接和特殊文件跳过。接收时同名顶层文件夹整体改名，平铺同名文件加序号。
- 图片、视频和文档混在一批发送时整批按文件处理，图片不会进图库；需要进图库请把纯图片或纯视频单独发送。视频的图库归类沿用图片规则，目前只有图片做过真机验证。
- 超过 100 个文件的分批收发目前只实测到 120 个文件；更多数量还没有验证。
- 不支持 Wi-Fi Direct、热点切换或“高速传输模式”，走现有 Wi-Fi。
- 目标系统是 HarmonyOS 7（Pura 70 / MatePad Pro 已由 anDrop 和 nekodrop 验证）；鸿蒙 5 以下（安卓底）是另一套华为分享协议，不支持。
- 首次传输必须在手机上选“所有人可见”；之后“仅分享过的设备可见”依赖手机记住本机身份，身份文件丢失后要重新来一次。
- 尚未做长时间大文件、并发、异常断网的真机测试。

## 许可

GPL-3.0-only。协议代码来自 anDrop，详见 [NOTICE.md](NOTICE.md) 和 [LICENSE](LICENSE)。
