"""托盘图标渲染：32×32 矢量电池图标，6×6 超采样抗锯齿，纯标准库实现。

设计要点
--------
* 圆角矩形 SDF 画外壳描边，内嵌留白 1.2px 的电量条，正极做成实心圆角块；
* 闪电用折线多边形，并外扩一圈留白边，与电量条相交时不糊在一起；
* 描边色跟随 Windows 深浅主题（``SystemUsesLightTheme``），浅色任务栏用
  深灰、深色任务栏用近白；
* 离线（找不到接收器）用灰色轮廓 + 一道斜杠，与「电量 0%」区分。

公开接口::

    render_icon(percent, charging, offline, light=None) -> bytes   # 32×32 BGRA，顶行优先
    make_icon(percent, charging, offline) -> int                  # HICON 句柄
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import math
import sys
import winreg
from typing import Optional

if sys.platform != "win32":
    raise ImportError("icon.py 仅支持 Windows")

# ---------------------------------------------------------------- 几何参数
# 坐标均为 32×32 画布内的浮点单位：(cx, cy, 半宽, 半高, 圆角半径)

ICON_SIZE = 32
SUPERSAMPLE = 6

BODY = (14.6, 16.0, 9.6, 10.2, 4.0)       # 电池外壳
CAP = (26.6, 16.0, 1.5, 3.2, 1.4)         # 正极凸起（实心圆角块）
STROKE_WIDTH = 2.1                         # 外壳描边宽度
FILL_INSET = 1.2                           # 电量条与外壳内沿的留白
FILL_RADIUS = 1.7                          # 电量条顶端圆角

_OFFLINE_SLASH = (9.4, 21.4, 19.9, 10.6)  # 离线斜杠：(x1, y1, x2, y2)
_OFFLINE_SLASH_HALF_WIDTH = 1.05

# 闪电多边形（顺时针顶点）
_BOLT = [(16.6, 8.6), (11.4, 16.6), (14.9, 16.6), (13.3, 23.4), (19.0, 14.6), (15.5, 14.6)]
_BOLT_CENTER = (sum(p[0] for p in _BOLT) / len(_BOLT),
                sum(p[1] for p in _BOLT) / len(_BOLT))
_BOLT_HALO_SCALE = 1.22
_BOLT_HALO = [(_BOLT_CENTER[0] + (x - _BOLT_CENTER[0]) * _BOLT_HALO_SCALE,
               _BOLT_CENTER[1] + (y - _BOLT_CENTER[1]) * _BOLT_HALO_SCALE)
              for x, y in _BOLT]

# ---------------------------------------------------------------- 配色（BGR）

_COLOR_GREEN = (0x59, 0xC7, 0x34)         # #34C759
_COLOR_AMBER = (0x1F, 0xB0, 0xFF)         # #FFB01F
_COLOR_ORANGE = (0x00, 0x8A, 0xFF)        # #FF8A00
_COLOR_RED = (0x30, 0x3B, 0xFF)           # #FF3B30

_OUTLINE_ON_LIGHT = (0x1F, 0x1F, 0x1F)    # 浅色任务栏：深灰描边
_OUTLINE_ON_DARK = (0xF0, 0xF0, 0xF0)     # 深色任务栏：近白描边
_OFFLINE_ON_LIGHT = (0x9A, 0x9A, 0x9A)
_OFFLINE_ON_DARK = (0x7C, 0x7C, 0x7C)
_HALO_ON_LIGHT = (0xFF, 0xFF, 0xFF)
_HALO_ON_DARK = (0x2E, 0x2E, 0x2E)

_LOW_BATTERY = 10
_MEDIUM_BATTERY = 20
_HIGH_BATTERY = 50

# ---------------------------------------------------------------- Win32 声明

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class _ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]


user32.GetDC.restype = wt.HDC
user32.GetDC.argtypes = [wt.HWND]
user32.ReleaseDC.restype = ctypes.c_int
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.CreateIconIndirect.restype = wt.HICON
user32.CreateIconIndirect.argtypes = [ctypes.POINTER(_ICONINFO)]
user32.DestroyIcon.restype = wt.BOOL
user32.DestroyIcon.argtypes = [wt.HICON]

gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(_BITMAPINFOHEADER), wt.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
gdi32.CreateBitmap.restype = wt.HBITMAP
gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, ctypes.c_void_p]
gdi32.DeleteObject.restype = wt.BOOL
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]


# ---------------------------------------------------------------- 几何工具

def _signed_distance_round_rect(x: float, y: float, cx: float, cy: float,
                                half_w: float, half_h: float, radius: float) -> float:
    """圆角矩形的有向距离（< 0 在内部），用于画平滑描边。"""
    radius = min(radius, half_w, half_h)
    dx = abs(x - cx) - (half_w - radius)
    dy = abs(y - cy) - (half_h - radius)
    if dx > 0 and dy > 0:
        return math.hypot(dx, dy) - radius
    return max(dx, dy) - radius


def _distance_to_segment(x: float, y: float, x1: float, y1: float,
                         x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    length_sq = dx * dx + dy * dy
    t = 0.0 if length_sq == 0 else max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / length_sq))
    return math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))


def _point_in_polygon(x: float, y: float, points: "list[tuple[float, float]]") -> bool:
    """射线法判断点是否在多边形内。"""
    inside = False
    count = len(points)
    for i in range(count):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % count]
        if (y1 > y) != (y2 > y):
            if x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


# ---------------------------------------------------------------- 图标生成

def battery_color(percent: float, charging: bool) -> "tuple[int, int, int]":
    """按电量返回 BGR 填充色。"""
    if charging:
        return _COLOR_GREEN
    if percent <= _LOW_BATTERY:
        return _COLOR_RED
    if percent <= _MEDIUM_BATTERY:
        return _COLOR_ORANGE
    if percent <= _HIGH_BATTERY:
        return _COLOR_AMBER
    return _COLOR_GREEN


def is_light_taskbar() -> bool:
    """当前是否使用浅色任务栏（浅色主题）。"""
    try:
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            value, _ = winreg.QueryValueEx(key, "SystemUsesLightTheme")
            return bool(value)
    except OSError:
        return False


def render_icon(percent: float, charging: bool, offline: bool,
                light: Optional[bool] = None) -> bytes:
    """渲染 32×32 BGRA 像素（顶行优先，非预乘 alpha）。

    :param percent: 电量 0..100（越界会被截断）
    :param charging: 是否正在充电（图标叠加闪电）
    :param offline: 是否离线（灰色轮廓 + 斜杠，不画电量）
    :param light: 浅色背景；``None`` 表示自动读取系统主题
    """
    if light is None:
        light = is_light_taskbar()
    if offline:
        outline = _OFFLINE_ON_LIGHT if light else _OFFLINE_ON_DARK
    else:
        outline = _OUTLINE_ON_LIGHT if light else _OUTLINE_ON_DARK
    fill_color = None if offline else battery_color(percent, charging)
    halo = _HALO_ON_LIGHT if light else _HALO_ON_DARK

    cx, cy, half_w, half_h, radius = BODY
    cap_x, cap_y, cap_half_w, cap_half_h, cap_radius = CAP

    inner_half_w = half_w - STROKE_WIDTH / 2 - FILL_INSET
    inner_half_h = half_h - STROKE_WIDTH / 2 - FILL_INSET
    bottom = cy + inner_half_h
    clamped = max(0.0, min(100.0, float(percent or 0)))
    top = bottom - 2 * inner_half_h * clamped / 100.0
    fill_half_h = max(0.0, (bottom - top) / 2.0)
    fill_cy = (bottom + top) / 2.0
    fill_radius = min(FILL_RADIUS, fill_half_h)

    step = 1.0 / SUPERSAMPLE
    total_samples = SUPERSAMPLE * SUPERSAMPLE
    half_stroke = STROKE_WIDTH / 2
    pixels = bytearray(ICON_SIZE * ICON_SIZE * 4)

    for py in range(ICON_SIZE):
        for px_x in range(ICON_SIZE):
            sum_b = sum_g = sum_r = 0
            covered = 0
            for sy in range(SUPERSAMPLE):
                y = py + (sy + 0.5) * step
                for sx in range(SUPERSAMPLE):
                    x = px_x + (sx + 0.5) * step
                    color = None
                    if (abs(_signed_distance_round_rect(x, y, cx, cy, half_w, half_h, radius))
                            <= half_stroke
                            or _signed_distance_round_rect(x, y, cap_x, cap_y,
                                                           cap_half_w, cap_half_h,
                                                           cap_radius) <= 0):
                        color = outline
                    elif fill_half_h > 0.2 and _signed_distance_round_rect(
                            x, y, cx, fill_cy, inner_half_w, fill_half_h, fill_radius) <= 0:
                        color = fill_color
                    if charging and not offline:
                        if _point_in_polygon(x, y, _BOLT_HALO):
                            color = halo              # 与电量条相交处留白
                        if _point_in_polygon(x, y, _BOLT):
                            color = outline           # 闪电用描边色，深浅主题都清晰
                    if offline and _distance_to_segment(
                            x, y, *_OFFLINE_SLASH) <= _OFFLINE_SLASH_HALF_WIDTH:
                        color = outline
                    if color is not None:
                        sum_b += color[0]
                        sum_g += color[1]
                        sum_r += color[2]
                        covered += 1
            if covered:
                index = (py * ICON_SIZE + px_x) * 4
                pixels[index] = sum_b // covered
                pixels[index + 1] = sum_g // covered
                pixels[index + 2] = sum_r // covered
                pixels[index + 3] = covered * 255 // total_samples
    return bytes(pixels)


def make_icon(percent: float, charging: bool, offline: bool) -> int:
    """渲染并返回一个 HICON 句柄；调用方用完后需 ``DestroyIcon``。"""
    pixels = render_icon(percent, charging, offline)
    hdc = user32.GetDC(None)
    header = _BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(header)
    header.biWidth = ICON_SIZE
    header.biHeight = -ICON_SIZE              # 负数 = 顶行优先
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = 0                   # BI_RGB
    bits = ctypes.c_void_p()
    color = gdi32.CreateDIBSection(hdc, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
    ctypes.memmove(bits.value, pixels, len(pixels))
    mask = gdi32.CreateBitmap(ICON_SIZE, ICON_SIZE, 1, 1, None)
    try:
        icon_info = _ICONINFO(1, 0, 0, mask, color)
        return user32.CreateIconIndirect(ctypes.byref(icon_info))
    finally:
        gdi32.DeleteObject(color)
        gdi32.DeleteObject(mask)
        user32.ReleaseDC(None, hdc)
