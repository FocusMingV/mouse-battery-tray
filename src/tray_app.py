"""Windows 系统托盘程序：实时显示 One's Member G1 无线鼠标电量（经 COMPX 2.4G 接收器）。

功能
----
* 托盘图标随电量变色，充电时叠加闪电，离线时灰色斜杠
* 悬停显示百分比与电压，左键查看详情，右键菜单（刷新 / 自启 / 编辑配置 / 测试推送 / 退出）
* 低电量气泡提醒，可选同时推送到微信（企业微信群机器人、Server酱、PushPlus 或自定义 Webhook）
* 仅依赖 Python 标准库（ctypes 调用 Win32）

直接运行::

    python src/tray_app.py
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import threading
import time
import winreg
from dataclasses import dataclass
from typing import Optional

from icon import make_icon
from mouse_battery import BatteryStatus, MouseBattery
from notify import send_push

if sys.platform != "win32":
    raise ImportError("tray_app.py 仅支持 Windows")

# ---------------------------------------------------------------- 常量

APP_NAME = "One's Member G1 电量"
APP_VERSION = "2.0.0"
WINDOW_CLASS = "MouseBatteryTrayWnd"
MUTEX_NAME = "Global\\MouseBatteryTray_SingleInstance"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "MouseBatteryTray"

POLICY_STALE_SECONDS = 600        # 读不到时沿用旧读数最多 10 分钟
STARTUP_GRACE_SECONDS = 300       # 启动后 5 分钟内读不到仍显示「正在读取…」
RETRY_AFTER_FAILURE_SECONDS = 3   # 一次失败后隔多久补读
STARTUP_RETRY_SECONDS = 10        # 还没读到过读数时的重试间隔
MIN_POLL_SECONDS = 10
DEFAULT_POLL_SECONDS = 60
LOG_MAX_BYTES = 512 * 1024
LOW_RECOVER_HYSTERESIS = 5        # 电量回到阈值 + 5% 以上才解除低电量状态
BALLOON_INFO_FLAGS = 0x1          # NIIF_INFO

ERROR_ALREADY_EXISTS = 183

# 托盘与窗口消息
WM_CLOSE = 0x0010
WM_POWERBROADCAST = 0x0218
PBT_APMRESUMEAUTOMATIC = 0x0012
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_RBUTTONDOWN = 0x0204
WM_NULL = 0x0000
WM_TRAY = 0x0401                  # 自定义托盘回调消息

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x01, 0x02, 0x04, 0x10

# 菜单项与标志
MF_GRAYED = 0x0001
MF_CHECKED = 0x0008
MF_SEPARATOR = 0x0800
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
TPM_RETURNCMD = 0x0100
MENU_REFRESH = 1
MENU_AUTOSTART = 2
MENU_CONFIG = 3
MENU_TEST_PUSH = 4
MENU_EXIT = 9

# ---------------------------------------------------------------- Win32 声明

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, WPARAM, LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
                ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wt.HICON)]


def _bind_win32() -> None:
    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, WPARAM, LPARAM]
    user32.RegisterClassExW.restype = wt.ATOM
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.CreateWindowExW.restype = wt.HWND
    user32.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p]
    user32.DestroyWindow.restype = wt.BOOL
    user32.DestroyWindow.argtypes = [wt.HWND]
    user32.GetMessageW.restype = ctypes.c_int
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.TranslateMessage.restype = wt.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.PostMessageW.restype = wt.BOOL
    user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, WPARAM, LPARAM]
    user32.PostQuitMessage.restype = None
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.RegisterWindowMessageW.restype = wt.UINT
    user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
    user32.CreatePopupMenu.restype = wt.HMENU
    user32.AppendMenuW.restype = wt.BOOL
    user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, wt.HWND, ctypes.c_void_p]
    user32.DestroyMenu.restype = wt.BOOL
    user32.DestroyMenu.argtypes = [wt.HMENU]
    user32.SetForegroundWindow.restype = wt.BOOL
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.GetCursorPos.restype = wt.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.DestroyIcon.restype = wt.BOOL
    user32.DestroyIcon.argtypes = [wt.HICON]
    user32.FindWindowW.restype = wt.HWND
    user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]

    shell32.Shell_NotifyIconW.restype = wt.BOOL
    shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]

    kernel32.GetModuleHandleW.restype = wt.HMODULE
    kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    kernel32.CreateMutexW.restype = wt.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]


_bind_win32()

# ---------------------------------------------------------------- 路径与日志


def app_dir() -> str:
    """配置文件 / 日志所在目录：打包后为 exe 目录，源码运行为仓库根目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


CONFIG_PATH = os.path.join(app_dir(), "config.json")
LOG_PATH = os.path.join(app_dir(), "tray.log")


def log(message: str) -> None:
    """追加一行日志；文件超过上限时轮转为 ``tray.log.old``。"""
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > LOG_MAX_BYTES:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


# ---------------------------------------------------------------- 配置

DEFAULT_CONFIG = {
    "poll_seconds": DEFAULT_POLL_SECONDS,
    "low_threshold": 20,
    "notify_low": True,
    "notify_on_charging": False,
    "push": {
        "enabled": False,
        "provider": "wecom",
        "target": "",
        "on_low": True,
        "min_interval_minutes": 30,
    },
}


def _cfg_int(cfg: dict, key: str, default: int) -> int:
    """读取整型配置项；手工编辑出的非法值回退到默认值，避免后台线程崩溃。"""
    try:
        return int(cfg.get(key, default))
    except (TypeError, ValueError):
        return default


def merge_config(user: dict) -> dict:
    """把用户配置合并到默认配置上（push 这类嵌套字典逐键合并）。"""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    for key, value in user.items():
        if isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key].update(value)
        else:
            cfg[key] = value
    return cfg


# 兼容旧名字（tests / 旧脚本中的引用）
_merge_config = merge_config


def read_config_raw() -> "tuple[Optional[dict], Optional[str]]":
    """只读解析 config.json（文件不存在时不会创建）。

    返回 ``(user_dict, error)``：

    * 文件不存在：``(None, None)``
    * 读取失败、JSON 解析失败或顶层不是对象：``(None, 错误说明)``
    * 成功：``(dict, None)``
    """
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as exc:
        return None, f"读取配置失败: {exc!r}"
    if not isinstance(data, dict):
        return None, "config.json 顶层不是 JSON 对象"
    return data, None


def load_config() -> dict:
    """读取 config.json，缺省字段用默认值补齐；文件不存在时写出默认配置。"""
    user, error = read_config_raw()
    if user is None and error is None:
        cfg = merge_config({})
        save_config(cfg)
        return cfg
    if error:
        log(f"{error}，使用默认值")
        return merge_config({})
    return merge_config(user or {})


def save_config(cfg: dict) -> None:
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
    except OSError:
        pass


def write_config_atomic(data: dict) -> None:
    """原子写入 config.json（先写临时文件再替换），失败时抛出 ``OSError``。"""
    tmp_path = CONFIG_PATH + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_path, CONFIG_PATH)
    except OSError:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- 开机自启


def tray_command() -> "list[str]":
    """返回启动托盘 GUI 的命令行参数（源码运行时优先用 pythonw.exe，避免弹出黑框）。"""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    interpreter = pythonw if os.path.exists(pythonw) else sys.executable
    return [interpreter, os.path.abspath(__file__)]


def autostart_command() -> str:
    """写入注册表 ``Run`` 项的命令行字符串。"""
    return " ".join(f'"{part}"' for part in tray_command())


# 兼容旧名字
_launch_command = autostart_command


def autostart_state() -> dict:
    """读取当前用户的开机自启状态；读取注册表失败时抛出 ``OSError``。"""
    registry_path = f"HKCU\\{RUN_KEY}\\{RUN_NAME}"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, RUN_NAME)
    except FileNotFoundError:
        return {"enabled": False, "value": None, "registry_path": registry_path}
    return {"enabled": True, "value": str(value), "registry_path": registry_path}


def apply_autostart(enable: bool) -> None:
    """写入或删除开机自启注册表项；失败时抛出 ``OSError``。"""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                        winreg.KEY_SET_VALUE) as key:
        if enable:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def is_autostart() -> bool:
    try:
        return bool(autostart_state()["enabled"])
    except OSError:
        return False


def set_autostart(enable: bool) -> None:
    """托盘菜单使用的静默版本：写注册表失败时不打断界面。"""
    try:
        apply_autostart(enable)
    except OSError:
        pass


# ---------------------------------------------------------------- 托盘进程探测


def find_tray_window() -> int:
    """返回正在运行的托盘窗口句柄；未运行时返回 ``0``。"""
    return int(user32.FindWindowW(WINDOW_CLASS, None) or 0)


def tray_process_info() -> dict:
    """探测托盘进程状态：``{"running": bool, "pid": int | None, "hwnd": int | None}``。"""
    hwnd = find_tray_window()
    if not hwnd:
        return {"running": False, "pid": None, "hwnd": None}
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return {"running": True, "pid": int(pid.value), "hwnd": hwnd}


def request_tray_quit(hwnd: int) -> bool:
    """向托盘窗口投递 ``WM_CLOSE`` 请求其退出。"""
    return bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))


# ---------------------------------------------------------------- 电量状态


@dataclass(frozen=True)
class Reading:
    """一次读取的结果（ok=False 表示本次没拿到数据）。"""

    ok: bool = False
    percent: Optional[int] = None
    charging: bool = False
    voltage_mv: int = 0

    @property
    def voltage_v(self) -> float:
        return self.voltage_mv / 1000.0

    @classmethod
    def from_status(cls, status: BatteryStatus) -> "Reading":
        return cls(ok=True, percent=status.percent, charging=status.charging,
                   voltage_mv=status.voltage_mv)


MISSING = Reading()


# ---------------------------------------------------------------- 托盘应用


class TrayApp:
    def __init__(self) -> None:
        self.cfg = load_config()
        self.mouse = MouseBattery()
        self.hwnd: Optional[int] = None
        self.hicon: Optional[int] = None
        self.state = Reading()
        self.last_good: Optional[Reading] = None
        self.last_good_at = 0.0
        self.fail_count = 0
        self.ok_streak = 0
        self.started_at = time.time()
        self.low_notified = False
        self.last_push = 0.0
        self.stop_evt = threading.Event()
        self._state_lock = threading.Lock()   # 轮询线程与「立即刷新」互斥
        self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        self._last_tip = ""
        self._wndproc_cb = None            # 保持回调引用，避免被垃圾回收

    # ---- 窗口 ----
    def create_window(self) -> None:
        instance = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        self._wndproc_cb = WNDPROC(self._wndproc)
        wc.lpfnWndProc = self._wndproc_cb
        wc.hInstance = instance
        wc.lpszClassName = WINDOW_CLASS
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        log(f"RegisterClassEx atom={atom} err={ctypes.get_last_error()}")
        self.hwnd = user32.CreateWindowExW(0, WINDOW_CLASS, APP_NAME, 0, 0, 0, 0, 0,
                                           None, None, instance, None)
        log(f"CreateWindow hwnd={self.hwnd} err={ctypes.get_last_error()}")

    def _nid(self, flags: int = NIF_MESSAGE | NIF_ICON | NIF_TIP, tip: str = "",
             info: str = "", title: str = "") -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self.hicon or 0
        nid.szTip = tip[:127]
        if info:
            nid.uFlags |= NIF_INFO
            nid.szInfo = info[:255]
            nid.szInfoTitle = title[:63]
            nid.dwInfoFlags = BALLOON_INFO_FLAGS
        return nid

    def add_icon(self) -> None:
        # 中性的空电池轮廓，不暗示故障
        self.hicon = make_icon(0, False, False)
        nid = self._nid(tip=f"{APP_NAME} 正在读取…")
        ret = shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        log(f"NIM_ADD ret={ret}")

    def update_icon(self, reading: Reading) -> None:
        if self.hicon:
            user32.DestroyIcon(self.hicon)
            self.hicon = None
        offline = not reading.ok
        self.hicon = make_icon(reading.percent if reading.percent is not None else 0,
                               reading.charging, offline)
        tip = self._tooltip(reading)
        if tip != self._last_tip:
            log("tip: " + tip)
            self._last_tip = tip
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid(tip=tip)))

    def _tooltip(self, reading: Reading) -> str:
        if not reading.ok:
            return (f"{APP_NAME}：未检测到鼠标")[:127]
        tip = f"{APP_NAME} {reading.percent}%"
        if reading.voltage_mv:
            tip += f" · {reading.voltage_v:.2f}V"
        if reading.charging:
            tip += " · 充电中"
        if self.fail_count and self.last_good_at:
            minutes = int((time.time() - self.last_good_at) / 60)
            tip += f"（{minutes} 分钟前）" if minutes >= 1 else "（读数延迟）"
        return tip[:127]

    def balloon(self, title: str, text: str) -> None:
        nid = self._nid(tip=" ", info=text, title=title)
        nid.uFlags &= ~NIF_TIP
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    # ---- 轮询与状态 ----
    def refresh(self) -> None:
        self._reload_config()
        self._apply_state(self._read_once())

    def _reload_config(self) -> None:
        """重新读取 config.json，使手工编辑后的配置在下一轮轮询/手动刷新时生效。"""
        user, error = read_config_raw()
        if error:
            log(f"{error}，沿用当前配置")
            return
        if user is not None:
            self.cfg = merge_config(user)

    def _apply_state(self, reading: Reading) -> None:
        with self._state_lock:
            self._apply_state_locked(reading)

    def _apply_state_locked(self, reading: Reading) -> None:
        now = time.time()
        if not reading.ok:
            self.fail_count += 1
            if self.last_good is None and now - self.started_at < STARTUP_GRACE_SECONDS:
                return                     # 启动阶段：继续显示「正在读取…」
            # 接收器静置时会连续一段时间不应答，但电量变化极慢，
            # 10 分钟内的旧读数继续沿用，超过才判定为「未检测到」。
            age = now - self.last_good_at
            if self.last_good is not None and age < POLICY_STALE_SECONDS:
                if self.fail_count == 1 or self.fail_count % 5 == 0:
                    log(f"读数失败（第 {self.fail_count} 次），沿用 {int(age)} 秒前的读数")
                self.state = self.last_good
                self.update_icon(self.state)
                return
        else:
            self.fail_count = 0
            self.last_good = reading
            self.last_good_at = now

        previous = self.state
        self.state = reading
        self.update_icon(reading)
        if not reading.ok:
            return
        self._maybe_notify(reading, previous)

    def _maybe_notify(self, reading: Reading, previous: Reading) -> None:
        percent = reading.percent or 0
        threshold = _cfg_int(self.cfg, "low_threshold", 20)
        if percent > threshold + LOW_RECOVER_HYSTERESIS:
            self.low_notified = False
        if percent <= threshold and not self.low_notified:
            self.low_notified = True
            message = f"电量仅剩 {percent}%，建议尽快充电"
            if self.cfg.get("notify_low", True):
                self.balloon("One's Member G1 电量偏低", message)
            self._maybe_push(message)
        if (reading.charging and not previous.charging
                and self.cfg.get("notify_on_charging")):
            self.balloon("One's Member G1 开始充电", f"当前电量 {percent}%")

    def _maybe_push(self, message: str) -> None:
        push_cfg = self.cfg.get("push", {})
        if not push_cfg.get("enabled") or not push_cfg.get("on_low", True):
            return
        gap = max(1, _cfg_int(push_cfg, "min_interval_minutes", 30)) * 60
        if time.time() - self.last_push < gap:
            return
        self.last_push = time.time()

        def work() -> None:
            text = f"【{APP_NAME}】{message}\n时间：{time.strftime('%Y-%m-%d %H:%M')}"
            ok, info = send_push(self.cfg["push"], text, APP_NAME)
            if not ok:
                self.balloon("微信推送失败", info[:180])

        threading.Thread(target=work, daemon=True).start()

    def poll_loop(self) -> None:
        while not self.stop_evt.is_set():
            try:
                ok = self._poll_once()
            except Exception as exc:
                log(f"轮询异常: {exc!r}")
                ok = False
            if not ok:
                # 失败后 3 秒补一次，系统休眠唤醒后通常立刻恢复
                if self.stop_evt.wait(RETRY_AFTER_FAILURE_SECONDS):
                    break
                try:
                    self._poll_once()
                except Exception as exc:
                    log(f"轮询异常: {exc!r}")
            if self.last_good is None:
                wait = STARTUP_RETRY_SECONDS
            else:
                wait = max(MIN_POLL_SECONDS,
                           _cfg_int(self.cfg, "poll_seconds", DEFAULT_POLL_SECONDS))
            self.stop_evt.wait(wait)

    def _poll_once(self) -> bool:
        self._reload_config()
        try:
            reading = self._read_once()
        except Exception as exc:
            log(f"读取异常: {exc!r}")
            reading = MISSING
        self._apply_state(reading)
        if reading.ok:
            self.ok_streak += 1
            if self.ok_streak % 10 == 1:
                log(f"轮询正常（连续成功 {self.ok_streak} 次）")
        else:
            self.ok_streak = 0
        return reading.ok

    def _on_resume(self) -> None:
        """系统唤醒后设备需要重新枚举，稍等再刷新，避免首读失败。"""
        time.sleep(2.0)
        self.mouse.start()
        self._poll_once()

    def _read_once(self) -> Reading:
        status = self.mouse.battery()
        return Reading.from_status(status) if status else MISSING

    # ---- 菜单 ----
    def show_menu(self) -> None:
        menu = user32.CreatePopupMenu()
        self._append_menu_items(menu)
        point = wt.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(self.hwnd)
        command = user32.TrackPopupMenu(
            menu, TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_BOTTOMALIGN,
            point.x, point.y, 0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        self._handle_menu(command)

    def _append_menu_items(self, menu: int) -> None:
        reading = self.state
        if not reading.ok:
            head = "未检测到鼠标"
        else:
            head = f"电量 {reading.percent}%"
            if reading.voltage_mv:
                head += f" · {reading.voltage_v:.2f}V"
            if reading.charging:
                head += " · 充电中"
            if self.fail_count:
                head += "（上次读数）"
        user32.AppendMenuW(menu, MF_GRAYED, 0, head)
        if self.last_good_at:
            age = int(time.time() - self.last_good_at)
            ago = "刚刚" if age < 60 else f"{age // 60} 分钟前"
            user32.AppendMenuW(menu, MF_GRAYED, 0, f"上次成功读取：{ago}")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, 0, MENU_REFRESH, "立即刷新")
        auto = is_autostart()
        user32.AppendMenuW(menu, MF_CHECKED if auto else 0, MENU_AUTOSTART, "开机自动启动")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, 0, MENU_CONFIG, "编辑配置文件…")
        user32.AppendMenuW(menu, 0, MENU_TEST_PUSH, "测试微信推送")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, 0, MENU_EXIT, "退出")

    def _handle_menu(self, command: int) -> None:
        if command == MENU_REFRESH:
            threading.Thread(target=self.refresh, daemon=True).start()
        elif command == MENU_AUTOSTART:
            set_autostart(not is_autostart())
        elif command == MENU_CONFIG:
            try:
                os.startfile(CONFIG_PATH)       # type: ignore[attr-defined]  # noqa: S606
            except OSError as exc:
                log(f"打开配置失败: {exc!r}")
        elif command == MENU_TEST_PUSH:
            threading.Thread(target=self._test_push, daemon=True).start()
        elif command == MENU_EXIT:
            self.quit()

    def _test_push(self) -> None:
        push_cfg = dict(self.cfg.get("push", {}))
        if not str(push_cfg.get("target") or "").strip():
            self.balloon("推送未配置", "请先在 config.json 的 push.target 中填写推送地址")
            return
        push_cfg["enabled"] = True
        ok, info = send_push(push_cfg, "这是一条测试消息：One's Member G1 电量托盘工作正常。", APP_NAME)
        self.balloon("推送成功" if ok else "推送失败", info[:180])

    def quit(self) -> None:
        self.stop_evt.set()
        if self.hwnd:
            nid = self._nid()
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        self.mouse.stop()
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
        user32.PostQuitMessage(0)

    # ---- 消息 ----
    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            return self._handle_message(hwnd, msg, wparam, lparam)
        except Exception as exc:
            log(f"窗口消息处理异常 msg=0x{msg:X}: {exc!r}")
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _handle_message(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY:
            event = lparam & 0xFFFF
            if event == WM_LBUTTONUP:
                self._show_status_balloon()
            elif event in (WM_RBUTTONUP, WM_RBUTTONDOWN):
                self.show_menu()
            return 0
        if msg == WM_POWERBROADCAST:
            if wparam == PBT_APMRESUMEAUTOMATIC:
                threading.Thread(target=self._on_resume, daemon=True).start()
            return 1
        if msg == self.taskbar_created:
            self.add_icon()
            self.update_icon(self.state)
            return 0
        if msg == WM_CLOSE:
            self.quit()
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_status_balloon(self) -> None:
        reading = self.state
        if not reading.ok:
            self.balloon("One's Member G1", "未检测到鼠标接收器，请检查 USB 接收器或鼠标电源")
            return
        text = f"{reading.percent}%"
        if reading.voltage_mv:
            text += f"（{reading.voltage_v:.2f} V）"
        if reading.charging:
            text += "，正在充电"
        self.balloon("One's Member G1 电量", text)

    def run(self) -> None:
        self.create_window()
        self.add_icon()
        threading.Thread(target=self.poll_loop, daemon=True, name="battery-poller").start()
        message = wt.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))


# ---------------------------------------------------------------- 入口


def main() -> int:
    """单实例检查并启动托盘消息循环。已有实例时直接返回 0。"""
    try:
        ctypes.set_last_error(0)
        mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not mutex:
            log(f"CreateMutexW 失败 err={ctypes.get_last_error()}")
        elif ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            log("已有实例在运行，本次启动退出")
            return 0
        log(f"启动 MouseBatteryTray v{APP_VERSION} pid={os.getpid()}")
        TrayApp().run()
        return 0
    except Exception:
        import traceback
        log("FATAL\n" + traceback.format_exc())
        return 1


if __name__ == "__main__":
    # 保持 `python src/tray_app.py` 可用，并让所有 CLI 参数也走统一入口
    sys.modules.setdefault("tray_app", sys.modules[__name__])
    from cli import main as cli_main
    raise SystemExit(cli_main())
