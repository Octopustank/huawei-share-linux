# D-Bus interface v1

后端服务和 GNOME 扩展、Nautilus 脚本之间的稳定接口。接口版本是整数，任何不兼容的方法签名或语义变化都必须增加 `API_VERSION`。

客户端实现见 [huawei-share-gnome](https://github.com/Octopustank/huawei-share-gnome) 的 `service.js`。

## 约定

- Session bus
- Bus name: `io.github.octopustank.HuaweiShare`
- Object path: `/io/github/octopustank/HuaweiShare`
- Interface: `io.github.octopustank.HuaweiShare`
- 字符串参数统一为 UTF-8 JSON；返回值为 JSON 字符串，扩展必须解析后再使用。
- 扩展启动先调用 `GetVersion`，`api_version` 不等于自己的期望值时禁用所有会改变状态的操作，只显示错误。

## 方法

| 方法 | 输入 | 输出 | 说明 |
| --- | --- | --- | --- |
| `GetVersion` | 无 | JSON: `api_version`, `service_version`, `backend` | 版本握手 |
| `GetState` | 无 | JSON: `device_name`, `presence`, `remaining_seconds`, `receive_folder`, `receive_folder_error`, `send_as_file`, `trusted_count`, `peers`, `busy`, `pending_approvals`, `pending_sends`, `last_transfer` | 当前状态；扩展轮询作为信号丢失时的兜底。`receive_folder_error` 非空表示接收目录不可用，此时接收会被拒绝 |
| `SetPresence` | JSON: `{"mode":"everyone"|"trusted"|"hidden","seconds":600}` | bool | 切换可见状态；`everyone` 可带倒计时 |
| `ListTrusted` | 无 | JSON 数组: `id`, `name`, `last_seen` | 信任设备 |
| `RemoveTrusted` | 字符串 `id` | bool | 删除信任设备 |
| `ClearTrusted` | 无 | int | 清空信任设备，返回清除数量 |
| `SetReceiveFolder` | 字符串路径 | bool | 设置并创建接收目录，写入设置文件使其重启后继续生效；失败时目录保持原值，原因可通过 `GetState.receive_folder_error` 读取 |
| `RequestSend` | JSON 字符串数组（文件或文件夹路径，或 file URI） | JSON: `{"id":"..."}` 或 `{"error": ...}` | 请求扩展弹出目标选择器 |
| `SendFiles` | JSON: `{"uris":[...],"peer_id":"...","request_id":"...","send_as_file":false}` | request id 或 `{"error": ...}` | 选定目标后发送；`send_as_file` 省略时用服务默认值 `false`：纯图片/视频批次按图库发送并带文件修改时间，其余按文件发送；`true` 强制按文件发送。文件夹始终按相对路径整体发送 |
| `RespondApproval` | JSON: `{"id":"...","action":"trust"|"once"|"reject"}` | bool | 回应接收请求 |

## 信号

每个信号参数都是一个 JSON 字符串。

- `StateChanged`：状态变化，负载同 `GetState`。
- `ApprovalRequested`：有人请求接收；负载包含 `id`, `peer`, `fingerprint`, `short_fingerprint`, `count`, `total`。
- `SendRequested`：Nautilus/CLI 请求发送；负载包含 `id`, `files`, `names`。
- `TransferFinished`：发送或接收结束；负载包含 `seq`, `direction`, `ok`, `count`, `total`, `peer`, `state`, `detail`。接收成功（`direction` 为 `receive` 且 `ok` 为 `true`）时还带 `files`：数组，每项为 `{"path": "/绝对路径", "bytes": 大小, "sha256": "..."}`，`path` 已发布到接收目录，可用于打开文件或定位所在文件夹；通过文件夹接收的文件还带 `folder` 字段，表示该文件所属的顶层接收文件夹（重名时已含 ` (1)` 后缀）；其他情况下 `files` 可能缺失或为空。
- `last_transfer` 同样带 `seq`（接收成功时也带 `files`），扩展用它做轮询去重。

## 版本策略

- 主仓库 `huawei_share_linux.service.API_VERSION` 是唯一权威。
- GNOME 扩展 `service.js` 的 `EXPECTED_API_VERSION` 必须与主仓库同步。
- 扩展在版本不匹配时保留“更多设置”和诊断信息，但模式切换、发送、审批按钮全部禁用。
- 增加可选方法可以兼容；删除、改参数类型、改语义必须递增主版本。
