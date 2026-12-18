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

## 改代码指南（给其他 AI / 维护者）

### 仓库地图

| 路径 | 职责 |
| --- | --- |
| `src/cli.py` | 唯一程序入口（`MouseBatteryTray.spec` 指向它）；`COMMAND_SPECS` 是全部子命令与参数的唯一声明，`main()` 解析并分发；无参数运行时启动托盘 GUI；`_spawn_env()` 清理 PyInstaller 环境变量 |
| `src/tray_app.py` | 托盘窗口与消息循环、图标 / 悬停提示、`poll_loop` 轮询、低电量状态机、气泡与推送；配置读写（`merge_config` / `read_config_raw` / `write_config_atomic`）、开机自启注册表、单实例互斥、托盘进程探测 |
| `src/mouse_battery.py` | COMPX HID 私有协议：`build_frame` / `parse_battery_frame` 纯函数 + `MouseBattery` 会话（常驻读线程、最多等 9 秒、每 3 秒补发、`DeviceLost` 句柄自愈）+ `find_devices` |
| `src/icon.py` | 纯几何 32×32 图标渲染：`render_icon(percent, charging, offline, light)` 返回 BGRA 像素，`make_icon(...)` 生成 HICON，不依赖图片资源 |
| `src/notify.py` | 推送：`PROVIDERS` 表（`wecom` / `serverchan` / `pushplus` / `custom`）、`build_request`（纯函数，可离线预览）、`send_request`、`redact_target` |
| `tests/test_core.py` | 协议编解码、图标渲染、推送载荷单元测试 |
| `tests/test_cli.py` | CLI 护栏、退出码、`--json` 纯度与各子命令行为（mock 文件与进程，不访问硬件） |
| `tests/test_docs_sync.py` | 命令注册表 ↔ 文档强制核对（文档过时直接失败） |
| `scripts/` | `build.ps1` 一键打包；`make_preview.py` 重新生成 `assets/preview.png` |
| `docs/CLI_REFERENCE.md` | 全部命令的参数表、JSON 示例、错误码与 AI 工作流（权威参考） |

### 修改时必须保持的约束

- 仅支持 Windows，仅用 Python 标准库，不引入第三方运行时依赖。
- 不修改厂商设备设置，只发送电量查询帧。接收器静置会休眠，**不要缩短轮询 / 补发间隔**（高频轮询会让它彻底不应答）；当前策略是等 9 秒、每 3 秒补发、10 分钟内沿用旧读数并标注时间。
- 程序界面文案保持泛称「无线鼠标电量」；具体型号（One's Member G1）只写在 `AGENT.md` / `README.md`，不要硬编码进 `APP_NAME` 或提示文案。
- 改 CLI：先改 `COMMAND_SPECS` 与对应处理函数，再同步 `docs/CLI_REFERENCE.md` 的参数表 / JSON 示例和 `AGENT.md` 的命令速查，否则 `test_docs_sync.py` 失败。
- 改图标、推送文案或配置默认值时，同步检查 `scripts/make_preview.py`、文档示例与单测期望值。
- 运行时文件（`config.json`、`tray.log`、`*.exe`、`build/`、`dist/`）已在 `.gitignore` 中，不要提交。

### 本地验证与打包

```powershell
python -m unittest discover -s tests -v          # 当前 92 项测试，不访问硬件
python src\cli.py status --timeout 12 --json     # 实机读取一次电量（需插接收器）
python scripts\make_preview.py                   # 重新生成图标预览 assets/preview.png
```

打包（需先 `pip install pyinstaller`）：

```powershell
python -m PyInstaller --noconfirm --clean MouseBatteryTray.spec
```

替换根目录 `MouseBatteryTray.exe` 前先停掉托盘（文件被占用）：`MouseBatteryTray.exe tray stop --confirm --json`；替换后再 `MouseBatteryTray.exe tray start --confirm --json`。

## 参考

- 完整参数表、输出示例、错误码与工作流：[`docs/CLI_REFERENCE.md`](docs/CLI_REFERENCE.md)
- 项目介绍、协议原理、配置与构建：[`README.md`](README.md)
- 文档与命令清单的一致性由 `tests/test_docs_sync.py` 强制校验，修改 CLI 后请同步更新上述文档并运行 `python -m unittest discover -s tests -v`。
