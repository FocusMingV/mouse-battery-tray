"""核心模块单元测试（不访问真实硬件，可在 CI 中直接运行）。

运行::

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import http.server
import json
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

if sys.platform != "win32":
    raise unittest.SkipTest("本项目仅支持 Windows，跳过测试")

from icon import ICON_SIZE, battery_color, render_icon        # noqa: E402
from mouse_battery import (                                   # noqa: E402
    CMD_BATTERY, CHECKSUM_TOTAL, FRAME_LEN, REPORT_ID,
    build_frame, parse_battery_frame,
)
from notify import send_push                                  # noqa: E402

# 真机抓到的一帧 100% / 4224 mV 应答
SAMPLE_FRAME = bytes([
    0x08, 0x04, 0x00, 0x00, 0x00, 0x02, 0x64, 0x00, 0x10, 0x80,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x53,
])


class FrameTest(unittest.TestCase):
    def test_build_battery_query(self):
        frame = build_frame(CMD_BATTERY)
        self.assertEqual(len(frame), FRAME_LEN)
        self.assertEqual(frame[0], REPORT_ID)
        self.assertEqual(frame[1], CMD_BATTERY)
        self.assertEqual(sum(frame) % 256, CHECKSUM_TOTAL)
        self.assertEqual(frame[2:16], b"\x00" * 14)

    def test_build_with_params(self):
        frame = build_frame(0x03, b"\x01\x02")
        self.assertEqual(frame[2:4], b"\x01\x02")
        self.assertEqual(sum(frame) % 256, CHECKSUM_TOTAL)

    def test_build_rejects_too_long_params(self):
        with self.assertRaises(ValueError):
            build_frame(0x03, b"\x00" * 15)


class ParseBatteryTest(unittest.TestCase):
    def test_parse_full_battery_frame(self):
        status = parse_battery_frame(SAMPLE_FRAME)
        self.assertIsNotNone(status)
        self.assertEqual(status.percent, 100)
        self.assertFalse(status.charging)
        self.assertEqual(status.voltage_mv, 4224)
        self.assertAlmostEqual(status.voltage_v, 4.224)
        self.assertEqual(status.raw, SAMPLE_FRAME)

    def test_parse_charging_frame(self):
        frame = bytearray(SAMPLE_FRAME)
        frame[6] = 0x41                       # 65%
        frame[7] = 0x01                       # charging
        frame[8], frame[9] = 0x0F, 0x3C       # 3900 mV
        status = parse_battery_frame(bytes(frame))
        self.assertEqual(status.percent, 65)
        self.assertTrue(status.charging)
        self.assertEqual(status.voltage_mv, 3900)

    def test_rejects_ack_and_other_frames(self):
        ack = bytearray(SAMPLE_FRAME)
        ack[2] = 0x01
        self.assertIsNone(parse_battery_frame(bytes(ack)))
        other_cmd = bytearray(SAMPLE_FRAME)
        other_cmd[1] = 0x03
        self.assertIsNone(parse_battery_frame(bytes(other_cmd)))
        self.assertIsNone(parse_battery_frame(SAMPLE_FRAME[:9]))
        self.assertIsNone(parse_battery_frame(b"\x00" * FRAME_LEN))

    def test_percent_is_clamped(self):
        frame = bytearray(SAMPLE_FRAME)
        frame[6] = 0xFE
        self.assertEqual(parse_battery_frame(bytes(frame)).percent, 100)


class IconTest(unittest.TestCase):
    def test_size_and_alpha(self):
        pixels = render_icon(100, False, False, light=True)
        self.assertEqual(len(pixels), ICON_SIZE * ICON_SIZE * 4)
        alphas = pixels[3::4]
        self.assertIn(255, alphas)
        self.assertIn(0, alphas)

    def test_percent_is_clamped(self):
        self.assertEqual(render_icon(150, False, False, light=True),
                         render_icon(100, False, False, light=True))
        self.assertEqual(render_icon(-5, False, False, light=True),
                         render_icon(0, False, False, light=True))

    def test_states_are_distinguishable(self):
        normal = render_icon(50, False, False, light=True)
        charging = render_icon(50, True, False, light=True)
        offline = render_icon(50, False, True, light=True)
        empty = render_icon(0, False, False, light=True)
        self.assertNotEqual(normal, charging)
        self.assertNotEqual(normal, offline)
        self.assertNotEqual(empty, offline)          # 离线斜杠 ≠ 电量 0%

    def test_theme_changes_outline(self):
        self.assertNotEqual(render_icon(50, False, False, light=True),
                            render_icon(50, False, False, light=False))

    def test_battery_color_levels(self):
        self.assertEqual(battery_color(100, False), battery_color(55, False))
        self.assertNotEqual(battery_color(100, False), battery_color(50, False))
        self.assertNotEqual(battery_color(15, False), battery_color(5, False))
        self.assertEqual(battery_color(5, True), battery_color(100, True))


class _Collector(http.server.BaseHTTPRequestHandler):
    received = {}

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        type(self).received["body"] = self.rfile.read(length)
        type(self).received["path"] = self.path
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"errcode":0}')

    def log_message(self, *args):
        pass


class NotifyTest(unittest.TestCase):
    def test_disabled(self):
        ok, _ = send_push({"enabled": False, "target": "x"}, "hi")
        self.assertFalse(ok)

    def test_missing_target(self):
        ok, msg = send_push({"enabled": True, "provider": "wecom", "target": "  "}, "hi")
        self.assertFalse(ok)
        self.assertIn("未配置", msg)

    def test_unknown_provider(self):
        ok, msg = send_push({"enabled": True, "provider": "nope", "target": "http://127.0.0.1"},
                            "hi")
        self.assertFalse(ok)
        self.assertIn("不支持", msg)

    def test_wecom_payload_over_local_http(self):
        server = http.server.HTTPServer(("127.0.0.1", 0), _Collector)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            port = server.server_address[1]
            target = f"http://127.0.0.1:{port}/hook"
            ok, _ = send_push({"enabled": True, "provider": "wecom", "target": target}, "电量低")
            self.assertTrue(ok)
            payload = json.loads(_Collector.received["body"])
            self.assertEqual(payload["msgtype"], "text")
            self.assertEqual(payload["text"]["content"], "电量低")

            _Collector.received.clear()
            ok, _ = send_push({"enabled": True, "provider": "custom", "target": target}, "hello")
            self.assertTrue(ok)
            self.assertEqual(json.loads(_Collector.received["body"]), {"text": "hello"})
        finally:
            server.shutdown()
            server.server_close()


class ConfigMergeTest(unittest.TestCase):
    def test_defaults_and_nested_merge(self):
        from tray_app import _merge_config
        cfg = _merge_config({"poll_seconds": 30, "push": {"enabled": True}})
        self.assertEqual(cfg["poll_seconds"], 30)
        self.assertTrue(cfg["push"]["enabled"])
        self.assertEqual(cfg["push"]["provider"], "wecom")      # 未写的字段保留默认值
        self.assertIs(cfg["notify_low"], True)

    def test_invalid_int_config_falls_back(self):
        from tray_app import _cfg_int
        self.assertEqual(_cfg_int({}, "poll_seconds", 60), 60)
        self.assertEqual(_cfg_int({"poll_seconds": "abc"}, "poll_seconds", 60), 60)
        self.assertEqual(_cfg_int({"poll_seconds": "30"}, "poll_seconds", 60), 30)


if __name__ == "__main__":
    unittest.main()
