"""One's Member G1 无线鼠标电量读取（经 COMPX 2.4G 接收器，HID 私有协议，仅依赖 Python 标准库）。

支持设备
--------
USB ``VID 0x3554 / PID 0xF55D``，HID usage page ``0xFF02`` 的私有集合。
这是 One's Member G1 轻量化 PAW3395 三模无线鼠标（1号会员店）附带的 COMPX 2.4G 无线接收器接口。

协议
----
主机 → 接收器（17 字节定长输出报告）::

    [0]      报告 ID，固定 0x08
    [1]      命令字，0x04 = 读取电量
    [2..15]  命令参数，读电量时全 0
    [16]     校验字节，使整帧 17 字节之和 ≡ 0x55 (mod 256)

接收器 → 主机（17 字节输入报告）::

    [2]      状态：0x00 成功；0x01 仅 ACK（数据帧稍后单独到达）
    [6]      电量百分比 0..100
    [7]      bit0 = 1 表示正在充电
    [8..9]   电池电压（mV），大端序

注意
----
* 接收器应答延迟很不稳定：鼠标静置时射频链路休眠，可能要好几秒甚至十几秒
  才回帧；且**不能高频重发**（实测 0.4 秒一次会把接收器问到完全不应答）。
* 因此本模块使用常驻阻塞读线程接收所有输入帧，调用方只负责「发一条查询 +
  等缓存刷新」，默认 9 秒内最多每 3 秒补发一次。

快速自检::

    python src/mouse_battery.py
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Optional

if sys.platform != "win32":
    raise ImportError("mouse_battery.py 仅支持 Windows（依赖 Win32 HID API）")

# ---------------------------------------------------------------- 协议常量

VENDOR_ID = 0x3554
PRODUCT_ID = 0xF55D
USAGE_PAGE = 0xFF02

REPORT_ID = 0x08
CMD_BATTERY = 0x04
FRAME_LEN = 17
PARAM_LEN = FRAME_LEN - 3            # [0]=报告ID, [1]=命令, [16]=校验
CHECKSUM_TOTAL = 0x55                # 整帧 17 字节之和（mod 256）

DEFAULT_TIMEOUT = 9.0                # 单次查询总等待（秒）
DEFAULT_RESEND = 3.0                 # 补发间隔（秒），不能再小
POLL_INTERVAL = 0.05                 # 等待缓存刷新的轮询间隔（秒）

# ---------------------------------------------------------------- Win32 声明

_ERROR_IO_PENDING = 997
_ERROR_INVALID_HANDLE = 6
_ERROR_DEVICE_NOT_CONNECTED = 1167
_WRITE_TIMEOUT_MS = 400
_INFINITE = 0xFFFFFFFF

_GENERIC_READ_WRITE = 0xC0000000
_FILE_SHARE_READ_WRITE = 0x3
_OPEN_EXISTING = 3
_FILE_FLAG_OVERLAPPED = 0x40000000
_DIGCF_PRESENT = 0x02
_DIGCF_DEVICEINTERFACE = 0x10

_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_DETAIL_SIZE = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6

# GUID_DEVINTERFACE_HID = {4D1E55B2-F16F-11CF-88CB-001111000030}
_HID_DEVICE_UUID = uuid.UUID("{4D1E55B2-F16F-11CF-88CB-001111000030}")

hid = ctypes.WinDLL("hid.dll")
setupapi = ctypes.WinDLL("setupapi.dll")
k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_uuid(cls, value: uuid.UUID) -> "GUID":
        guid = cls()
        ctypes.memmove(ctypes.byref(guid), value.bytes_le, 16)
        return guid


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("InterfaceClassGuid", GUID), ("Flags", wt.DWORD),
                ("Reserved", ctypes.POINTER(wt.ULONG))]


class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Size", wt.ULONG), ("VendorID", wt.USHORT), ("ProductID", wt.USHORT),
                ("VersionNumber", wt.USHORT)]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [("Usage", wt.USHORT), ("UsagePage", wt.USHORT),
                ("InputReportByteLength", wt.USHORT), ("OutputReportByteLength", wt.USHORT),
                ("FeatureReportByteLength", wt.USHORT), ("Reserved", wt.USHORT * 17),
                ("NumberLinkCollectionNodes", wt.USHORT),
                ("NumberInputButtonCaps", wt.USHORT), ("NumberInputValueCaps", wt.USHORT),
                ("NumberInputDataIndices", wt.USHORT),
                ("NumberOutputButtonCaps", wt.USHORT), ("NumberOutputValueCaps", wt.USHORT),
                ("NumberOutputDataIndices", wt.USHORT),
                ("NumberFeatureButtonCaps", wt.USHORT), ("NumberFeatureValueCaps", wt.USHORT),
                ("NumberFeatureDataIndices", wt.USHORT)]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                ("Offset", wt.DWORD), ("OffsetHigh", wt.DWORD), ("hEvent", wt.HANDLE)]


def _bind_win32() -> None:
    """声明所用 Win32 函数的参数与返回类型（64 位下 HANDLE 必须显式声明）。"""
    setupapi.SetupDiGetClassDevsW.restype = wt.HANDLE
    setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wt.LPCWSTR,
                                              wt.HWND, wt.DWORD]
    setupapi.SetupDiEnumDeviceInterfaces.restype = wt.BOOL
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        wt.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID), wt.DWORD,
        ctypes.POINTER(SP_DEVICE_INTERFACE_DATA)]
    setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wt.BOOL
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        wt.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA), ctypes.c_void_p,
        wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
    setupapi.SetupDiDestroyDeviceInfoList.restype = wt.BOOL
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wt.HANDLE]

    k32.CreateFileW.restype = wt.HANDLE
    k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p,
                                wt.DWORD, wt.DWORD, wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.ReadFile.restype = wt.BOOL
    k32.ReadFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD,
                             ctypes.POINTER(wt.DWORD), ctypes.POINTER(OVERLAPPED)]
    k32.WriteFile.restype = wt.BOOL
    k32.WriteFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD,
                              ctypes.POINTER(wt.DWORD), ctypes.POINTER(OVERLAPPED)]
    k32.GetOverlappedResult.restype = wt.BOOL
    k32.GetOverlappedResult.argtypes = [wt.HANDLE, ctypes.POINTER(OVERLAPPED),
                                        ctypes.POINTER(wt.DWORD), wt.BOOL]
    k32.CreateEventW.restype = wt.HANDLE
    k32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
    k32.WaitForSingleObject.restype = wt.DWORD
    k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    k32.CancelIo.restype = wt.BOOL
    k32.CancelIo.argtypes = [wt.HANDLE]
    k32.CancelIoEx.restype = wt.BOOL
    k32.CancelIoEx.argtypes = [wt.HANDLE, ctypes.c_void_p]

    hid.HidD_GetAttributes.restype = wt.BOOL
    hid.HidD_GetAttributes.argtypes = [wt.HANDLE, ctypes.POINTER(HIDD_ATTRIBUTES)]
    hid.HidD_GetPreparsedData.restype = wt.BOOL
    hid.HidD_GetPreparsedData.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    hid.HidP_GetCaps.restype = ctypes.c_long
    hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
    hid.HidD_FreePreparsedData.restype = wt.BOOL
    hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]


_bind_win32()


# ---------------------------------------------------------------- 协议编解码

class DeviceLost(Exception):
    """HID 句柄失效（休眠唤醒、接收器重插、被独占等）。"""


@dataclass(frozen=True)
class BatteryStatus:
    """一次电量读取的结果。"""

    percent: int
    charging: bool
    voltage_mv: int
    raw: bytes = b""

    @property
    def voltage_v(self) -> float:
        return self.voltage_mv / 1000.0


def build_frame(cmd: int, params: bytes = b"") -> bytes:
    """构造 17 字节命令帧，自动填充报告 ID 与校验字节。"""
    if len(params) > PARAM_LEN:
        raise ValueError(f"params 过长：最多 {PARAM_LEN} 字节")
    frame = bytearray(FRAME_LEN)
    frame[0] = REPORT_ID
    frame[1] = cmd
    frame[2:2 + len(params)] = params
    frame[-1] = (CHECKSUM_TOTAL - sum(frame[:-1])) & 0xFF
    return bytes(frame)


def parse_battery_frame(frame: bytes) -> Optional[BatteryStatus]:
    """解析电量应答帧。

    不是有效的数据应答（ACK 帧、其它命令、长度不足）时返回 ``None``。
    """
    if len(frame) < 10 or frame[0] != REPORT_ID or frame[1] != CMD_BATTERY:
        return None
    if frame[2] != 0:                       # 0x01 = 仅 ACK / 设备忙
        return None
    return BatteryStatus(
        percent=min(int(frame[6]), 100),
        charging=bool(frame[7] & 0x01),
        voltage_mv=(frame[8] << 8) | frame[9],
        raw=bytes(frame),
    )


# ---------------------------------------------------------------- HID 枚举

def _hid_device_paths() -> "list[str]":
    """枚举系统里所有 HID 设备接口路径。"""
    guid = GUID.from_uuid(_HID_DEVICE_UUID)
    info_set = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(guid), None, None, _DIGCF_PRESENT | _DIGCF_DEVICEINTERFACE)
    if not info_set or info_set == _INVALID_HANDLE_VALUE:
        return []
    paths: "list[str]" = []
    try:
        index = 0
        while True:
            iface = SP_DEVICE_INTERFACE_DATA()
            iface.cbSize = ctypes.sizeof(iface)
            if not setupapi.SetupDiEnumDeviceInterfaces(
                    info_set, None, ctypes.byref(guid), index, ctypes.byref(iface)):
                break
            required = wt.DWORD()
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                info_set, ctypes.byref(iface), None, 0, ctypes.byref(required), None)
            buf = ctypes.create_string_buffer(required.value)
            ctypes.cast(buf, ctypes.POINTER(wt.DWORD))[0] = _DETAIL_SIZE
            if setupapi.SetupDiGetDeviceInterfaceDetailW(
                    info_set, ctypes.byref(iface), buf, required.value,
                    ctypes.byref(required), None):
                paths.append(ctypes.wstring_at(ctypes.addressof(buf) + 4))
            index += 1
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(info_set)
    return paths


def _match_device(handle: int, vid: int, pid: int, usage_page: int) -> Optional[int]:
    """检查已打开的 HID 句柄是否为目标接收器的私有集合。

    匹配时返回输入报告长度，否则返回 ``None``。
    """
    attrs = HIDD_ATTRIBUTES()
    attrs.Size = ctypes.sizeof(attrs)
    ok = hid.HidD_GetAttributes(handle, ctypes.byref(attrs))
    caps = HIDP_CAPS()
    preparsed = ctypes.c_void_p()
    if hid.HidD_GetPreparsedData(handle, ctypes.byref(preparsed)):
        hid.HidP_GetCaps(preparsed, ctypes.byref(caps))
        hid.HidD_FreePreparsedData(preparsed)
    if not (ok and attrs.VendorID == vid and attrs.ProductID == pid
            and caps.UsagePage == usage_page):
        return None
    return max(caps.InputReportByteLength, FRAME_LEN)


def find_devices(vid: int = VENDOR_ID, pid: int = PRODUCT_ID,
                 usage_page: int = USAGE_PAGE) -> "list[str]":
    """返回所有匹配目标接收器（VID / PID / UsagePage）的 HID 接口路径。"""
    matched: "list[str]" = []
    for path in _hid_device_paths():
        handle = k32.CreateFileW(
            path, _GENERIC_READ_WRITE, _FILE_SHARE_READ_WRITE, None,
            _OPEN_EXISTING, _FILE_FLAG_OVERLAPPED, None)
        if not handle or handle == _INVALID_HANDLE_VALUE:
            continue
        try:
            if _match_device(handle, vid, pid, usage_page) is not None:
                matched.append(path)
        finally:
            k32.CloseHandle(handle)
    return matched


# ---------------------------------------------------------------- 设备会话

class MouseBattery:
    """打开接收器私有通道并查询电量。

    后台常驻一个阻塞读线程，把所有输入帧按命令字缓存到 ``_cache``；
    :meth:`battery` 只负责发送查询并等待缓存出现更新的数据帧。
    这样即使应答延迟十几秒也不会因为「超时取消读取」而丢帧。

    可作为上下文管理器使用::

        with MouseBattery() as mouse:
            status = mouse.battery()
    """

    def __init__(self, vid: int = VENDOR_ID, pid: int = PRODUCT_ID,
                 usage_page: int = USAGE_PAGE) -> None:
        self.vid = vid
        self.pid = pid
        self.usage_page = usage_page
        self.handle = None
        self.in_len = FRAME_LEN
        self.path: Optional[str] = None
        self._lock = threading.RLock()
        self._cache: "dict[int, tuple[float, bytes]]" = {}   # cmd -> (到达时间, 帧)
        self._reader: Optional[threading.Thread] = None
        self._stop = False

    # ---- 生命周期 ----
    def __enter__(self) -> "MouseBattery":
        self.open()
        return self

    def __exit__(self, *exc_info) -> None:
        self.stop()

    # ---- 设备句柄 ----
    def open(self) -> bool:
        """查找并打开目标接收器的私有 HID 接口。"""
        with self._lock:
            self.close()
            for path in _hid_device_paths():
                handle = k32.CreateFileW(
                    path, _GENERIC_READ_WRITE, _FILE_SHARE_READ_WRITE, None,
                    _OPEN_EXISTING, _FILE_FLAG_OVERLAPPED, None)
                if not handle or handle == _INVALID_HANDLE_VALUE:
                    continue
                in_len = _match_device(handle, self.vid, self.pid, self.usage_page)
                if in_len is not None:
                    self.handle = handle
                    self.in_len = in_len
                    self.path = path
                    return True
                k32.CloseHandle(handle)
            return False

    def _reopen(self) -> bool:
        with self._lock:
            self.close()
            time.sleep(0.15)
            return self.open()

    def close(self) -> None:
        """关闭句柄，并取消所有线程上挂起的 I/O。"""
        with self._lock:
            handle, self.handle = self.handle, None
            if not handle:
                return
            try:
                k32.CancelIoEx(handle, None)     # 取消其它线程（读线程）挂起的读
                k32.CloseHandle(handle)
            except Exception:
                pass

    # ---- 收发 ----
    def _write(self, data: bytes) -> None:
        """发送一帧输出报告；超时或句柄失效抛 :class:`DeviceLost`。"""
        done = wt.DWORD()
        event = k32.CreateEventW(None, True, False, None)
        overlapped = OVERLAPPED()
        overlapped.hEvent = event
        buf = ctypes.create_string_buffer(data, len(data))
        try:
            ctypes.set_last_error(0)
            ok = k32.WriteFile(self.handle, buf, len(data), ctypes.byref(done),
                               ctypes.byref(overlapped))
            if not ok:
                err = ctypes.get_last_error()
                if err not in (0, _ERROR_IO_PENDING):
                    raise DeviceLost(f"WriteFile err={err}")
                if k32.WaitForSingleObject(event, _WRITE_TIMEOUT_MS) != 0:
                    k32.CancelIo(self.handle)
                    raise DeviceLost("WriteFile timeout")
                if not k32.GetOverlappedResult(self.handle, ctypes.byref(overlapped),
                                               ctypes.byref(done), False):
                    err = ctypes.get_last_error()
                    if err in (_ERROR_INVALID_HANDLE, _ERROR_DEVICE_NOT_CONNECTED):
                        raise DeviceLost(f"WriteFile overlapped err={err}")
                    raise DeviceLost(f"WriteFile failed err={err}")
        finally:
            k32.CloseHandle(event)

    def _read_blocking(self) -> Optional[bytes]:
        """阻塞读取一帧（不主动取消，避免丢掉刚到达的应答）。"""
        handle = self.handle
        if not handle:
            raise DeviceLost("no handle")
        rb = ctypes.create_string_buffer(self.in_len)
        done = wt.DWORD()
        event = k32.CreateEventW(None, True, False, None)
        overlapped = OVERLAPPED()
        overlapped.hEvent = event
        try:
            ctypes.set_last_error(0)
            ok = k32.ReadFile(handle, rb, self.in_len, ctypes.byref(done),
                              ctypes.byref(overlapped))
            if not ok:
                err = ctypes.get_last_error()
                if err not in (0, _ERROR_IO_PENDING):
                    raise DeviceLost(f"ReadFile err={err}")
                k32.WaitForSingleObject(event, _INFINITE)
                if not k32.GetOverlappedResult(handle, ctypes.byref(overlapped),
                                               ctypes.byref(done), False):
                    raise DeviceLost(f"ReadFile failed err={ctypes.get_last_error()}")
            return bytes(rb.raw[:done.value]) if done.value else None
        finally:
            k32.CloseHandle(event)

    # ---- 常驻读线程 ----
    def start(self) -> None:
        """启动后台读线程（已启动则什么也不做）。"""
        with self._lock:
            if self._reader and self._reader.is_alive():
                return
            self._stop = False
            if not self.handle and not self.open():
                return
            self._reader = threading.Thread(target=self._reader_loop, daemon=True,
                                            name="hid-reader")
            self._reader.start()

    def _reader_loop(self) -> None:
        while not self._stop:
            with self._lock:
                has_handle = self.handle is not None
            if not has_handle:
                self._reopen()
                time.sleep(0.3)
                continue
            try:
                frame = self._read_blocking()
            except DeviceLost:
                if self._stop:
                    break
                self._reopen()
                time.sleep(0.3)
                continue
            if frame and len(frame) >= 3 and frame[0] == REPORT_ID:
                self._cache[frame[1]] = (time.time(), frame)

    def stop(self) -> None:
        """停止读线程并释放设备。"""
        self._stop = True
        self.close()
        reader, self._reader = self._reader, None
        if reader and reader is not threading.current_thread():
            reader.join(timeout=1.0)

    # ---- 查询 ----
    def command(self, cmd: int, params: bytes = b"", timeout: float = DEFAULT_TIMEOUT,
                resend: float = DEFAULT_RESEND) -> Optional[bytes]:
        """发送命令并返回本次发送后到达的第一帧数据应答（自动跳过 ACK 帧）。

        在 ``timeout`` 秒内每隔 ``resend`` 秒补发一次；接收器对高频查询会
        完全不响应，因此 ``resend`` 不建议小于 2.5 秒。
        """
        self.start()
        sent_at = time.time()
        deadline = sent_at + timeout
        next_send = 0.0
        while True:
            now = time.time()
            if now >= next_send:
                try:
                    self._write(build_frame(cmd, params))
                    next_send = now + resend
                except DeviceLost:
                    if not self._reopen():
                        return None
                    next_send = 0.0
                    continue
            hit = self._cache.get(cmd)
            if (hit and hit[0] >= sent_at and len(hit[1]) >= 7
                    and hit[1][0] == REPORT_ID and hit[1][2] == 0):
                return hit[1]
            if time.time() >= deadline:
                return None
            time.sleep(POLL_INTERVAL)

    def battery(self, timeout: float = DEFAULT_TIMEOUT) -> Optional[BatteryStatus]:
        """读取一次电量；超时或未解析到有效帧时返回 ``None``。"""
        frame = self.command(CMD_BATTERY, timeout=timeout)
        if not frame:
            return None
        return parse_battery_frame(frame)


# ---------------------------------------------------------------- 命令行自检

def _main() -> int:
    mouse = MouseBattery()
    if not mouse.open():
        print(f"未找到无线接收器（VID {VENDOR_ID:04X} & PID {PRODUCT_ID:04X}），"
              f"请确认接收器已插入。")
        return 1
    print("设备:", mouse.path)
    try:
        status = mouse.battery()
    finally:
        mouse.stop()
    if status is None:
        print("未收到电量应答（鼠标可能处于休眠，移动一下鼠标后重试）。")
        return 1
    charging = "充电中" if status.charging else "电池供电"
    print(f"电量 {status.percent}%  {status.voltage_v:.2f} V  {charging}")
    print("原始应答:", status.raw.hex(" "))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
