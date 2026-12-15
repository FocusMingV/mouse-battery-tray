# AGENT.md — 给 AI Agent 的操作说明

这个项目（MouseBatteryTray）自带一套 **AI-First CLI**：不需要 MCP，只要调用可执行文件并解析 `--json` 输出即可。完整参数表、JSON 示例与错误码见 [`docs/CLI_REFERENCE.md`](docs/CLI_REFERENCE.md)；机器可读的命令清单用 `schema --json` 获取。

## 适用设备（写文案 / 向用户转述时使用）

- **鼠标**：One's Member G1（1号会员店自有品牌，轻量化 PAW3395 三模无线鼠标，黑色）
- **取数通道**：只通过随附的 COMPX 2.4G USB 接收器读取（`VID 3554` / `PID F55D`，HID Usage Page `0xFF02`）；蓝牙模式电量由 Windows 系统显示，有线模式无需电量
- 程序界面自身的提示文案保持泛称「无线鼠标电量」；需要写出具体型号时，以本节信息为准，不要把型号硬编码进程序输出

```powershell
MouseBatteryTray.exe schema --json     # 先拿机器可读清单（最可靠）
python src\cli.py schema --json        # 源码运行方式
```

## 必须遵守的规则

1. **先看清单再行动**：不确定参数时运行 `schema --json`（或 `--help`），不要猜测未声明的参数。
2. **stdout 只放结果，stderr 放日志**：加 `--json` 后 stdout 永远是一个合法 JSON 文档（成功、dry-run 预览、失败错误都一样）；警告和进度在 stderr，不要把它们当 JSON 解析。
3. **写操作先预览、再确认**：
   - 只读命令可以直接调用：`status`、`device`、`doctor`、`config show`、`config validate`、`autostart status`、`tray status`、`logs`、`version`、`schema`。
   - 写命令必须带 `--dry-run` 生成预览，把 `change` / `before` / `after` 展示给用户确认后，再追加 `--confirm` 执行；`--dry-run` 优先于 `--confirm`，永远不会产生副作用。
   - 未带 `--confirm` 的写操作固定返回退出码 `3`（`CONFIRM_REQUIRED`）。
4. **按退出码分支，而不是匹配错误文本**。
5. **密钥脱敏**：`push test` 的 `--dry-run` 输出已经把 `target` / URL / token 替换为 `***`，可放心展示；不要把真实 `config.json` 的 `push.target` 发到公开渠道。

## 退出码

| 退出码 | 含义 | 典型 `error.code` |
| --- | --- | --- |
| `0` | 成功 | — |
| `1` | 未预期的内部错误 | `INTERNAL_ERROR` |
| `2` | 参数或 Schema 校验错误 | `INVALID_ARGS`、`INVALID_VALUE`、`INVALID_CONFIG_KEY`、`CONFIG_INVALID`、`CONFIG_SCHEMA_ERROR` |
| `3` | 需要人工确认，或存在冲突 | `CONFIRM_REQUIRED`、`ALREADY_RUNNING` |
| `4` | 资源离线 / 不存在 | `DEVICE_NOT_FOUND`、`NO_RESPONSE`、`TRAY_NOT_RUNNING`、`PUSH_NOT_CONFIGURED` |
| `5` | I/O 或外部操作失败 | `IO_ERROR`、`PUSH_FAILED`、`START_FAILED`、`STOP_TIMEOUT` |

## 命令速查

| 命令 | 读写 | 说明 |
| --- | --- | --- |
| `status` | 只读 | 读取一次电量（`percent`、`charging`、`voltage_mv`、`is_low`；`--timeout` 1~60 秒） |
| `device` | 只读 | 列出匹配的接收器 HID 接口路径 |
| `doctor` | 只读 | 环境自检，`problems` 列出异常项；始终以 0 退出 |
| `config show` | 只读 | 显示生效配置；不会创建 `config.json` |
| `config validate` | 只读 | 校验配置 Schema；无效时退出码 2 |
| `config set` | 写 | `config set <KEY> <VALUE>`，需 `--dry-run` / `--confirm` |
| `autostart status` | 只读 | 查询开机自启状态 |
| `autostart enable` | 写 | 开启开机自启，需 `--confirm` |
| `autostart disable` | 写 | 关闭开机自启，需 `--confirm` |
| `push test` | 写 | 发送测试推送（`--text` 自定义文案），需 `--confirm` |
| `tray status` | 只读 | 托盘进程是否运行及 PID |
| `tray start` | 写 | 以分离进程启动托盘，需 `--confirm` |
| `tray stop` | 写 | 请求托盘退出，需 `--confirm` |
| `logs` | 只读 | 读取 `tray.log` 末尾 N 行（`--lines` 1~1000） |
| `version` | 只读 | 版本与运行环境 |
| `schema` | 只读 | 机器可读的命令清单与退出码 |

## 常见工作流

### 查电量并处理异常

```powershell
MouseBatteryTray.exe status --json
```

- 退出码 `0`：读取 `percent`、`charging`、`is_low`；`is_low: true` 时提醒用户充电。
- 退出码 `4`：先跑 `MouseBatteryTray.exe doctor --json` 和 `MouseBatteryTray.exe logs --lines 50 --json` 收集诊断信息，再提示检查接收器或移动鼠标唤醒。

### 修改配置（预览 → 确认 → 校验）

```powershell
MouseBatteryTray.exe config show --json
MouseBatteryTray.exe config set low_threshold 25 --dry-run --json
MouseBatteryTray.exe config set low_threshold 25 --confirm --json
MouseBatteryTray.exe config validate --json
```

### 配置并验证推送

```powershell
MouseBatteryTray.exe config set push.provider wecom --dry-run --json
MouseBatteryTray.exe config set push.provider wecom --confirm --json
MouseBatteryTray.exe config set push.target "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=..." --confirm --json
MouseBatteryTray.exe push test --dry-run --json
MouseBatteryTray.exe push test --confirm --json
```

### 重启托盘

```powershell
MouseBatteryTray.exe tray status --json
MouseBatteryTray.exe tray stop --dry-run --json
MouseBatteryTray.exe tray stop --confirm --json
MouseBatteryTray.exe tray start --dry-run --json
MouseBatteryTray.exe tray start --confirm --json
```

## 参考

- 完整参数表、输出示例、错误码与工作流：[`docs/CLI_REFERENCE.md`](docs/CLI_REFERENCE.md)
- 文档与命令清单的一致性由 `tests/test_docs_sync.py` 强制校验，修改 CLI 后请同步更新上述两个文档并运行 `python -m unittest discover -s tests -v`。
