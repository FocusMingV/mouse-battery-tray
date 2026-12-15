"""AI 友好的命令行接口（MouseBatteryTray CLI）。

设计约定（与 ``docs/CLI_REFERENCE.md`` 保持同步，由 ``tests/test_docs_sync.py`` 自动核对）：

* ``--json``：所有命令原生支持。stdout 只输出一个严格 JSON 文档，
  日志 / 警告 / 进度全部走 stderr；
* ``--dry-run`` / ``--confirm``：写操作全部支持 ``--dry-run`` 预览（返回将产生的影响，
  绝不产生副作用）；真正执行必须显式传入 ``--confirm``，否则以退出码 3 拒绝；
* 语义化退出码：0 成功、1 内部错误、2 参数 / Schema 校验错误、
  3 需要人工确认或存在冲突、4 资源离线 / 不存在、5 I/O 或外部操作失败；
* ``schema --json`` 输出机器可读的命令清单；``docs/CLI_REFERENCE.md`` 与
  ``AGENT.md`` 必须与 ``COMMAND_SPECS`` 同步。

用法::

    python src/cli.py status --json
    python src/cli.py config set low_threshold 25 --dry-run --json
    python src/cli.py config set low_threshold 25 --confirm --json
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

import mouse_battery as mb
import notify
import tray_app

# ---------------------------------------------------------------- 退出码

EXIT_OK = 0
EXIT_INTERNAL = 1
EXIT_USAGE = 2        # 参数 / Schema 校验错误
EXIT_CONFLICT = 3     # 需要人工确认（缺 --confirm）或存在冲突（如托盘已在运行）
EXIT_NOT_FOUND = 4    # 资源离线 / 不存在（接收器、托盘进程、推送配置）
EXIT_IO = 5           # 文件 / 注册表 / 网络等 I/O 或外部操作失败

EXIT_CODES = {
    EXIT_OK: "成功",
    EXIT_INTERNAL: "未预期的内部错误",
    EXIT_USAGE: "参数或 Schema 校验错误",
    EXIT_CONFLICT: "需要人工确认，或存在冲突",
    EXIT_NOT_FOUND: "资源离线 / 不存在",
    EXIT_IO: "I/O 或外部操作失败",
}


class CliError(Exception):
    """携带语义化退出码与错误码的 CLI 错误。"""

    def __init__(self, code: str, message: str, exit_code: int = EXIT_USAGE,
                 details: Optional[dict] = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.details = details or {}


@dataclass
class Result:
    payload: dict
    human: str
    exit_code: int = EXIT_OK


# ---------------------------------------------------------------- 命令元数据（单一事实来源）

@dataclass(frozen=True)
class ArgSpec:
    name: str          # 选项：--timeout；位置参数：key
    kind: str          # "str" | "int" | "float" | "flag" | "positional"
    help: str
    default: object = None
    metavar: str = ""


@dataclass(frozen=True)
class CommandSpec:
    path: tuple
    summary: str
    args: tuple = ()
    mutating: bool = False
    requires_confirm: bool = False
    supports_dry_run: bool = False


def _guard_args() -> tuple:
    return (
        ArgSpec("--dry-run", "flag",
                "只输出将产生的影响预览（JSON 中 dry_run=true, applied=false），不产生任何副作用；优先级高于 --confirm"),
        ArgSpec("--confirm", "flag",
                "确认执行写操作；未提供且未使用 --dry-run 时以退出码 3（CONFIRM_REQUIRED）拒绝"),
    )


GROUP_HELP = {
    "config": "查看与修改配置（写操作需 --confirm）",
    "autostart": "查询 / 开关开机自动启动（写操作需 --confirm）",
    "push": "测试消息推送（需 --confirm）",
    "tray": "查询 / 启动 / 停止托盘进程（写操作需 --confirm）",
}

COMMAND_SPECS = (
    CommandSpec(
        ("status",),
        "读取一次鼠标电量（只读，不修改任何状态）",
        (
            ArgSpec("--timeout", "float", "等待电量应答的最长秒数（1~60）", 9.0, "SECONDS"),
        ),
    ),
    CommandSpec(("device",), "列出匹配的接收器 HID 接口路径（只读）"),
    CommandSpec(("doctor",), "环境自检：配置、设备、托盘进程、开机自启、日志（只读，始终以 0 退出）"),
    CommandSpec(("config", "show"), "显示生效配置与来源（只读，不会创建 config.json）"),
    CommandSpec(("config", "validate"), "按 Schema 校验 config.json（只读；无效时退出码 2）"),
    CommandSpec(
        ("config", "set"),
        "修改一个配置项并原子写回 config.json（写操作，需 --confirm）",
        (
            ArgSpec("key", "positional", "配置项路径，如 low_threshold 或 push.enabled", metavar="KEY"),
            ArgSpec("value", "positional", "新值（整数 / true / false / 字符串）", metavar="VALUE"),
        ) + _guard_args(),
        mutating=True, requires_confirm=True, supports_dry_run=True,
    ),
    CommandSpec(("autostart", "status"), "查询开机自启状态（只读）"),
    CommandSpec(("autostart", "enable"), "开启开机自启，写入 HKCU Run 注册表项（写操作，需 --confirm）",
                _guard_args(), mutating=True, requires_confirm=True, supports_dry_run=True),
    CommandSpec(("autostart", "disable"), "关闭开机自启，删除 HKCU Run 注册表项（写操作，需 --confirm）",
                _guard_args(), mutating=True, requires_confirm=True, supports_dry_run=True),
    CommandSpec(
        ("push", "test"),
        "按当前配置发送一条测试推送（写操作 / 外部副作用，需 --confirm）",
        (
            ArgSpec("--text", "str", "自定义测试消息内容", None, "TEXT"),
        ) + _guard_args(),
        mutating=True, requires_confirm=True, supports_dry_run=True,
    ),
    CommandSpec(("tray", "status"), "查询托盘进程是否在运行及 PID（只读）"),
    CommandSpec(("tray", "start"), "启动托盘程序（写操作，需 --confirm）",
                _guard_args(), mutating=True, requires_confirm=True, supports_dry_run=True),
    CommandSpec(("tray", "stop"), "请求正在运行的托盘程序退出（写操作，需 --confirm）",
                _guard_args(), mutating=True, requires_confirm=True, supports_dry_run=True),
    CommandSpec(
        ("logs",),
        "读取 tray.log 最后 N 行（只读）",
        (ArgSpec("--lines", "int", "返回的末尾行数（1~1000）", 50, "N"),),
    ),
    CommandSpec(("version",), "显示版本信息（只读）"),
    CommandSpec(("schema",), "输出机器可读的命令清单、参数与退出码（只读）"),
)

SPEC_BY_PATH = {spec.path: spec for spec in COMMAND_SPECS}


def build_schema() -> dict:
    """生成机器可读的命令清单（即 ``schema --json`` 的输出）。"""
    commands = []
    for spec in COMMAND_SPECS:
        commands.append({
            "command": " ".join(spec.path),
            "path": list(spec.path),
            "summary": spec.summary,
            "mutating": spec.mutating,
            "requires_confirm": spec.requires_confirm,
            "supports_dry_run": spec.supports_dry_run,
            "args": [
                {
                    "name": arg.name,
                    "kind": "positional" if arg.kind == "positional" else (
                        "flag" if arg.kind == "flag" else "option"),
                    "type": "boolean" if arg.kind == "flag" else arg.kind,
                    "required": arg.kind == "positional",
                    "default": arg.default,
                    "metavar": arg.metavar or None,
                    "help": arg.help,
                }
                for arg in spec.args
            ],
        })
    return {
        "ok": True,
        "command": "schema",
        "name": "MouseBatteryTray",
        "version": tray_app.APP_VERSION,
        "global_options": [
            {"name": "--json", "type": "boolean",
             "help": "输出严格 JSON 到 stdout（可放在命令行任意位置）；日志与警告走 stderr"},
        ],
        "exit_codes": [{"code": code, "meaning": meaning} for code, meaning in EXIT_CODES.items()],
        "commands": commands,
    }


# ---------------------------------------------------------------- 配置 Schema

# key -> (类型, 最小值, 最大值)
CONFIG_RULES = {
    "poll_seconds": ("int", 10, 86400),
    "low_threshold": ("int", 1, 99),
    "notify_low": ("bool", None, None),
    "notify_on_charging": ("bool", None, None),
    "push.enabled": ("bool", None, None),
    "push.provider": ("provider", None, None),
    "push.target": ("str", None, None),
    "push.on_low": ("bool", None, None),
    "push.min_interval_minutes": ("int", 1, 1440),
}
_TOP_KEYS = {"poll_seconds", "low_threshold", "notify_low", "notify_on_charging", "push"}
_PUSH_KEYS = {"enabled", "provider", "target", "on_low", "min_interval_minutes"}
_MISSING = object()


def _check_rule(path: str, value, rule) -> Optional[str]:
    """按规则校验单个配置值；合法返回 None，否则返回中文错误说明。"""
    kind, low, high = rule
    rendered = json.dumps(value, ensure_ascii=False)
    if kind == "bool":
        if not isinstance(value, bool):
            return f"应为 true / false（当前: {rendered}）"
        return None
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return f"应为 {low}..{high} 的整数（当前: {rendered}）"
        if not low <= value <= high:
            return f"应在 {low}..{high} 之间（当前: {value}）"
        return None
    if kind == "str":
        if not isinstance(value, str):
            return f"应为字符串（当前: {rendered}）"
        return None
    if kind == "provider":
        if not isinstance(value, str) or value.strip().lower() not in notify.PROVIDERS:
            allowed = " / ".join(sorted(notify.PROVIDERS))
            return f"应为 {allowed} 之一（当前: {rendered}）"
        return None
    return None


def validate_user_config(user: dict) -> "tuple[list[dict], list[dict]]":
    """校验用户配置文件内容，返回 ``(errors, warnings)``；未知字段只给警告。"""
    errors: "list[dict]" = []
    warnings: "list[dict]" = []
    for key in user:
        if key not in _TOP_KEYS:
            warnings.append({"path": key, "message": "未知配置项，程序运行时会忽略"})
    for key, rule in CONFIG_RULES.items():
        if "." in key or key not in user:
            continue
        problem = _check_rule(key, user[key], rule)
        if problem:
            errors.append({"path": key, "message": problem})
    if "push" in user:
        push = user["push"]
        if not isinstance(push, dict):
            errors.append({"path": "push", "message": "应为 JSON 对象"})
        else:
            for key in push:
                if key not in _PUSH_KEYS:
                    warnings.append({"path": f"push.{key}", "message": "未知配置项，程序运行时会忽略"})
            for key, rule in CONFIG_RULES.items():
                if not key.startswith("push."):
                    continue
                short = key.split(".", 1)[1]
                if short in push:
                    problem = _check_rule(key, push[short], rule)
                    if problem:
                        errors.append({"path": key, "message": problem})
    return errors, warnings


def _cli_effective_config() -> dict:
    """读取并校验配置文件后返回生效配置；文件损坏或不符合 Schema 时抛 CliError(2)。"""
    user, error = tray_app.read_config_raw()
    if error:
        raise CliError("CONFIG_INVALID", error, EXIT_USAGE,
                       {"config_path": tray_app.CONFIG_PATH})
    errors, warnings = validate_user_config(user or {})
    if errors:
        raise CliError(
            "CONFIG_INVALID",
            f"config.json 有 {len(errors)} 处不合法，请先运行 config validate 或修复文件",
            EXIT_USAGE,
            {"config_path": tray_app.CONFIG_PATH, "errors": errors, "warnings": warnings})
    if warnings:
        _warn(f"配置中有 {len(warnings)} 条警告（可运行 config validate 查看）")
    return tray_app.merge_config(user or {})


def _parse_cli_value(key: str, raw: str):
    """把命令行字符串解析为配置项对应的 Python 值。"""
    kind = CONFIG_RULES[key][0]
    if kind == "bool":
        lowered = raw.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
        raise CliError("INVALID_VALUE", f"{key} 需要布尔值（true / false），收到: {raw!r}",
                       EXIT_USAGE, {"key": key, "value": raw})
    if kind == "int":
        try:
            return int(raw.strip(), 0)
        except ValueError:
            raise CliError("INVALID_VALUE", f"{key} 需要整数，收到: {raw!r}",
                           EXIT_USAGE, {"key": key, "value": raw}) from None
    if kind == "provider":
        return raw.strip().lower()
    if kind == "str":
        return raw.strip()
    return raw


# ---------------------------------------------------------------- 输出与流处理

def _force_utf8(stream) -> None:
    try:
        stream.reconfigure(encoding="utf-8")
    except Exception:
        pass


def _open_std_stream(k32, std_id: int):
    """按标准句柄打开文本流：控制台用 CONOUT$，重定向管道 / 文件用 fdopen。"""
    handle = k32.GetStdHandle(std_id)
    invalid = ctypes.c_void_p(-1).value
    if not handle or handle == invalid:
        return None
    file_type = k32.GetFileType(handle)
    if file_type == 2:                      # FILE_TYPE_CHAR：控制台
        try:
            return open("CONOUT$", "w", encoding="utf-8", buffering=1, errors="replace")
        except OSError:
            return None
    if file_type in (1, 3):                 # FILE_TYPE_DISK / FILE_TYPE_PIPE：重定向
        try:
            import msvcrt
            fd = msvcrt.open_osfhandle(int(handle), os.O_WRONLY)
            return os.fdopen(fd, "w", encoding="utf-8", buffering=1, errors="replace")
        except OSError:
            return None
    return None


def _ensure_std_streams() -> None:
    """PyInstaller 无控制台模式下 sys.stdout / stderr 可能为 None。

    这里优先接回重定向管道或父控制台；都没有时退回 os.devnull，
    保证脚本里任何 print / sys.stdout.write 都不会因为 None 崩溃。
    """
    if sys.stdout is not None and sys.stderr is not None:
        _force_utf8(sys.stdout)
        _force_utf8(sys.stderr)
        return
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.AttachConsole.restype = ctypes.c_int
    k32.AttachConsole.argtypes = [ctypes.c_uint32]
    k32.GetStdHandle.restype = ctypes.c_void_p
    k32.GetStdHandle.argtypes = [ctypes.c_uint32]
    k32.GetFileType.restype = ctypes.c_uint32
    k32.GetFileType.argtypes = [ctypes.c_void_p]
    k32.AttachConsole(0xFFFFFFFF)           # ATTACH_PARENT_PROCESS
    for attr, std_id in (("stdout", 0xFFFFFFF5), ("stderr", 0xFFFFFFF4)):  # -11 / -12
        if getattr(sys, attr) is not None:
            continue
        stream = _open_std_stream(k32, std_id)
        if stream is not None:
            setattr(sys, attr, stream)
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    _force_utf8(sys.stdout)
    _force_utf8(sys.stderr)


def _emit_json(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def _warn(message: str) -> None:
    """警告 / 进度只写 stderr，不污染 --json 的 stdout。"""
    sys.stderr.write(f"[warn] {message}\n")
    sys.stderr.flush()


def _ok(command: str, **fields) -> dict:
    payload = {"ok": True, "command": command}
    payload.update(fields)
    return payload


# ---------------------------------------------------------------- 只读命令

def cmd_status(args) -> Result:
    timeout = float(args.timeout)
    if not 1.0 <= timeout <= 60.0:
        raise CliError("INVALID_VALUE", "--timeout 必须在 1~60 秒之间", EXIT_USAGE,
                       {"timeout": timeout})
    mouse = mb.MouseBattery()
    try:
        if not mouse.open():
            raise CliError(
                "DEVICE_NOT_FOUND",
                f"未找到无线接收器（VID {mb.VENDOR_ID:04X} & PID {mb.PRODUCT_ID:04X}），请确认接收器已插入",
                EXIT_NOT_FOUND,
                {"vid": f"{mb.VENDOR_ID:04X}", "pid": f"{mb.PRODUCT_ID:04X}"})
        path = mouse.path
        try:
            status = mouse.battery(timeout=timeout)
        except Exception as exc:
            raise CliError("NO_RESPONSE", f"读取电量失败: {exc}", EXIT_NOT_FOUND,
                           {"device": path, "timeout_seconds": timeout}) from exc
    finally:
        mouse.stop()
    if status is None:
        raise CliError(
            "NO_RESPONSE",
            f"已找到接收器，但在 {timeout:g} 秒内未收到电量应答（鼠标可能处于休眠，移动鼠标后重试）",
            EXIT_NOT_FOUND, {"device": path, "timeout_seconds": timeout})
    threshold = 20
    try:
        user, error = tray_app.read_config_raw()
        if not error:
            threshold = tray_app._cfg_int(tray_app.merge_config(user or {}), "low_threshold", 20)
    except Exception:
        pass
    read_at = datetime.now().astimezone().isoformat(timespec="seconds")
    charging_text = "充电中" if status.charging else "电池供电"
    payload = _ok(
        "status",
        percent=status.percent,
        charging=status.charging,
        charging_text=charging_text,
        voltage_mv=status.voltage_mv,
        voltage_v=round(status.voltage_v, 3),
        is_low=status.percent <= threshold,
        low_threshold=threshold,
        device=path,
        raw_hex=status.raw.hex(" "),
        read_at=read_at,
    )
    human = f"电量 {status.percent}%  {status.voltage_v:.2f} V  {charging_text}"
    if payload["is_low"]:
        human += f"（低于阈值 {threshold}%）"
    human += f"\n设备：{path}"
    return Result(payload, human)


def cmd_device(args) -> Result:
    paths = mb.find_devices(mb.VENDOR_ID, mb.PRODUCT_ID, mb.USAGE_PAGE)
    meta = {
        "vid": f"{mb.VENDOR_ID:04X}",
        "pid": f"{mb.PRODUCT_ID:04X}",
        "usage_page": f"{mb.USAGE_PAGE:04X}",
    }
    if not paths:
        raise CliError(
            "DEVICE_NOT_FOUND",
            f"未找到匹配的接收器（VID {meta['vid']} / PID {meta['pid']} / UsagePage {meta['usage_page']}）",
            EXIT_NOT_FOUND, {**meta, "devices": []})
    payload = _ok("device", devices=paths, count=len(paths), **meta)
    return Result(payload, "\n".join(paths))


def cmd_doctor(args) -> Result:
    checks: dict = {}
    user, error = tray_app.read_config_raw()
    if error:
        checks["config"] = {"ok": False, "exists": True, "source": "invalid",
                            "valid": False, "path": tray_app.CONFIG_PATH,
                            "errors": [{"path": "$", "message": error}], "warnings": []}
    else:
        errors, warnings = validate_user_config(user or {})
        checks["config"] = {"ok": not errors, "exists": user is not None,
                            "source": "file" if user is not None else "defaults",
                            "valid": not errors, "path": tray_app.CONFIG_PATH,
                            "errors": errors, "warnings": warnings}
    try:
        paths = mb.find_devices()
        checks["device"] = {"ok": bool(paths), "count": len(paths), "paths": paths,
                            "vid": f"{mb.VENDOR_ID:04X}", "pid": f"{mb.PRODUCT_ID:04X}",
                            "usage_page": f"{mb.USAGE_PAGE:04X}"}
    except Exception as exc:
        checks["device"] = {"ok": False, "count": 0, "paths": [], "error": repr(exc)}
    try:
        info = tray_app.tray_process_info()
        checks["tray"] = {"ok": True, "running": bool(info.get("running")),
                          "pid": info.get("pid"), "hwnd": info.get("hwnd")}
    except Exception as exc:
        checks["tray"] = {"ok": False, "running": False, "pid": None, "error": repr(exc)}
    try:
        state = tray_app.autostart_state()
        checks["autostart"] = {"ok": True, "enabled": bool(state.get("enabled")),
                               "value": state.get("value"),
                               "registry_path": state.get("registry_path")}
    except OSError as exc:
        checks["autostart"] = {"ok": False, "enabled": False, "value": None,
                               "error": str(exc)}
    try:
        exists = os.path.exists(tray_app.LOG_PATH)
        size = os.path.getsize(tray_app.LOG_PATH) if exists else 0
        checks["log"] = {"ok": True, "path": tray_app.LOG_PATH, "exists": exists, "bytes": size}
    except OSError as exc:
        checks["log"] = {"ok": False, "path": tray_app.LOG_PATH, "error": str(exc)}
    problems = [name for name, item in checks.items() if not item.get("ok")]
    payload = _ok("doctor", version=tray_app.APP_VERSION, healthy=not problems,
                  problems=problems, checks=checks)
    lines = [f"MouseBatteryTray {tray_app.APP_VERSION} 环境自检"]
    mark = lambda item: "OK" if item.get("ok") else "FAIL"  # noqa: E731
    cfg = checks["config"]
    if cfg["ok"]:
        detail = "有效" + ("（文件不存在，使用默认配置）" if not cfg["exists"] else "")
    else:
        detail = f"无效（{len(cfg.get('errors', []))} 个错误）"
    lines.append(f"  [{mark(cfg)}] 配置：{detail} — {cfg['path']}")
    dev = checks["device"]
    lines.append(f"  [{mark(dev)}] 接收器：{'找到 %d 个接口' % dev['count'] if dev['ok'] else '未找到'}")
    tray = checks["tray"]
    lines.append(f"  [{mark(tray)}] 托盘进程：" +
                 (f"运行中（PID {tray['pid']}）" if tray.get("running") else "未运行"))
    auto = checks["autostart"]
    lines.append(f"  [{mark(auto)}] 开机自启：" +
                 ("已开启" if auto.get("enabled") else "未开启"))
    log = checks["log"]
    lines.append(f"  [{mark(log)}] 日志：{log.get('path')}（{log.get('bytes', 0)} 字节）")
    return Result(payload, "\n".join(lines))


def cmd_config_show(args) -> Result:
    user, error = tray_app.read_config_raw()
    if error:
        raise CliError("CONFIG_INVALID", error, EXIT_USAGE,
                       {"config_path": tray_app.CONFIG_PATH})
    errors, warnings = validate_user_config(user or {})
    if errors:
        raise CliError(
            "CONFIG_INVALID",
            f"config.json 有 {len(errors)} 处不合法，请先运行 config validate 或修复文件",
            EXIT_USAGE,
            {"config_path": tray_app.CONFIG_PATH, "errors": errors, "warnings": warnings})
    effective = tray_app.merge_config(user or {})
    payload = _ok("config show", config=effective,
                  source="file" if user is not None else "defaults",
                  exists=user is not None, config_path=tray_app.CONFIG_PATH, warnings=warnings)
    if warnings:
        _warn(f"配置中有 {len(warnings)} 条警告（运行 config validate 查看详情）")
    return Result(payload, json.dumps(effective, ensure_ascii=False, indent=2))


def cmd_config_validate(args) -> Result:
    user, error = tray_app.read_config_raw()
    if error:
        raise CliError("CONFIG_SCHEMA_ERROR", error, EXIT_USAGE,
                       {"config_path": tray_app.CONFIG_PATH,
                        "errors": [{"path": "$", "message": error}], "warnings": []})
    if user is None:
        payload = _ok("config validate", valid=True, exists=False, path=tray_app.CONFIG_PATH,
                      errors=[], warnings=[])
        return Result(payload, "未找到 config.json，将使用默认配置（有效）")
    errors, warnings = validate_user_config(user)
    if errors:
        raise CliError("CONFIG_SCHEMA_ERROR", f"config.json 校验失败：{len(errors)} 个错误",
                       EXIT_USAGE,
                       {"config_path": tray_app.CONFIG_PATH, "errors": errors,
                        "warnings": warnings})
    if warnings:
        _warn(f"配置中有 {len(warnings)} 条警告")
    payload = _ok("config validate", valid=True, exists=True, path=tray_app.CONFIG_PATH,
                  errors=[], warnings=warnings)
    human = "配置有效" + (f"（{len(warnings)} 条警告）" if warnings else "")
    return Result(payload, human)


def cmd_logs(args) -> Result:
    lines_n = int(args.lines)
    if not 1 <= lines_n <= 1000:
        raise CliError("INVALID_VALUE", "--lines 必须在 1~1000 之间", EXIT_USAGE,
                       {"lines": lines_n})
    path = tray_app.LOG_PATH
    try:
        exists = os.path.exists(path)
        size = os.path.getsize(path) if exists else 0
        entries: "list[str]" = []
        if size:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                entries = fh.read().splitlines()[-lines_n:]
    except OSError as exc:
        raise CliError("IO_ERROR", f"读取日志失败: {exc}", EXIT_IO,
                       {"log_path": path}) from exc
    payload = _ok("logs", path=path, exists=exists, bytes=size, lines=entries,
                  count=len(entries))
    human = "\n".join(entries) if entries else "(日志为空或不存在)"
    return Result(payload, human)


def cmd_version(args) -> Result:
    payload = _ok("version", name="MouseBatteryTray", version=tray_app.APP_VERSION,
                  python=sys.version.split()[0], platform=sys.platform,
                  frozen=bool(getattr(sys, "frozen", False)))
    return Result(payload, f"MouseBatteryTray {tray_app.APP_VERSION}")


def cmd_schema(args) -> Result:
    payload = build_schema()
    return Result(payload, json.dumps(payload, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- 写操作（--dry-run / --confirm）

def cmd_config_set(args) -> Result:
    key = args.key
    if key not in CONFIG_RULES:
        raise CliError("INVALID_CONFIG_KEY", f"不支持的配置项: {key}", EXIT_USAGE,
                       {"key": key, "allowed_keys": sorted(CONFIG_RULES)})
    value = _parse_cli_value(key, args.value)
    problem = _check_rule(key, value, CONFIG_RULES[key])
    if problem:
        raise CliError("INVALID_VALUE", f"{key} 取值不合法：{problem}", EXIT_USAGE,
                       {"key": key, "value": value})
    user, error = tray_app.read_config_raw()
    if error:
        raise CliError("CONFIG_INVALID", error, EXIT_USAGE,
                       {"config_path": tray_app.CONFIG_PATH})
    existing_errors, existing_warnings = validate_user_config(user or {})
    if existing_errors:
        raise CliError(
            "CONFIG_INVALID",
            f"config.json 有 {len(existing_errors)} 处不合法，请先运行 config validate 或修复文件",
            EXIT_USAGE,
            {"config_path": tray_app.CONFIG_PATH, "errors": existing_errors,
             "warnings": existing_warnings})
    if user is None:
        user = {}
    effective_before = tray_app.merge_config(user)
    if "." in key:
        section, leaf = key.split(".", 1)
        section_dict = user.get(section) if isinstance(user.get(section), dict) else {}
        before_in_file = leaf in section_dict
        before_raw = section_dict.get(leaf)
        effective_old = (effective_before.get(section) or {}).get(leaf)
    else:
        before_in_file = key in user
        before_raw = user.get(key)
        effective_old = effective_before.get(key)
    changed = (not before_in_file) or before_raw != value
    new_user = json.loads(json.dumps(user))
    if "." in key:
        section, leaf = key.split(".", 1)
        if not isinstance(new_user.get(section), dict):
            new_user[section] = {}
        new_user[section][leaf] = value
    else:
        new_user[key] = value
    effective_after = tray_app.merge_config(new_user)
    change = {
        "key": key,
        "before": before_raw if before_in_file else None,
        "before_in_file": before_in_file,
        "effective_before": effective_old,
        "after": value,
        "changed": changed,
    }
    if args.dry_run:
        payload = _ok("config set", dry_run=True, applied=False, requires_confirm=True,
                      config_path=tray_app.CONFIG_PATH, changed=changed, change=change,
                      effective_after=effective_after)
        human = (f"[dry-run] 将把 {key} 从 {effective_old!r} 改为 {value!r}"
                 f"（{tray_app.CONFIG_PATH}）"
                 + ("" if changed else "；与原值相同，不会改动文件")
                 + "。未写入，确认后追加 --confirm 执行。")
        return Result(payload, human)
    if changed:
        try:
            tray_app.write_config_atomic(new_user)
        except OSError as exc:
            raise CliError("IO_ERROR", f"写入 config.json 失败: {exc}", EXIT_IO,
                           {"config_path": tray_app.CONFIG_PATH}) from exc
    payload = _ok("config set", dry_run=False, applied=True, config_path=tray_app.CONFIG_PATH,
                  changed=changed, change=change, effective=effective_after)
    human = (f"已更新 {key} = {value!r}（{tray_app.CONFIG_PATH}）" if changed
             else f"{key} 已经是 {value!r}，无需修改")
    return Result(payload, human)


def cmd_autostart_status(args) -> Result:
    try:
        state = tray_app.autostart_state()
    except OSError as exc:
        raise CliError("IO_ERROR", f"读取开机自启状态失败: {exc}", EXIT_IO,
                       {"registry_path": f"HKCU\\{tray_app.RUN_KEY}\\{tray_app.RUN_NAME}"}) from exc
    payload = _ok("autostart status", enabled=state["enabled"], value=state["value"],
                  registry_path=state["registry_path"])
    human = "开机自启：已启用" if state["enabled"] else "开机自启：未启用"
    if state["value"]:
        human += f"\n命令：{state['value']}"
    return Result(payload, human)


def _autostart_change(args, enable: bool) -> Result:
    command = f"autostart {'enable' if enable else 'disable'}"
    try:
        state = tray_app.autostart_state()
    except OSError as exc:
        raise CliError("IO_ERROR", f"读取开机自启状态失败: {exc}", EXIT_IO,
                       {"registry_path": f"HKCU\\{tray_app.RUN_KEY}\\{tray_app.RUN_NAME}"}) from exc
    desired_value = tray_app.autostart_command() if enable else None
    changed = state["enabled"] != enable or (enable and state["value"] != desired_value)
    before = {"enabled": state["enabled"], "value": state["value"]}
    after = {"enabled": enable, "value": desired_value}
    if args.dry_run:
        payload = _ok(command, dry_run=True, applied=False, requires_confirm=True,
                      registry_path=state["registry_path"], before=before, after=after,
                      changed=changed)
        human = (f"[dry-run] 将{'开启' if enable else '关闭'}开机自启"
                 f"（{state['registry_path']}）：{state['value'] or '未设置'}"
                 f" → {desired_value or '删除该项'}"
                 + ("" if changed else "；已是目标状态，不会改动注册表")
                 + "。未写入，确认后追加 --confirm 执行。")
        return Result(payload, human)
    if changed:
        try:
            tray_app.apply_autostart(enable)
        except OSError as exc:
            raise CliError("IO_ERROR", f"写入开机自启注册表失败: {exc}", EXIT_IO,
                           {"registry_path": state["registry_path"]}) from exc
    payload = _ok(command, dry_run=False, applied=True, registry_path=state["registry_path"],
                  enabled=enable, value=desired_value, changed=changed)
    human = ("已开启开机自启" if enable else "已关闭开机自启") + (
        "" if changed else "（原本已是该状态）")
    return Result(payload, human)


def cmd_autostart_enable(args) -> Result:
    return _autostart_change(args, True)


def cmd_autostart_disable(args) -> Result:
    return _autostart_change(args, False)


DEFAULT_PUSH_TEST_TEXT = "这是一条测试消息：One's Member G1 电量托盘工作正常。"


def cmd_push_test(args) -> Result:
    text = DEFAULT_PUSH_TEST_TEXT if args.text is None else args.text
    if not text.strip():
        raise CliError("INVALID_VALUE", "--text 不能为空", EXIT_USAGE, {})
    cfg = _cli_effective_config()
    push_cfg = dict(cfg.get("push", {}))
    try:
        request = notify.build_request(push_cfg, text, tray_app.APP_NAME,
                                       require_enabled=False)
    except notify.PushTargetMissingError:
        raise CliError("PUSH_NOT_CONFIGURED",
                       "未配置推送地址（config.json 的 push.target 为空）",
                       EXIT_NOT_FOUND,
                       {"config_path": tray_app.CONFIG_PATH,
                        "provider": push_cfg.get("provider")}) from None
    except notify.PushConfigError as exc:
        raise CliError("CONFIG_INVALID", str(exc), EXIT_USAGE,
                       {"config_path": tray_app.CONFIG_PATH}) from None
    target_redacted = notify.redact_target(request.provider, str(push_cfg.get("target") or ""))
    preview = notify.describe_request(request)
    if args.dry_run:
        payload = _ok("push test", dry_run=True, applied=False, requires_confirm=True,
                      provider=request.provider, target=target_redacted, text=text,
                      request=preview)
        human = (f"[dry-run] 将向 {request.provider}（{target_redacted}）发送测试消息：{text}\n"
                 f"未发送，确认后追加 --confirm 执行。")
        return Result(payload, human)
    try:
        response = notify.send_request(request)
    except Exception as exc:
        raise CliError("PUSH_FAILED", f"推送发送失败: {exc}", EXIT_IO,
                       {"provider": request.provider, "target": target_redacted,
                        "response": str(exc)}) from exc
    payload = _ok("push test", dry_run=False, applied=True, provider=request.provider,
                  target=target_redacted, text=text, sent=True, response=response)
    return Result(payload, f"推送成功（{request.provider}）：{response}")


def cmd_tray_status(args) -> Result:
    info = tray_app.tray_process_info()
    payload = _ok("tray status", running=bool(info["running"]), pid=info["pid"],
                  hwnd=info["hwnd"])
    human = (f"托盘正在运行（PID {info['pid']}）" if info["running"] else "托盘未运行")
    return Result(payload, human)


def _spawn_env() -> dict:
    """构造启动托盘子进程用的环境变量。

    打包为单文件 exe 后，PyInstaller 会用 ``_PYI_ARCHIVE_FILE`` /
    ``_PYI_PARENT_PROCESS_LEVEL`` 等变量标记「当前进程是引导器的子进程」。
    如果把这些变量原样继承给新启动的托盘进程，新进程会复用当前 CLI 的临时
    解压目录，CLI 退出时引导器删不掉目录并弹出 Warning 对话框，导致调用方
    一直等待。这里清掉 ``_PYI_*`` 并设置 ``PYINSTALLER_RESET_ENVIRONMENT=1``，
    让子进程作为全新的顶层实例解压并运行。
    """
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("_PYI_") or key == "PYINSTALLER_RESET_ENVIRONMENT":
            env.pop(key, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def cmd_tray_start(args) -> Result:
    launch_command = tray_app.tray_command()
    info = tray_app.tray_process_info()
    if args.dry_run:
        would_start = not info["running"]
        payload = _ok("tray start", dry_run=True, applied=False, requires_confirm=True,
                      running=bool(info["running"]), pid=info["pid"],
                      would_start=would_start, launch_command=launch_command,
                      cwd=tray_app.app_dir())
        human = (f"[dry-run] 将启动托盘：{' '.join(launch_command)}；未启动，确认后追加 --confirm 执行。"
                 if would_start else
                 f"[dry-run] 托盘已在运行（PID {info['pid']}），不会重复启动。")
        return Result(payload, human)
    if info["running"]:
        raise CliError("ALREADY_RUNNING", f"托盘已在运行（PID {info['pid']}），无需重复启动",
                       EXIT_CONFLICT, {"pid": info["pid"], "hwnd": info["hwnd"]})
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        proc = subprocess.Popen(
            launch_command, cwd=tray_app.app_dir(), env=_spawn_env(),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True, creationflags=flags)
    except OSError as exc:
        raise CliError("IO_ERROR", f"启动托盘进程失败: {exc}", EXIT_IO,
                       {"launch_command": launch_command}) from exc
    deadline = time.time() + 5.0
    latest = {"running": False, "pid": None, "hwnd": None}
    while time.time() < deadline:
        latest = tray_app.tray_process_info()
        if latest["running"]:
            break
        time.sleep(0.1)
    if not latest["running"]:
        raise CliError("START_FAILED",
                       "托盘进程已创建，但 5 秒内未检测到托盘窗口（可能被杀毒软件拦截或启动失败）",
                       EXIT_IO, {"pid": proc.pid, "launch_command": launch_command})
    tray_pid = latest["pid"] or proc.pid
    payload = _ok("tray start", dry_run=False, applied=True, started=True,
                  pid=tray_pid, process_pid=proc.pid, running=True)
    return Result(payload, f"托盘已启动（PID {tray_pid}）")


def cmd_tray_stop(args) -> Result:
    info = tray_app.tray_process_info()
    if args.dry_run:
        running = bool(info["running"])
        payload = _ok("tray stop", dry_run=True, applied=False, requires_confirm=True,
                      running=running, pid=info["pid"], would_stop=running)
        human = (f"[dry-run] 将请求托盘退出（PID {info['pid']}）；未发送退出请求，确认后追加 --confirm 执行。"
                 if running else "[dry-run] 托盘当前没有运行，无需停止。")
        return Result(payload, human)
    if not info["running"]:
        raise CliError("TRAY_NOT_RUNNING", "托盘没有在运行", EXIT_NOT_FOUND, {})
    if not tray_app.request_tray_quit(info["hwnd"]):
        raise CliError("IO_ERROR", "向托盘窗口发送退出请求失败", EXIT_IO,
                       {"pid": info["pid"], "hwnd": info["hwnd"]})
    deadline = time.time() + 5.0
    while time.time() < deadline:
        latest = tray_app.tray_process_info()
        if not latest["running"]:
            payload = _ok("tray stop", dry_run=False, applied=True, stopped=True,
                          pid=info["pid"])
            return Result(payload, f"托盘已退出（PID {info['pid']}）")
        time.sleep(0.1)
    raise CliError("STOP_TIMEOUT", "已发送退出请求，但托盘在 5 秒内没有退出", EXIT_IO,
                   {"pid": info["pid"], "hwnd": info["hwnd"]})


HANDLERS: "dict[tuple, Callable[[argparse.Namespace], Result]]" = {
    ("status",): cmd_status,
    ("device",): cmd_device,
    ("doctor",): cmd_doctor,
    ("config", "show"): cmd_config_show,
    ("config", "validate"): cmd_config_validate,
    ("config", "set"): cmd_config_set,
    ("autostart", "status"): cmd_autostart_status,
    ("autostart", "enable"): cmd_autostart_enable,
    ("autostart", "disable"): cmd_autostart_disable,
    ("push", "test"): cmd_push_test,
    ("tray", "status"): cmd_tray_status,
    ("tray", "start"): cmd_tray_start,
    ("tray", "stop"): cmd_tray_stop,
    ("logs",): cmd_logs,
    ("version",): cmd_version,
    ("schema",): cmd_schema,
}


# ---------------------------------------------------------------- 参数解析与分发

class _Parser(argparse.ArgumentParser):
    """把 argparse 的报错转换成带退出码 2 的 CliError，避免直接 sys.exit。"""

    def error(self, message: str):  # noqa: D401
        raise CliError("INVALID_ARGS", message, EXIT_USAGE)


_TYPE_MAP = {"int": int, "float": float, "str": str}


def build_parser() -> argparse.ArgumentParser:
    """由 ``COMMAND_SPECS`` 构建参数解析器（保证清单与实际注册的命令一致）。"""
    parser = _Parser(prog="MouseBatteryTray",
                     description="One's Member G1 无线鼠标电量托盘（经 COMPX 2.4G 接收器，AI 友好 CLI）。"
                                 "无参数运行会启动托盘 GUI；加 --json 输出严格 JSON。")
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    groups: dict = {}
    for spec in COMMAND_SPECS:
        if len(spec.path) == 1:
            target = sub.add_parser(spec.path[0], help=spec.summary, description=spec.summary)
        else:
            head, action = spec.path
            if head not in groups:
                group_parser = sub.add_parser(head, help=GROUP_HELP[head],
                                              description=GROUP_HELP[head])
                groups[head] = group_parser.add_subparsers(dest=f"{head}_command",
                                                          metavar="<action>")
            target = groups[head].add_parser(action, help=spec.summary,
                                             description=spec.summary)
        for arg in spec.args:
            if arg.kind == "flag":
                target.add_argument(arg.name, action="store_true", help=arg.help)
            elif arg.kind == "positional":
                target.add_argument(arg.name, metavar=arg.metavar or arg.name, help=arg.help)
            else:
                target.add_argument(arg.name, type=_TYPE_MAP[arg.kind], default=arg.default,
                                    metavar=arg.metavar or None, help=arg.help)
    return parser


def _resolve_path(args) -> Optional[tuple]:
    if not args.command:
        return None
    if args.command in GROUP_HELP:
        action = getattr(args, f"{args.command}_command", None)
        if not action:
            available = [spec.path[1] for spec in COMMAND_SPECS
                         if len(spec.path) == 2 and spec.path[0] == args.command]
            raise CliError("INVALID_ARGS",
                           f"缺少子命令：{args.command} <{'|'.join(available)}>",
                           EXIT_USAGE,
                           {"command": args.command, "available": available})
        return (args.command, action)
    return (args.command,)


def _guess_command(argv: "list[str]") -> Optional[str]:
    """在参数解析失败时尽量猜出用户想要的命令名，用于错误 JSON 的 command 字段。"""
    words: "list[str]" = []
    skip_next = False
    for token in argv:
        if skip_next:
            skip_next = False
            continue
        if token in ("--timeout", "--text", "--lines"):
            skip_next = True
            continue
        if token.startswith("-"):
            continue
        words.append(token)
        if len(words) == 2:
            break
    if not words:
        return None
    if len(words) == 2 and words[0] in GROUP_HELP:
        return " ".join(words)
    return words[0]


def _emit_error(command: Optional[str], err: CliError, json_mode: bool) -> int:
    if json_mode:
        payload = {
            "ok": False,
            "command": command,
            "exit_code": err.exit_code,
            "error": {"code": err.code, "message": err.message, "details": err.details},
        }
        _emit_json(payload)
    else:
        sys.stderr.write(f"错误[{err.code}]（退出码 {err.exit_code}）: {err.message}\n")
        hint = err.details.get("hint") if isinstance(err.details, dict) else None
        if hint:
            sys.stderr.write(f"提示: {hint}\n")
        sys.stderr.flush()
    return err.exit_code


def main(argv: Optional["list[str]"] = None) -> int:
    _ensure_std_streams()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in raw_argv
    clean_argv = [token for token in raw_argv if token != "--json"]
    parser = build_parser()
    try:
        args = parser.parse_args(clean_argv)
    except CliError as err:
        return _emit_error(_guess_command(clean_argv), err, json_mode)
    except SystemExit as exc:              # --help 等
        return exc.code if isinstance(exc.code, int) else EXIT_OK
    if not args.command:
        if json_mode:
            err = CliError("INVALID_ARGS", "缺少子命令；运行 `schema --json` 查看命令清单",
                           EXIT_USAGE)
            return _emit_error(None, err, True)
        try:
            return int(tray_app.main() or 0)
        except Exception as exc:
            sys.stderr.write(f"启动托盘失败: {exc!r}\n")
            return EXIT_INTERNAL
    command: Optional[str] = None
    try:
        path = _resolve_path(args)
        spec = SPEC_BY_PATH[path]
        command = " ".join(path)
        handler = HANDLERS[path]
        if spec.mutating and not args.dry_run and not args.confirm:
            raise CliError(
                "CONFIRM_REQUIRED",
                f"`{command}` 会修改系统状态，必须先用 --dry-run 预览，确认后追加 --confirm 执行",
                EXIT_CONFLICT,
                {"dry_run_available": True, "requires_confirm": True,
                 "hint": f"先运行 `{command} ... --dry-run --json` 预览，确认后追加 `--confirm`"})
        result = handler(args)
    except CliError as err:
        return _emit_error(command or _guess_command(clean_argv), err, json_mode)
    except Exception as exc:
        import traceback
        try:
            tray_app.log("CLI FATAL\n" + traceback.format_exc())
        except Exception:
            pass
        err = CliError("INTERNAL_ERROR", f"未预期的内部错误: {exc!r}", EXIT_INTERNAL)
        return _emit_error(command or _guess_command(clean_argv), err, json_mode)
    if json_mode:
        _emit_json(result.payload)
    else:
        if result.human:
            sys.stdout.write(result.human.rstrip("\n") + "\n")
        sys.stdout.flush()
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
