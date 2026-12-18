"""托盘图标渲染：32×32 极简圆角矢量电池图标，6×6 超采样抗锯齿，纯标准库实现。

设计要点
--------
* 优雅横向圆角电池比例（Apple / Fluent 极简风）：1.9px 细腻圆角外壳 + 胶囊正极，
  内部带极淡磨砂底槽与 1.5px 透气留白，电量条从左向右平滑圆角填充；
* 低眩光高级语义色（翡翠绿 / 暖琥珀 / 珊瑚橙 / 绯红），带细腻纵向微渐变，并针对
  Windows 浅色与深色任务栏（``SystemUsesLightTheme``）分别微调明度与描边色；
* 充电时采用青碧绿填充 + 居中极简闪电（带干净留白描边，不与电量条粘连）；
* 离线（找不到接收器）用低饱和石板灰轮廓 + 圆头斜杠，与「电量 0%」明确区分。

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

BODY = (14.1, 16.0, 11.1, 7.4, 4.5)       # 横向极简圆角电池外壳
CAP = (28.25, 16.0, 1.2, 3.0, 1.2)        # 右侧胶囊正极
STROKE_WIDTH = 1.9                         # 外壳描边宽度
FILL_INSET = 1.45                          # 电量条与外壳内沿的透气留白
FILL_RADIUS = 2.4                          # 电量条圆角半径

_OFFLINE_SLASH = (10.1, 20.0, 18.1, 12.0)  # 离线圆头斜杠：(x1, y1, x2, y2)
_OFFLINE_SLASH_HALF_WIDTH = 0.95

# 居中极简闪电多边形（完整收在圆角外壳内，保持外轮廓流畅不断裂）
_BOLT = [
    (15.2, 10.2),
    (11.3, 16.3),
    (13.9, 16.3),
    (13.0, 21.8),
    (17.0, 15.6),
    (14.4, 15.6),
]
_BOLT_CENTER = (
    sum(p[0] for p in _BOLT) / len(_BOLT),
    sum(p[1] for p in _BOLT) / len(_BOLT),
)
_BOLT_HALO_SCALE = 1.24
_BOLT_HALO = [
    (_BOLT_CENTER[0] + (x - _BOLT_CENTER[0]) * _BOLT_HALO_SCALE,
     _BOLT_CENTER[1] + (y - _BOLT_CENTER[1]) * _BOLT_HALO_SCALE)
    for x, y in _BOLT
]

# ---------------------------------------------------------------- 配色（BGR）
# 低眩光现代语义色：浅色/深色任务栏分别微调明度，保持高级柔和质感

_COLOR_GREEN_LIGHT = (0x6C, 0xA3, 0x16)    # #16A36C 翡翠绿
_COLOR_AMBER_LIGHT = (0x20, 0x9A, 0xE5)    # #E59A20 暖琥珀
_COLOR_ORANGE_LIGHT = (0x2B, 0x63, 0xE8)   # #E8632B 珊瑚橙
_COLOR_RED_LIGHT = (0x49, 0x3E, 0xE0)      # #E03E49 绯红
_COLOR_CHARGE_LIGHT = (0x7B, 0xA8, 0x12)   # #12A87B 青碧绿

_COLOR_GREEN_DARK = (0x84, 0xC5, 0x22)     # #22C584
_COLOR_AMBER_DARK = (0x2E, 0xAA, 0xF2)     # #F2AA2E
_COLOR_ORANGE_DARK = (0x3A, 0x72, 0xF2)    # #F2723A
_COLOR_RED_DARK = (0x59, 0x4E, 0xF0)       # #F04E59
_COLOR_CHARGE_DARK = (0x90, 0xC2, 0x1E)    # #1EC290

_OUTLINE_ON_LIGHT = (0x34, 0x2D, 0x28)     # #282D34 冷静深炭灰描边
_OUTLINE_ON_DARK = (0xEF, 0xEC, 0xEB)      # #EBECEF 柔和暖白描边
_OFFLINE_ON_LIGHT = (0xA3, 0x96, 0x8E)     # #8E96A3 石板雾灰
_OFFLINE_ON_DARK = (0x80, 0x74, 0x6D)      # #6D7480 深石板灰

_TRACK_ON_LIGHT = (0xEA, 0xE5, 0xE2)       # #E2E5EA 浅色电池内槽淡底
_TRACK_ON_DARK = (0x36, 0x31, 0x2E)        # #2E3136 深色电池内槽淡底
_HALO_ON_LIGHT = (0xF5, 0xF4, 0xF3)        # #F3F4F5 浅色留白边
_HALO_ON_DARK = (0x24, 0x21, 0x1F)         # #1F2124 深色留白边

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


# ---------------------------------------------------------------- 色彩与几何工具

def _blend(c1: "tuple[int, int, int]", c2: "tuple[int, int, int]",
           t: float) -> "tuple[int, int, int]":
    """在两个 BGR 颜色间线性插值。"""
    inv = 1.0 - t
    return (
        int(c1[0] * inv + c2[0] * t + 0.5),
        int(c1[1] * inv + c2[1] * t + 0.5),
        int(c1[2] * inv + c2[2] * t + 0.5),
    )


def _shade(color: "tuple[int, int, int]", factor: float) -> "tuple[int, int, int]":
    """按比例微调亮度（> 0 提亮，< 0 压暗）。"""
    if factor >= 0.0:
        return _blend(color, (255, 255, 255), factor)
    return _blend(color, (16, 18, 22), -factor)


def _signed_distance_round_rect(x: float, y: float, cx: float, cy: float,
                                half_w: float, half_h: float, radius: float) -> float:
    """圆角矩形的有向距离（< 0 在内部），用于画平滑描边与圆角填充。"""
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

def battery_color(percent: float, charging: bool,
                  light: bool = True) -> "tuple[int, int, int]":
    """按电量与主题返回 BGR 填充色。"""
    if charging:
        return _COLOR_CHARGE_LIGHT if light else _COLOR_CHARGE_DARK
    if percent <= _LOW_BATTERY:
        return _COLOR_RED_LIGHT if light else _COLOR_RED_DARK
    if percent <= _MEDIUM_BATTERY:
        return _COLOR_ORANGE_LIGHT if light else _COLOR_ORANGE_DARK
    if percent <= _HIGH_BATTERY:
        return _COLOR_AMBER_LIGHT if light else _COLOR_AMBER_DARK
    return _COLOR_GREEN_LIGHT if light else _COLOR_GREEN_DARK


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
    :param charging: 是否正在充电（图标叠加极简闪电）
    :param offline: 是否离线（石板灰轮廓 + 圆头斜杠，不画电量）
    :param light: 浅色背景；``None`` 表示自动读取系统主题
    """
    if light is None:
        light = is_light_taskbar()
    if offline:
        outline = _OFFLINE_ON_LIGHT if light else _OFFLINE_ON_DARK
    else:
        outline = _OUTLINE_ON_LIGHT if light else _OUTLINE_ON_DARK
    fill_base = None if offline else battery_color(percent, charging, light=light)
    track_color = _TRACK_ON_LIGHT if light else _TRACK_ON_DARK
    halo = _HALO_ON_LIGHT if light else _HALO_ON_DARK

    cx, cy, half_w, half_h, radius = BODY
    cap_x, cap_y, cap_half_w, cap_half_h, cap_radius = CAP

    half_stroke = STROKE_WIDTH / 2.0
    inner_half_w = half_w - half_stroke - FILL_INSET
    inner_half_h = half_h - half_stroke - FILL_INSET

    # 横向从左向右平滑填充
    clamped = max(0.0, min(100.0, float(percent or 0)))
    left = cx - inner_half_w
    fill_width = 2.0 * inner_half_w * clamped / 100.0
    fill_half_w = max(0.0, fill_width / 2.0)
    fill_cx = left + fill_half_w
    fill_radius = min(FILL_RADIUS, fill_half_w, inner_half_h)

    fill_top = cy - inner_half_h
    inv_fill_h = 1.0 / (2.0 * inner_half_h)

    step = 1.0 / SUPERSAMPLE
    total_samples = SUPERSAMPLE * SUPERSAMPLE
    pixels = bytearray(ICON_SIZE * ICON_SIZE * 4)

    for py in range(ICON_SIZE):
        for px_x in range(ICON_SIZE):
            sum_b = sum_g = sum_r = 0
            covered = 0
            for sy in range(SUPERSAMPLE):
                y = py + (sy + 0.5) * step
                # 电量条纵向微渐变（顶部微亮、底部微沉，质感更通透）
                fill_color = None
                if fill_base is not None:
                    grad_t = max(0.0, min(1.0, (y - fill_top) * inv_fill_h))
                    fill_color = _shade(fill_base, 0.08 - 0.16 * grad_t)
                for sx in range(SUPERSAMPLE):
                    x = px_x + (sx + 0.5) * step
                    color = None
                    d_body = _signed_distance_round_rect(x, y, cx, cy, half_w, half_h, radius)
                    if (abs(d_body) <= half_stroke
                            or _signed_distance_round_rect(x, y, cap_x, cap_y,
                                                           cap_half_w, cap_half_h,
                                                           cap_radius) <= 0.0):
                        color = outline
                    elif d_body < -half_stroke:
                        # 电池内部先铺极淡磨砂底槽，再叠横向圆角电量条
                        color = track_color
                        if (fill_color is not None and fill_half_w > 0.25
                                and _signed_distance_round_rect(
                                    x, y, fill_cx, cy,
                                    fill_half_w, inner_half_h, fill_radius) <= 0.0):
                            color = fill_color

                    if charging and not offline and d_body < -half_stroke:
                        if _point_in_polygon(x, y, _BOLT_HALO):
                            color = halo
                        if _point_in_polygon(x, y, _BOLT):
                            color = outline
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
