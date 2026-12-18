# One's Member G1 电量托盘 · MouseBatteryTray

> 专为 **One's Member G1**（1号会员店 · 轻量化 PAW3395 三模无线鼠标，黑色）做的 Windows 系统托盘小工具：通过随鼠标附带的 **COMPX 2.4G 接收器**实时显示电量。纯 Python 标准库实现，零第三方依赖，自带矢量图标、低电量提醒与微信推送，并提供 **AI Agent 友好的命令行接口**（`--json` / `--dry-run` / `--confirm` / 语义化退出码）。

![图标预览：上排浅色任务栏，下排深色任务栏，依次为 100% / 75% / 45% / 25% / 15% 充电中 / 8% 低电量 / 离线](assets/preview.png)

*A tiny Windows tray app for the **One's Member G1** (1号会员店, lightweight PAW3395 tri-mode wireless mouse) that reads its battery level through the bundled COMPX 2.4G USB receiver (USB `VID:PID = 3554:F55D`, HID usage page `0xFF02`) by speaking the vendor's private HID protocol directly. Pure Python standard library, no dependencies. MIT licensed.*

---

## 特性

- **托盘常驻极简圆角电池图标**：横向圆角胶囊外壳 + 淡磨砂底槽 + 从左向右圆角微渐变填充；低眩光语义配色（翡翠绿 / 暖琥珀 / 珊瑚橙 / 绯红），充电时叠加居中极简闪电，找不到接收器时显示石板灰轮廓 + 圆头斜杠；描边与配色随系统深浅主题自动微调
- **信息一目了然**：悬停看百分比 + 电压 + 充电状态；左键弹详情气泡
- **低电量提醒**：低于阈值弹系统气泡，可选同时推送到微信（企业微信群机器人 / Server酱 / PushPlus / 自定义 Webhook），带防刷屏间隔
- **配置简单**：`config.json` 一个文件，改完在托盘右键「立即刷新」或等下一轮轮询自动生效
- **开机自启**：右键菜单一键勾选（写入当前用户 `Run` 注册表项）
- **轻量无依赖**：不需要安装厂商驱动，不修改鼠标任何设置（DPI / 宏 / 灯效都不碰）
- **原生图标渲染**：32×32 矢量几何 + 6×6 超采样抗锯齿，不依赖图片资源
- **AI 友好 CLI**：所有操作都有命令行入口，原生支持 `--json` 结构化输出、`--dry-run` / `--confirm` 写操作护栏与语义化退出码，可直接交给 AI Agent 指挥（见 [AI / 命令行调用](#ai--命令行调用agent-友好)）

## 支持设备

| 项目 | 值 |
| --- | --- |
| 适配鼠标 | One's Member G1（1号会员店自有品牌，轻量化 PAW3395 三模无线鼠标，黑色） |
| 取数通道 | 随附 COMPX 2.4G USB 接收器 |
| USB Vendor ID | `0x3554` |
| USB Product ID | `0xF55D` |
| HID Usage Page | `0xFF02` |
| 报告长度 | 17 字节输入 / 17 字节输出 |

实测设备：**One's Member G1** 鼠标 + 配套 COMPX 2.4G 接收器（系统里显示为 `vid_3554&pid_f55d&mi_01&col05`）。

> G1 是三模鼠标（蓝牙 / 2.4G / 有线），但本程序**只读取 2.4G 接收器通道**：用蓝牙模式连接时电量由 Windows 自带的蓝牙设备电量显示，用有线模式时无需电量。使用同款接收器的其他鼠标通常也能读，但未逐一验证。仅支持 Windows 10 / 11。

## 快速开始

### 方式一：下载 exe（普通用户推荐）

1. 到本仓库的 **Releases** 下载 `MouseBatteryTray.exe`（单文件，免安装，不依赖 Python）。
2. 双击运行，任务栏托盘中出现电池图标，悬停即可看到电量。
3. 首次运行会在 exe 同目录生成 `config.json`（配置）与 `tray.log`（日志）。

> 如果托盘里没看到图标：点任务栏右下角「^」展开折叠区，把电池图标拖到外面固定。

### 方式二：从源码运行

需要 Windows 10/11 + Python 3.9 及以上版本，**无需 `pip install`** 任何东西：

```powershell
git clone https://github.com/<你的用户名>/mouse-battery-tray.git
cd mouse-battery-tray
python src\tray_app.py
```

想用命令行快速确认电量（带 JSON 输出，适合脚本 / AI 调用）：

```powershell
python src\cli.py status --json
```

只想确认你的接收器能不能读到电量，也可以跑一下协议自检：

```powershell
python src\mouse_battery.py
# 设备: \\?\hid#vid_3554&pid_f55d&mi_01&col05#...
# 电量 55%  3.91 V  电池供电
# 原始应答: 08 04 00 00 00 02 37 00 0f 42 00 00 00 00 00 00 bf
```

## AI / 命令行调用（Agent 友好）

程序本身就是一套完整的 CLI：**不需要 MCP**，给 AI 看 [`AGENT.md`](AGENT.md)（或先跑 `schema --json` 拿机器可读清单），AI 就能读取电量、改配置、测推送、管自启、启停托盘。

```powershell
MouseBatteryTray.exe schema --json                                    # 机器可读的命令 / 参数 / 退出码清单
MouseBatteryTray.exe status --json                                   # 只读：读一次电量
MouseBatteryTray.exe config set low_threshold 25 --dry-run --json     # 写操作：先预览影响，无副作用
MouseBatteryTray.exe config set low_threshold 25 --confirm --json     # 确认后才真正写入
MouseBatteryTray.exe push test --dry-run --json                      # 推送预览（密钥已脱敏）
```

四条设计约定：

| 约定 | 说明 |
| --- | --- |
| 统一结构化输出 `--json` | 所有命令原生支持，stdout 只输出一个严格 JSON 文档；日志 / 警告走 stderr |
| 写操作防呆护栏 | 只读命令可自由调用；写操作全部支持 `--dry-run` 预览，必须显式传 `--confirm` 才生效，否则以退出码 `3` 拒绝 |
| 语义化退出码 | `0` 成功、`1` 内部错误、`2` 参数 / Schema 校验错误、`3` 需要人工确认或冲突、`4` 资源离线 / 不存在、`5` I/O 或外部操作失败 |
| 文档强制同步 | 全部参数、JSON 示例、错误码与 AI 工作流见 [`docs/CLI_REFERENCE.md`](docs/CLI_REFERENCE.md)；`tests/test_docs_sync.py` 会自动比对实际子命令 / 参数 / 退出码与文档，文档过时 CI 直接失败 |

> 不带任何参数运行 `MouseBatteryTray.exe`（或 `python src\cli.py`）仍然启动托盘 GUI；源码运行也可以把 `MouseBatteryTray.exe` 换成 `python src\cli.py`。

## 图标与托盘

| 状态 | 图标表现 |
| --- | --- |
| 电量 > 50% | 翡翠绿（浅色 `#16A36C` / 深色 `#22C584`） |
| 20% ~ 50% | 暖琥珀（浅色 `#E59A20` / 深色 `#F2AA2E`） |
| 10% ~ 20% | 珊瑚橙（浅色 `#E8632B` / 深色 `#F2723A`） |
| < 10% | 绯红（浅色 `#E03E49` / 深色 `#F04E59`） |
| 充电中 | 青碧绿（`#12A87B` / `#1EC290`）+ 居中极简闪电（带留白描边） |
| 未检测到 / 离线 | 石板灰空轮廓 + 圆头斜杠（与电量 0% 区分） |
| 启动读取中 | 中性空电池 + 提示「正在读取…」 |

想看高清对照图可以打开 [`assets/icon-preview.html`](assets/icon-preview.html)。

**右键菜单**

| 菜单项 | 说明 |
| --- | --- |
| 立即刷新 | 立刻读一次电量，同时重新加载 `config.json` |
| 开机自动启动 | 勾选后写入 `HKCU\...\Run`，下次开机自动运行 |
| 编辑配置文件… | 用系统默认编辑器打开 `config.json` |
| 测试微信推送 | 按当前配置发一条测试消息，验证推送是否通 |
| 退出 | 关闭程序 |

菜单顶部会显示当前电量、电压，以及「上次成功读取：x 分钟前」。

## 配置

配置保存在程序目录的 `config.json`（首次运行自动生成，模板见 [`config.example.json`](config.example.json)）：

```json
{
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
}
```

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `poll_seconds` | `60` | 轮询间隔（秒），最小 10，建议 30 ~ 300 |
| `low_threshold` | `20` | 低电量提醒阈值（%） |
| `notify_low` | `true` | 低电量时是否弹系统气泡 |
| `notify_on_charging` | `false` | 插上充电时是否弹气泡 |
| `push.enabled` | `false` | 是否开启推送 |
| `push.provider` | `"wecom"` | `wecom` / `serverchan` / `pushplus` / `custom` |
| `push.target` | `""` | Webhook 地址 / SendKey / token，见下表 |
| `push.on_low` | `true` | 低电量时才推送 |
| `push.min_interval_minutes` | `30` | 两次推送的最小间隔（分钟），防止刷屏 |

改完保存即可：程序每轮轮询前都会重读配置文件（解析失败时沿用旧配置并记日志），也可以在托盘右键「立即刷新」。

## 消息推送

| `provider` | `target` 填什么 | 说明 |
| --- | --- | --- |
| `wecom` | 企业微信群机器人 Webhook 完整地址 | **推荐**，免费、无需注册开放平台 |
| `serverchan` | [Server酱](https://sct.ftqq.com) 的 SendKey（或完整 URL） | 推送到个人微信服务号 |
| `pushplus` | [PushPlus](https://www.pushplus.plus) 的 token | 推送到个人微信 |
| `custom` | 任意接收 JSON `POST` 的地址 | 请求体为 `{"text": "..."}`，可对接自建服务/Bark 等中转 |

### 企业微信群机器人配置（推荐）

1. 企业微信里进入任意群 → 右上角「…」→「消息推送」→「添加」→「群机器人」→ 添加机器人并命名。
2. 复制生成的 Webhook 地址（形如 `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxxx`）。
3. 填进 `config.json`：

```json
"push": {
  "enabled": true,
  "provider": "wecom",
  "target": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=你的key"
}
```

4. 托盘右键 →「测试微信推送」，群里收到消息即配置成功。

> 推送内容示例：`【无线鼠标电量】电量仅剩 15%，建议尽快充电` + 时间。

## 构建

```powershell
python -m pip install pyinstaller
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
# 产物：dist\MouseBatteryTray.exe
```

等价的手动命令：`python -m PyInstaller --noconfirm --clean MouseBatteryTray.spec`。

其他脚本：

| 命令 | 作用 |
| --- | --- |
| `python -m unittest discover -s tests -v` | 运行全部单元测试（不访问硬件：核心 / CLI 行为 / 文档同步） |
| `python src\cli.py schema --json` | 查看机器可读的 CLI 命令清单 |
| `python scripts\make_preview.py` | 重新生成 README 的图标预览图 `assets/preview.png` |

## 工作原理

程序打开接收器的私有 HID 集合（usage page `0xFF02`），收发 17 字节定长报告：

```text
主机 → 接收器
[0]      报告 ID = 0x08
[1]      命令字，0x04 = 读取电量
[2..15]  参数（读电量时全 0）
[16]     校验字节，使整帧 17 字节之和 ≡ 0x55 (mod 256)

接收器 → 主机
[2]      状态：0x00 成功；0x01 仅 ACK（数据帧稍后另发）
[6]      电量百分比 0..100
[7]      bit0 = 1 表示正在充电
[8..9]   电池电压（mV，大端序）
```

**为什么代码里要一个常驻读线程、等 9 秒、每 3 秒才补发？** 实测这颗接收器的应答延迟很不稳定：鼠标静置时射频链路休眠，查询可能要几秒甚至十几秒才回；而且高频查询（0.4 秒一次）会让它彻底不再应答。所以程序：

1. 后台常驻阻塞读线程接收所有输入帧，不会因为「超时取消读取」丢掉已经在路上的应答；
2. 每次查询最多等 9 秒，期间每 3 秒补发一次；
3. 读不到时沿用最近 10 分钟的旧读数，悬停提示标注「x 分钟前」，超过 10 分钟才判定「未检测到」——避免误报；
4. 系统睡眠唤醒后立即重读设备。

本程序只发送电量查询帧，不写入任何鼠标配置。

## 目录结构

```text
.
├── src/
│   ├── cli.py             # AI 友好命令行入口（子命令注册表 + 护栏 + 退出码）
│   ├── mouse_battery.py   # 私有协议编解码 + HID 设备打开 / 查询
│   ├── icon.py            # 32×32 矢量图标渲染（SDF + 超采样）
│   ├── notify.py          # 推送渠道（企业微信 / Server酱 / PushPlus / Webhook）
│   └── tray_app.py        # 托盘窗口、菜单、轮询与提醒逻辑（配置 / 自启 / 进程探测辅助）
├── docs/CLI_REFERENCE.md  # CLI 权威参考（参数表 / JSON 示例 / 错误码 / AI 工作流）
├── AGENT.md               # 给 AI Agent 的操作说明 + 改代码指南 + 硬性规则
├── tests/
│   ├── test_core.py       # 协议、图标、推送单元测试
│   ├── test_cli.py        # CLI 护栏、退出码、--json 纯度与子命令行为测试
│   └── test_docs_sync.py  # 命令定义 ↔ 文档自动核对（防文档过时）
├── scripts/
│   ├── build.ps1          # PyInstaller 一键打包
│   └── make_preview.py    # 生成 README 预览图
├── assets/                # 程序图标、图标预览、README 预览图
├── .github/workflows/ci.yml
├── MouseBatteryTray.spec
├── config.example.json
├── LICENSE
└── README.md
```

## 常见问题

**图标不见了？**
资源管理器重启后程序会自动重新添加图标（监听 `TaskbarCreated`）；若仍不见，点任务栏「^」展开隐藏图标区，把它拖出来固定。

**显示「未检测到鼠标」？**
先确认 USB 接收器插好、鼠标已开机；刚换过 USB 口的话等 10 秒再点「立即刷新」；部分 USB 3.0 接口干扰较大，可换到 USB 2.0 口。超过 10 分钟完全没收到任何数据才会显示这个状态。

**为什么会出现「读数延迟 / x 分钟前」？**
正常现象：鼠标静置时射频链路省电休眠，接收器迟迟不回帧。程序会沿用旧读数并标注时间，摇一下鼠标通常立刻恢复刷新。

**能不能同时开厂商驱动软件？**
可以共存，但两边都在轮询同一个接收器，偶尔会互相抢应答导致短暂延迟；想最稳就只留一个在跑。

**电量一直显示 100%？**
刚充满或刚插上线时，接收器上报的缓存值更新较慢，正常使用一段时间后会跟随变化。

**支持别的品牌鼠标吗？**
不支持。本项目是专为 **One's Member G1** 写的，只实现了随附的 `3554:F55D` COMPX 接收器私有协议；其他厂商的协议不同，需要自行适配 `src/mouse_battery.py`。同款接收器的其他鼠标可能可用，但不保证。

**隐私相关**
程序不联网上报任何数据，只会在你配置了推送并触发低电量/测试时向你填写的 Webhook 地址发请求。

## 参与贡献

欢迎提 Issue / PR。提交前请确认 `python -m unittest discover -s tests -v` 通过；若改动 CLI 子命令、参数、默认值、退出码或错误码，必须同步更新 [`docs/CLI_REFERENCE.md`](docs/CLI_REFERENCE.md) 与 [`AGENT.md`](AGENT.md)（`tests/test_docs_sync.py` 会强制核对）。涉及硬件协议或图标外观的改动，请附上你的鼠标型号与实际测试结果。代码风格保持纯标准库、无第三方运行时依赖。

## 免责声明

本项目是非官方工具，与 One's Member（1号会员店）、Ones、COMPX 及其关联公司无关。协议细节来自对本机设备与厂商驱动文件的互操作分析，仅用于读取电量、不修改设备设置；使用风险自负。

## License

[MIT](LICENSE)
