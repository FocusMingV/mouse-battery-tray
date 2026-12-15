# MouseBatteryTray CLI 参考手册（AI-First）

> 本文档是 `MouseBatteryTray` 命令行接口的权威说明，面向上层 AI Agent 与自动化脚本。
> **文档与代码同步由 `tests/test_docs_sync.py` 强制校验**：任何新增 / 删除子命令、参数、默认值、退出码或错误码，都必须同步更新本文件，否则 CI 失败。

可执行文件与源码共用同一套 CLI：

```powershell
MouseBatteryTray.exe <command> [args] [--json]      # 发布版 exe（无参数运行则启动托盘 GUI）
python src\cli.py <command> [args] [--json]         # 源码运行
```

---

## 设计约定

### 1. 统一结构化输出（`--json`）

- 所有命令原生支持 `--json`（可放在命令行任意位置，如 `--json status` 或 `status --json`）。
- 开启 `--json` 后，**stdout 永远只输出一个严格 JSON 文档**（成功、dry-run 预览、失败错误都是如此），可以直接 `json.loads` / `ConvertFrom-Json`。
- 日志、警告、进度信息一律输出到 **stderr**，不会污染 stdout。
- 不加 `--json` 时输出简短中文人类可读文本；出错时错误信息写到 stderr。

成功信封（通用字段）：

```json
{
  "ok": true,
  "command": "version",
  "version": "2.0.0"
}
```

失败信封（任意退出码非 0）：

```json
{
  "ok": false,
  "command": "config set",
  "exit_code": 3,
  "error": {
    "code": "CONFIRM_REQUIRED",
    "message": "`config set` 会修改系统状态，必须先用 --dry-run 预览，确认后追加 --confirm 执行",
    "details": {
      "dry_run_available": true,
      "requires_confirm": true,
      "hint": "先运行 `config set ... --dry-run --json` 预览，确认后追加 `--confirm`"
    }
  }
}
```

### 2. 写操作防呆护栏（`--dry-run` / `--confirm`）

- **只读命令**（`status`、`device`、`doctor`、`config show`、`config validate`、`autostart status`、`tray status`、`logs`、`version`、`schema`）没有任何副作用，AI 可以自由调用。
- **写操作**（`config set`、`autostart enable/disable`、`push test`、`tray start/stop`）全部支持 `--dry-run`：返回「将影响什么」的 JSON 预览（`dry_run: true`、`applied: false`），**绝不产生副作用**。
- 写操作真正执行时必须显式传入 `--confirm`；未传且未用 `--dry-run` 时以退出码 `3`（`CONFIRM_REQUIRED`）拒绝，不会改动任何状态。
- 同时传入 `--dry-run` 与 `--confirm` 时，`--dry-run` 优先，依然不产生副作用。

### 3. 语义化退出码

见下方[退出码表](#退出码)。AI 可直接按退出码分支处理，无需解析错误文本。

### 4. 独立文档随开发强制同步

本文件由 `tests/test_docs_sync.py` 自动核对，校验项包括：

- 命令清单与 `schema --json` 中实际注册的子命令一一对应；
- 每个命令的「读写 / 需要 `--confirm` / 支持 `--dry-run`」与代码定义一致；
- 每个命令的参数表（参数名、类型、是否必填、默认值）与代码定义一致；
- 本文档中所有 `json` 代码块都是合法 JSON；
- 错误码表覆盖 `src/cli.py` 中实际使用的全部 `error.code`；
- `AGENT.md` 覆盖全部命令并指向本文件。

---

## 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 成功 |
| `1` | 未预期的内部错误 |
| `2` | 参数或 Schema 校验错误 |
| `3` | 需要人工确认，或存在冲突 |
| `4` | 资源离线 / 不存在 |
| `5` | I/O 或外部操作失败 |

## 错误码

| 错误码（`error.code`） | 退出码 | 触发场景 |
| --- | --- | --- |
| `INVALID_ARGS` | `2` | 未知命令 / 未知参数 / 缺少子命令 / 参数类型错误 |
| `INVALID_VALUE` | `2` | 参数取值越界或格式不对（如 `--timeout 0`、`low_threshold 250`） |
| `INVALID_CONFIG_KEY` | `2` | `config set` 的配置项名不在允许清单内 |
| `CONFIG_INVALID` | `2` | `config.json` 无法解析、顶层不是对象，或已存在不符合 Schema 的字段 |
| `CONFIG_SCHEMA_ERROR` | `2` | `config validate` 发现配置项类型 / 范围 / 枚举不合法 |
| `CONFIRM_REQUIRED` | `3` | 写操作未带 `--confirm` 且未使用 `--dry-run` |
| `ALREADY_RUNNING` | `3` | `tray start` 时托盘已经在运行 |
| `DEVICE_NOT_FOUND` | `4` | 未找到匹配 `3554:F55D` / UsagePage `FF02` 的接收器接口 |
| `NO_RESPONSE` | `4` | 接收器已找到，但在超时时间内未收到电量应答（鼠标休眠 / 设备异常） |
| `TRAY_NOT_RUNNING` | `4` | `tray stop` 时没有正在运行的托盘窗口 |
| `PUSH_NOT_CONFIGURED` | `4` | `push test` 时 `push.target` 为空 |
| `IO_ERROR` | `5` | 配置文件 / 日志读写失败、注册表读写失败、进程启动或消息投递失败 |
| `PUSH_FAILED` | `5` | 推送请求网络错误或 HTTP 错误 |
| `START_FAILED` | `5` | 托盘进程已创建，但 5 秒内未出现托盘窗口 |
| `STOP_TIMEOUT` | `5` | 已发送退出请求，但托盘 5 秒内未退出 |
| `INTERNAL_ERROR` | `1` | 未捕获的异常（同时写入 `tray.log`） |

## 全局选项

| 选项 | 说明 |
| --- | --- |
| `--json` | 输出严格 JSON 到 stdout；可放在命令行任意位置；日志与警告走 stderr |
| `-h` / `--help` | 显示帮助（退出码 `0`） |

> 不带任何参数运行 `MouseBatteryTray.exe` 会启动托盘 GUI（兼容双击）；带 `--json` 但不带子命令时返回退出码 `2`。

---

## 命令总览

| 命令 | 读写 | 需要 `--confirm` | 支持 `--dry-run` | 说明 |
| --- | --- | --- | --- | --- |
| `status` | 只读 | 否 | 否 | 读取一次鼠标电量 |
| `device` | 只读 | 否 | 否 | 列出匹配的接收器 HID 接口路径 |
| `doctor` | 只读 | 否 | 否 | 环境自检（配置、设备、托盘、自启、日志） |
| `config show` | 只读 | 否 | 否 | 显示生效配置与来源（不创建文件） |
| `config validate` | 只读 | 否 | 否 | 按 Schema 校验 `config.json` |
| `config set` | 写 | 是 | 是 | 修改一个配置项并原子写回 |
| `autostart status` | 只读 | 否 | 否 | 查询开机自启状态 |
| `autostart enable` | 写 | 是 | 是 | 开启开机自启（写 HKCU Run） |
| `autostart disable` | 写 | 是 | 是 | 关闭开机自启（删 HKCU Run） |
| `push test` | 写 | 是 | 是 | 发送一条测试推送（外部副作用） |
| `tray status` | 只读 | 否 | 否 | 查询托盘进程是否运行及 PID |
| `tray start` | 写 | 是 | 是 | 启动托盘程序 |
| `tray stop` | 写 | 是 | 是 | 请求托盘程序退出 |
| `logs` | 只读 | 否 | 否 | 读取 `tray.log` 末尾若干行 |
| `version` | 只读 | 否 | 否 | 显示版本信息 |
| `schema` | 只读 | 否 | 否 | 输出机器可读的命令清单与退出码 |

---

## 命令详解

### `status`

读取一次鼠标电量（只读，不修改鼠标或程序状态）。会与接收器进行私有 HID 通信，默认最多等待 9 秒。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--timeout` | float | 否 | `9.0` | 等待电量应答的最长秒数（1~60） |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

成功输出示例：

```json
{
  "ok": true,
  "command": "status",
  "percent": 55,
  "charging": false,
  "charging_text": "电池供电",
  "voltage_mv": 3901,
  "voltage_v": 3.901,
  "is_low": false,
  "low_threshold": 20,
  "device": "\\\\?\\hid#vid_3554&pid_f55d&mi_01&col05#7&e5301c&0&0004#{4d1e55b2-f16f-11cf-88cb-001111000030}",
  "raw_hex": "08 04 00 00 00 02 37 00 0f 3d 00 00 00 00 00 00 c4",
  "read_at": "2026-12-16T01:02:31+08:00"
}
```

- 退出码 `0`：成功；`2`：`--timeout` 不合法；`4`：`DEVICE_NOT_FOUND`（未找到接收器）或 `NO_RESPONSE`（超时 / 鼠标休眠 / 读取异常）。
- `is_low` 由当前配置的 `low_threshold` 计算，配置损坏时回退默认阈值 20，不影响本次读取。

### `device`

列出所有匹配目标接收器（VID `3554` / PID `F55D` / UsagePage `FF02`）的 HID 接口路径（只读）。未找到时退出码 `4`。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

```json
{
  "ok": true,
  "command": "device",
  "devices": [
    "\\\\?\\hid#vid_3554&pid_f55d&mi_01&col05#7&e5301c&0&0004#{4d1e55b2-f16f-11cf-88cb-001111000030}"
  ],
  "count": 1,
  "vid": "3554",
  "pid": "F55D",
  "usage_page": "FF02"
}
```

### `doctor`

环境自检（只读）：检查配置文件、接收器接口、托盘进程、开机自启与日志。**只要命令本身执行成功就以退出码 `0` 返回**，问题列表放在 `problems` 字段，便于 AI 一次性拿到完整诊断结果。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

```json
{
  "ok": true,
  "command": "doctor",
  "version": "2.0.0",
  "healthy": false,
  "problems": [
    "config",
    "device"
  ],
  "checks": {
    "config": {
      "ok": false,
      "exists": true,
      "source": "file",
      "valid": false,
      "path": "C:\\Users\\alice\\MouseBatteryTray\\config.json",
      "errors": [
        {
          "path": "poll_seconds",
          "message": "应在 10..86400 之间（当前: 5）"
        }
      ],
      "warnings": []
    },
    "device": {
      "ok": false,
      "count": 0,
      "paths": [],
      "vid": "3554",
      "pid": "F55D",
      "usage_page": "FF02"
    },
    "tray": {
      "ok": true,
      "running": false,
      "pid": null,
      "hwnd": null
    },
    "autostart": {
      "ok": true,
      "enabled": true,
      "value": "\"C:\\Users\\alice\\MouseBatteryTray\\MouseBatteryTray.exe\"",
      "registry_path": "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\MouseBatteryTray"
    },
    "log": {
      "ok": true,
      "path": "C:\\Users\\alice\\MouseBatteryTray\\tray.log",
      "exists": true,
      "bytes": 314164
    }
  }
}
```

`problems` 可能包含：`config`、`device`、`tray`、`autostart`、`log`。`tray.running` 为 `false` 不算问题（只是当前未运行）。

### `config show`

显示生效配置（默认值 + `config.json` 合并结果）与来源（只读，**不会创建** `config.json`）。配置文件损坏或不符合 Schema 时退出码 `2`。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

```json
{
  "ok": true,
  "command": "config show",
  "config": {
    "poll_seconds": 60,
    "low_threshold": 20,
    "notify_low": true,
    "notify_on_charging": false,
    "push": {
      "enabled": false,
      "provider": "wecom",
      "target": "",
      "on_low": true,
      "min_interval_minutes": 30
    }
  },
  "source": "defaults",
  "exists": false,
  "config_path": "C:\\Users\\alice\\MouseBatteryTray\\config.json",
  "warnings": []
}
```

### `config validate`

按 Schema 校验 `config.json`（只读）。合法时退出码 `0`（未知字段只产生 `warnings`）；不合法时退出码 `2`、`error.code` 为 `CONFIG_SCHEMA_ERROR`，错误明细在 `error.details.errors`。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

```json
{
  "ok": true,
  "command": "config validate",
  "valid": true,
  "exists": true,
  "path": "C:\\Users\\alice\\MouseBatteryTray\\config.json",
  "errors": [],
  "warnings": []
}
```

校验失败时的输出示例：

```json
{
  "ok": false,
  "command": "config validate",
  "exit_code": 2,
  "error": {
    "code": "CONFIG_SCHEMA_ERROR",
    "message": "config.json 校验失败：1 个错误",
    "details": {
      "config_path": "C:\\Users\\alice\\MouseBatteryTray\\config.json",
      "errors": [
        {
          "path": "poll_seconds",
          "message": "应在 10..86400 之间（当前: 5）"
        }
      ],
      "warnings": []
    }
  }
}
```

配置项 Schema：

| 配置项 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `poll_seconds` | int | `10..86400` | 轮询间隔（秒） |
| `low_threshold` | int | `1..99` | 低电量提醒阈值（%） |
| `notify_low` | bool | `true` / `false` | 低电量时是否弹系统气泡 |
| `notify_on_charging` | bool | `true` / `false` | 开始充电时是否弹系统气泡 |
| `push.enabled` | bool | `true` / `false` | 是否开启推送 |
| `push.provider` | string | `wecom` / `serverchan` / `pushplus` / `custom` | 推送渠道 |
| `push.target` | string | 任意字符串（空串表示未配置） | Webhook 地址 / SendKey / token |
| `push.on_low` | bool | `true` / `false` | 是否低电量时推送 |
| `push.min_interval_minutes` | int | `1..1440` | 两次推送的最小间隔（分钟） |

### `config set`

修改一个配置项，保留文件中其他未知字段，原子写回 `config.json`（先写 `.tmp` 再替换）。写操作需要 `--confirm`；`--dry-run` 只返回改动预览。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `key` | positional | 是 | — | 配置项路径，如 `low_threshold` 或 `push.enabled` |
| `value` | positional | 是 | — | 新值（整数 / `true` / `false` / 字符串；布尔也接受 `1/0/yes/no/on/off`，整数支持 `0x` 十六进制） |
| `--dry-run` | flag | 否 | `false` | 只输出将产生的影响预览，不产生任何副作用；优先级高于 `--confirm` |
| `--confirm` | flag | 否 | `false` | 确认执行写操作；未提供且未使用 `--dry-run` 时以退出码 `3` 拒绝 |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

`--dry-run` 输出示例：

```json
{
  "ok": true,
  "command": "config set",
  "dry_run": true,
  "applied": false,
  "requires_confirm": true,
  "config_path": "C:\\Users\\alice\\MouseBatteryTray\\config.json",
  "changed": true,
  "change": {
    "key": "low_threshold",
    "before": 20,
    "before_in_file": true,
    "effective_before": 20,
    "after": 25,
    "changed": true
  },
  "effective_after": {
    "poll_seconds": 60,
    "low_threshold": 25,
    "notify_low": true,
    "notify_on_charging": false,
    "push": {
      "enabled": false,
      "provider": "wecom",
      "target": "",
      "on_low": true,
      "min_interval_minutes": 30
    }
  }
}
```

`--confirm` 输出示例：

```json
{
  "ok": true,
  "command": "config set",
  "dry_run": false,
  "applied": true,
  "config_path": "C:\\Users\\alice\\MouseBatteryTray\\config.json",
  "changed": true,
  "change": {
    "key": "low_threshold",
    "before": 20,
    "before_in_file": true,
    "effective_before": 20,
    "after": 25,
    "changed": true
  },
  "effective": {
    "poll_seconds": 60,
    "low_threshold": 25,
    "notify_low": true,
    "notify_on_charging": false,
    "push": {
      "enabled": false,
      "provider": "wecom",
      "target": "",
      "on_low": true,
      "min_interval_minutes": 30
    }
  }
}
```

- 错误：`2`（`INVALID_CONFIG_KEY` / `INVALID_VALUE` / `CONFIG_INVALID`）、`3`（`CONFIRM_REQUIRED`）、`5`（`IO_ERROR` 写文件失败）。
- 幂等：重复设置相同值时 `changed: false`，不会重写文件。
- 已存在的 `config.json` 如果不合法，`--dry-run` 与 `--confirm` 都会以 `CONFIG_INVALID`（退出码 2）拒绝，避免覆盖损坏的文件。

### `autostart status`

查询当前用户的开机自启状态（只读，读取 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\MouseBatteryTray`）。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

```json
{
  "ok": true,
  "command": "autostart status",
  "enabled": true,
  "value": "\"C:\\Users\\alice\\MouseBatteryTray\\MouseBatteryTray.exe\"",
  "registry_path": "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\MouseBatteryTray"
}
```

### `autostart enable`

开启开机自启，把启动命令写入 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\MouseBatteryTray`。写操作需要 `--confirm`。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--dry-run` | flag | 否 | `false` | 只输出将产生的影响预览，不产生任何副作用；优先级高于 `--confirm` |
| `--confirm` | flag | 否 | `false` | 确认执行写操作；未提供且未使用 `--dry-run` 时以退出码 `3` 拒绝 |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

`--dry-run` 输出示例：

```json
{
  "ok": true,
  "command": "autostart enable",
  "dry_run": true,
  "applied": false,
  "requires_confirm": true,
  "registry_path": "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\MouseBatteryTray",
  "before": {
    "enabled": false,
    "value": null
  },
  "after": {
    "enabled": true,
    "value": "\"C:\\Users\\alice\\MouseBatteryTray\\MouseBatteryTray.exe\""
  },
  "changed": true
}
```

`--confirm` 输出示例：

```json
{
  "ok": true,
  "command": "autostart enable",
  "dry_run": false,
  "applied": true,
  "registry_path": "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\MouseBatteryTray",
  "enabled": true,
  "value": "\"C:\\Users\\alice\\MouseBatteryTray\\MouseBatteryTray.exe\"",
  "changed": true
}
```

- 错误：`3`（`CONFIRM_REQUIRED`）、`5`（`IO_ERROR` 注册表读写失败）。

### `autostart disable`

关闭开机自启（删除 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\MouseBatteryTray`）。原本未开启时 `changed: false` 且不写注册表。写操作需要 `--confirm`。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--dry-run` | flag | 否 | `false` | 只输出将产生的影响预览，不产生任何副作用；优先级高于 `--confirm` |
| `--confirm` | flag | 否 | `false` | 确认执行写操作；未提供且未使用 `--dry-run` 时以退出码 `3` 拒绝 |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

```json
{
  "ok": true,
  "command": "autostart disable",
  "dry_run": false,
  "applied": true,
  "registry_path": "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\MouseBatteryTray",
  "enabled": false,
  "value": null,
  "changed": true
}
```

### `push test`

按当前 `config.json` 的 `push` 配置发送一条测试消息（会真实联网，属于外部副作用）。写操作需要 `--confirm`；`--dry-run` 只返回请求预览，且 URL 与请求体中的密钥 / token 均已替换为 `***`。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--text` | str | 否 | — | 自定义测试消息内容（不能为空白；默认发送内置测试文案） |
| `--dry-run` | flag | 否 | `false` | 只输出将产生的影响预览，不产生任何副作用；优先级高于 `--confirm` |
| `--confirm` | flag | 否 | `false` | 确认执行写操作；未提供且未使用 `--dry-run` 时以退出码 `3` 拒绝 |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

`--dry-run` 输出示例（`wecom` 渠道）：

```json
{
  "ok": true,
  "command": "push test",
  "dry_run": true,
  "applied": false,
  "requires_confirm": true,
  "provider": "wecom",
  "target": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=***",
  "text": "这是一条测试消息：One's Member G1 电量托盘工作正常。",
  "request": {
    "provider": "wecom",
    "url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=***",
    "content_type": "application/json",
    "body": {
      "msgtype": "text",
      "text": {
        "content": "这是一条测试消息：One's Member G1 电量托盘工作正常。"
      }
    }
  }
}
```

`--confirm` 输出示例：

```json
{
  "ok": true,
  "command": "push test",
  "dry_run": false,
  "applied": true,
  "provider": "wecom",
  "target": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=***",
  "text": "这是一条测试消息：One's Member G1 电量托盘工作正常。",
  "sent": true,
  "response": "{\"errcode\":0,\"errmsg\":\"ok\"}"
}
```

- 错误：`2`（`INVALID_VALUE` 文案为空 / `CONFIG_INVALID` 配置非法）、`3`（`CONFIRM_REQUIRED`）、`4`（`PUSH_NOT_CONFIGURED` 未填 `push.target`）、`5`（`PUSH_FAILED` 网络或 HTTP 失败）。
- `push test` 不要求 `push.enabled` 为 `true`，方便先验证渠道是否可用。

### `tray status`

查询托盘窗口是否在运行及对应 PID（只读）。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

```json
{
  "ok": true,
  "command": "tray status",
  "running": true,
  "pid": 30220,
  "hwnd": 658492
}
```

### `tray start`

以分离进程方式启动托盘程序（写操作，需要 `--confirm`）。已在运行时不重复启动，返回退出码 `3`（`ALREADY_RUNNING`）。启动后最多等待 5 秒确认托盘窗口出现。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--dry-run` | flag | 否 | `false` | 只输出将产生的影响预览，不产生任何副作用；优先级高于 `--confirm` |
| `--confirm` | flag | 否 | `false` | 确认执行写操作；未提供且未使用 `--dry-run` 时以退出码 `3` 拒绝 |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

`--dry-run` 输出示例：

```json
{
  "ok": true,
  "command": "tray start",
  "dry_run": true,
  "applied": false,
  "requires_confirm": true,
  "running": false,
  "pid": null,
  "would_start": true,
  "launch_command": [
    "C:\\Users\\alice\\MouseBatteryTray\\MouseBatteryTray.exe"
  ],
  "cwd": "C:\\Users\\alice\\MouseBatteryTray"
}
```

`--confirm` 输出示例：

```json
{
  "ok": true,
  "command": "tray start",
  "dry_run": false,
  "applied": true,
  "started": true,
  "pid": 4321,
  "process_pid": 555,
  "running": true
}
```

- 错误：`3`（`CONFIRM_REQUIRED` / `ALREADY_RUNNING`）、`5`（`IO_ERROR` 进程创建失败 / `START_FAILED` 5 秒内未出现托盘窗口）。

### `tray stop`

向正在运行的托盘窗口投递 `WM_CLOSE` 请求其退出，最多等待 5 秒确认窗口消失（写操作，需要 `--confirm`）。未运行时返回退出码 `4`（`TRAY_NOT_RUNNING`）。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--dry-run` | flag | 否 | `false` | 只输出将产生的影响预览，不产生任何副作用；优先级高于 `--confirm` |
| `--confirm` | flag | 否 | `false` | 确认执行写操作；未提供且未使用 `--dry-run` 时以退出码 `3` 拒绝 |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

`--dry-run` 输出示例：

```json
{
  "ok": true,
  "command": "tray stop",
  "dry_run": true,
  "applied": false,
  "requires_confirm": true,
  "running": true,
  "pid": 4321,
  "would_stop": true
}
```

`--confirm` 输出示例：

```json
{
  "ok": true,
  "command": "tray stop",
  "dry_run": false,
  "applied": true,
  "stopped": true,
  "pid": 4321
}
```

- 错误：`3`（`CONFIRM_REQUIRED`）、`4`（`TRAY_NOT_RUNNING`）、`5`（`IO_ERROR` 消息投递失败 / `STOP_TIMEOUT` 5 秒内未退出）。

### `logs`

读取 `tray.log` 最后 N 行（只读）。日志文件不存在或为空时返回空列表且退出码 `0`。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--lines` | int | 否 | `50` | 返回的末尾行数（1~1000） |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

```json
{
  "ok": true,
  "command": "logs",
  "path": "C:\\Users\\alice\\MouseBatteryTray\\tray.log",
  "exists": true,
  "bytes": 1731,
  "lines": [
    "2026-12-16 01:02:00 启动 MouseBatteryTray v2.0.0 pid=4321",
    "2026-12-16 01:02:01 NIM_ADD ret=1"
  ],
  "count": 2
}
```

- 错误：`2`（`INVALID_VALUE` `--lines` 越界）、`5`（`IO_ERROR` 读取失败）。

### `version`

显示版本与运行环境信息（只读）。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

```json
{
  "ok": true,
  "command": "version",
  "name": "MouseBatteryTray",
  "version": "2.0.0",
  "python": "3.13.14",
  "platform": "win32",
  "frozen": false
}
```

### `schema`

输出机器可读的命令清单：每个命令的路径、说明、读写属性、`--confirm` / `--dry-run` 要求、参数表、全局选项与退出码（只读）。AI 可以先调用它再做规划，无需解析本 Markdown 文件。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--json` | flag | 否 | `false` | 全局选项：输出严格 JSON 到 stdout |

```json
{
  "ok": true,
  "command": "schema",
  "name": "MouseBatteryTray",
  "version": "2.0.0",
  "global_options": [
    {
      "name": "--json",
      "type": "boolean",
      "help": "输出严格 JSON 到 stdout（可放在命令行任意位置）；日志与警告走 stderr"
    }
  ],
  "exit_codes": [
    {
      "code": 0,
      "meaning": "成功"
    },
    {
      "code": 2,
      "meaning": "参数或 Schema 校验错误"
    },
    {
      "code": 3,
      "meaning": "需要人工确认，或存在冲突"
    },
    {
      "code": 4,
      "meaning": "资源离线 / 不存在"
    },
    {
      "code": 5,
      "meaning": "I/O 或外部操作失败"
    }
  ],
  "commands": [
    {
      "command": "config set",
      "path": [
        "config",
        "set"
      ],
      "summary": "修改一个配置项并原子写回 config.json（写操作，需 --confirm）",
      "mutating": true,
      "requires_confirm": true,
      "supports_dry_run": true,
      "args": [
        {
          "name": "key",
          "kind": "positional",
          "type": "positional",
          "required": true,
          "default": null,
          "metavar": "KEY",
          "help": "配置项路径，如 low_threshold 或 push.enabled"
        }
      ]
    }
  ]
}
```

---

## 典型 AI 组合工作流

### 工作流 1：巡检鼠标状态并按需充电

思路：`doctor --json` 确认环境 → `status --json` 读电量 → 按 `is_low` 与退出码分支处理。

```powershell
MouseBatteryTray.exe doctor --json
MouseBatteryTray.exe status --json
```

`status` 返回的 `percent`/`charging`/`is_low` 示例：

```json
{
  "ok": true,
  "command": "status",
  "percent": 12,
  "charging": false,
  "charging_text": "电池供电",
  "voltage_mv": 3680,
  "voltage_v": 3.68,
  "is_low": true,
  "low_threshold": 20,
  "device": "\\\\?\\hid#vid_3554&pid_f55d&mi_01&col05#7&e5301c&0&0004#{4d1e55b2-f16f-11cf-88cb-001111000030}",
  "raw_hex": "08 04 00 00 00 02 0c 00 0e 60 00 00 00 00 00 00 d0",
  "read_at": "2026-12-16T01:02:31+08:00"
}
```

分支建议：

- 退出码 `0` 且 `is_low: true` → 提醒用户充电；需要远程通知时走工作流 3。
- 退出码 `4`（`DEVICE_NOT_FOUND` / `NO_RESPONSE`）→ 提示检查 USB 接收器或移动鼠标唤醒；再跑 `doctor --json` 与 `logs --json` 收集证据。
- 退出码 `2` → 参数写错，按 `error.message` 修正命令后再试。

### 工作流 2：安全修改低电量阈值（预览 → 确认 → 校验）

```powershell
MouseBatteryTray.exe config show --json
MouseBatteryTray.exe config set low_threshold 25 --dry-run --json
MouseBatteryTray.exe config set low_threshold 25 --confirm --json
MouseBatteryTray.exe config validate --json
```

AI 判断规则：

1. `--dry-run` 退出码 `0` 且 `changed: true` 时，把 `change.before` / `change.after` 展示给用户确认；
2. 用户确认后才执行带 `--confirm` 的同一命令；
3. 若缺少 `--confirm`，程序固定返回退出码 `3`（`CONFIRM_REQUIRED`），并给出 `hint`，不会写入文件；
4. 修改后跑 `config validate --json` 确认退出码为 `0`。托盘每轮轮询会热加载配置，也可执行工作流 5 重启托盘立即生效。

### 工作流 3：验证推送渠道（不泄露密钥）

```powershell
MouseBatteryTray.exe push test --dry-run --json
MouseBatteryTray.exe push test --confirm --text "测试：鼠标电量推送已打通" --json
```

- 退出码 `4`（`PUSH_NOT_CONFIGURED`）→ 用 `config set push.target <地址> --dry-run --json` / `--confirm` 先配置渠道；
- 退出码 `5`（`PUSH_FAILED`）→ 查看 `error.details.response` 中的网络错误并提示用户；
- `--dry-run` 与 `--confirm` 输出中的 `target`、`request.url`、`request.body.token` 均已脱敏为 `***`，可安全写入日志或展示给用户。

### 工作流 4：开机自启管理

```powershell
MouseBatteryTray.exe autostart status --json
MouseBatteryTray.exe autostart enable --dry-run --json
MouseBatteryTray.exe autostart enable --confirm --json
```

关闭自启同理，把 `enable` 换成 `disable`。`changed: false` 表示已是目标状态，无需重试。

### 工作流 5：重启托盘（例如配置未生效或托盘异常）

```powershell
MouseBatteryTray.exe tray status --json
MouseBatteryTray.exe tray stop --confirm --json
MouseBatteryTray.exe tray start --confirm --json
MouseBatteryTray.exe tray status --json
MouseBatteryTray.exe logs --lines 20 --json
```

- `tray stop` 返回 `4`（`TRAY_NOT_RUNNING`）可直接继续 `tray start`；
- `tray start` 返回 `3`（`ALREADY_RUNNING`）说明托盘已在运行，无需再启动；
- 重启后通过 `tray status` 的 `running: true` 与 `logs` 中的 `NIM_ADD ret=1` 确认托盘图标已就绪。

### 工作流 6：故障诊断

```powershell
MouseBatteryTray.exe doctor --json
MouseBatteryTray.exe device --json
MouseBatteryTray.exe logs --lines 50 --json
```

按 `doctor` 的 `problems` 数组逐项处理：`config` → 按 `checks.config.errors` 修复配置；`device` → 检查接收器与 USB 口；`autostart` → 查看注册表错误；`log` → 检查文件权限。整个诊断过程只读，不会修改系统。
