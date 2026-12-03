# 分层

```
GNOME 扩展 / Nautilus 脚本 / 剪贴板工具
                 |
             D-Bus v1
                 |
             service.py        状态、信任、审批、传输队列
             /          \
     runtime.py       trust.py
       |                  |
  vendor/androp       trusted.json
  (Huawei 协议)
```

- `runtime.py`：Huawei 协议宿主，包含发现、身份、DFile 接收/发送；不依赖 GNOME。
- `service.py`：长驻状态机，管理可见状态、信任名单、接收审批、发送任务；不依赖 D-Bus。
- `dbus_service.py`：把 `service.py` 包装成 D-Bus 接口，供桌面外壳调用。
- `cli.py`：命令行入口，保留 `receive` / `send` / `discover` / `daemon` / `request-send`。
- `ui.py`：GTK4 文件选择和剪贴板辅助，只作为可替换的前端。
- `backends.py`：未来 Apple/AirDrop 或互传联盟实现的边界；当前实现是 `huawei`。

D-Bus 接口和版本策略见 `docs/interface.md`。
