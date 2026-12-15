"""CLI 行为测试：护栏、退出码、--json 纯度与各子命令。

不访问真实硬件 / 注册表 / 网络：硬件、注册表、托盘进程、推送发送全部打桩，
配置文件与日志写到临时目录。
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

if sys.platform != "win32":
    raise unittest.SkipTest("本项目仅支持 Windows，跳过测试")

import cli                      # noqa: E402
import mouse_battery as mb      # noqa: E402
import notify                   # noqa: E402
import tray_app                 # noqa: E402


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_json(argv):
    code, out, err = run_cli([*argv, "--json"])
    try:
        payload = json.loads(out)
    except ValueError as exc:
        raise AssertionError(f"--json 输出不是合法 JSON: {out!r}") from exc
    return code, payload, err


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


class CliTestBase(unittest.TestCase):
    """隔离 config.json / tray.log 到临时目录。"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmpdir = Path(tmp.name)
        self.cfg = self.tmpdir / "config.json"
        self.log_path = self.tmpdir / "tray.log"
        for target, value in (("CONFIG_PATH", str(self.cfg)), ("LOG_PATH", str(self.log_path))):
            patcher = mock.patch.object(tray_app, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)


# ---------------------------------------------------------------- 命令清单 / 解析器

class ManifestTest(unittest.TestCase):
    def test_every_spec_has_handler_and_vice_versa(self):
        self.assertEqual(set(cli.SPEC_BY_PATH), set(cli.HANDLERS))
        self.assertEqual(len(cli.COMMAND_SPECS), len(cli.SPEC_BY_PATH), "命令路径不能重复")

    def test_mutating_commands_declare_guards(self):
        for spec in cli.COMMAND_SPECS:
            names = {arg.name for arg in spec.args}
            if spec.mutating:
                self.assertTrue(spec.requires_confirm, spec.path)
                self.assertTrue(spec.supports_dry_run, spec.path)
                self.assertIn("--dry-run", names, spec.path)
                self.assertIn("--confirm", names, spec.path)
            else:
                self.assertFalse(spec.requires_confirm, spec.path)
                self.assertFalse(spec.supports_dry_run, spec.path)
                self.assertNotIn("--dry-run", names, spec.path)
                self.assertNotIn("--confirm", names, spec.path)

    def test_parser_registers_exact_commands(self):
        parser = cli.build_parser()
        paths = set()

        def collect(current, prefix=()):
            sub_actions = [a for a in current._actions
                           if isinstance(a, argparse._SubParsersAction)]
            if not sub_actions:
                if prefix:
                    paths.add(prefix)
                return
            for action in sub_actions:
                for name, child in action.choices.items():
                    collect(child, prefix + (name,))

        collect(parser)
        self.assertEqual(paths, set(cli.SPEC_BY_PATH))

    def test_parser_accepts_every_spec(self):
        parser = cli.build_parser()
        for spec in cli.COMMAND_SPECS:
            argv = list(spec.path)
            for arg in spec.args:
                if arg.kind == "positional":
                    argv.append("dummy")
            args = parser.parse_args(argv)
            self.assertIsNotNone(args)
            for arg in spec.args:
                if arg.kind == "positional":
                    continue
                attr = arg.name.lstrip("-").replace("-", "_")
                self.assertEqual(getattr(args, attr), False if arg.kind == "flag" else arg.default,
                                 f"{spec.path} {arg.name} 默认值不一致")

    def test_schema_json_lists_every_command_and_exit_code(self):
        code, payload, err = run_json(["schema"])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["version"], tray_app.APP_VERSION)
        self.assertEqual({tuple(c["path"]) for c in payload["commands"]}, set(cli.SPEC_BY_PATH))
        self.assertEqual({e["code"] for e in payload["exit_codes"]}, set(cli.EXIT_CODES))
        self.assertIn("--json", {o["name"] for o in payload["global_options"]})
        for item in payload["commands"]:
            spec = cli.SPEC_BY_PATH[tuple(item["path"])]
            self.assertEqual(item["mutating"], spec.mutating)
            self.assertEqual(item["requires_confirm"], spec.requires_confirm)
            self.assertEqual(item["supports_dry_run"], spec.supports_dry_run)


# ---------------------------------------------------------------- 全局行为

class GlobalBehaviorTest(CliTestBase):
    def test_help_exits_zero(self):
        code, out, _ = run_cli(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("usage:", out.lower())

    def test_unknown_command_exit_2_json(self):
        code, payload, _ = run_json(["nope"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["exit_code"], cli.EXIT_USAGE)
        self.assertEqual(payload["error"]["code"], "INVALID_ARGS")

    def test_missing_group_subcommand_exit_2(self):
        for group, actions in (("config", ["show", "validate", "set"]),
                               ("autostart", ["status", "enable", "disable"]),
                               ("push", ["test"]), ("tray", ["status", "start", "stop"])):
            code, payload, _ = run_json([group])
            self.assertEqual(code, cli.EXIT_USAGE)
            self.assertEqual(payload["error"]["code"], "INVALID_ARGS")
            self.assertEqual(payload["error"]["details"]["available"], actions)
            self.assertEqual(payload["command"], group)

    def test_invalid_option_values_exit_2(self):
        cases = [
            ["status", "--timeout", "abc"],
            ["status", "--timeout", "0"],
            ["status", "--timeout", "61"],
            ["logs", "--lines", "0"],
            ["logs", "--lines", "1001"],
            ["version", "--bogus"],
        ]
        for argv in cases:
            code, payload, _ = run_json(argv)
            self.assertEqual(code, cli.EXIT_USAGE, argv)
            self.assertFalse(payload["ok"], argv)
            self.assertIn(payload["error"]["code"], ("INVALID_ARGS", "INVALID_VALUE"), argv)

    def test_no_args_with_json_is_usage_error(self):
        code, payload, _ = run_json([])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(payload["error"]["code"], "INVALID_ARGS")

    def test_json_flag_can_appear_anywhere(self):
        for argv in (["--json", "config", "show"], ["config", "--json", "show"],
                     ["config", "show", "--json"]):
            code, out, _ = run_cli(argv)
            self.assertEqual(code, 0, argv)
            payload = json.loads(out)
            self.assertEqual(payload["source"], "defaults")

    def test_human_mode_error_goes_to_stderr(self):
        code, out, err = run_cli(["config", "set", "low_threshold", "25"])
        self.assertEqual(code, cli.EXIT_CONFLICT)
        self.assertEqual(out, "")
        self.assertIn("CONFIRM_REQUIRED", err)
        self.assertIn("退出码 3", err)

    def test_all_mutating_commands_require_confirm(self):
        argv_by_command = {
            "config set": ["low_threshold", "25"],
            "autostart enable": [], "autostart disable": [], "push test": [],
            "tray start": [], "tray stop": [],
        }
        mutating = [" ".join(s.path) for s in cli.COMMAND_SPECS if s.mutating]
        self.assertEqual(set(mutating), set(argv_by_command))
        for command, extra in argv_by_command.items():
            code, payload, _ = run_json([*command.split(), *extra])
            self.assertEqual(code, cli.EXIT_CONFLICT, command)
            self.assertEqual(payload["error"]["code"], "CONFIRM_REQUIRED", command)
            self.assertTrue(payload["error"]["details"]["requires_confirm"], command)


# ---------------------------------------------------------------- 配置

class ConfigTest(CliTestBase):
    def test_config_show_missing_is_read_only(self):
        code, payload, _ = run_json(["config", "show"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["source"], "defaults")
        self.assertFalse(payload["exists"])
        self.assertFalse(self.cfg.exists(), "config show 不得创建 config.json")
        self.assertEqual(payload["config"]["poll_seconds"], 60)

        code, payload, _ = run_json(["config", "validate"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["valid"])
        self.assertFalse(payload["exists"])
        self.assertFalse(self.cfg.exists())

    def test_config_set_requires_confirm_and_leaves_file_untouched(self):
        write_json(self.cfg, {"low_threshold": 20})
        before = self.cfg.read_text(encoding="utf-8")
        code, payload, _ = run_json(["config", "set", "low_threshold", "25"])
        self.assertEqual(code, cli.EXIT_CONFLICT)
        self.assertEqual(payload["error"]["code"], "CONFIRM_REQUIRED")
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), before)

    def test_config_set_dry_run_previews_without_writing(self):
        write_json(self.cfg, {"low_threshold": 20})
        before = self.cfg.read_text(encoding="utf-8")
        code, payload, _ = run_json(["config", "set", "low_threshold", "25", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["applied"])
        self.assertTrue(payload["changed"])
        self.assertEqual(payload["change"]["before"], 20)
        self.assertEqual(payload["change"]["after"], 25)
        self.assertEqual(payload["effective_after"]["low_threshold"], 25)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), before)

        # --dry-run 优先于 --confirm
        code, payload, _ = run_json(
            ["config", "set", "low_threshold", "25", "--dry-run", "--confirm"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), before)

    def test_config_set_confirm_writes_and_preserves_unknown_keys(self):
        write_json(self.cfg, {"poll_seconds": 30, "custom_note": "keep"})
        code, payload, _ = run_json(
            ["config", "set", "low_threshold", "25", "--confirm"])
        self.assertEqual(code, 0)
        self.assertFalse(payload["dry_run"])
        self.assertTrue(payload["applied"])
        self.assertTrue(payload["changed"])
        stored = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual(stored["poll_seconds"], 30)
        self.assertEqual(stored["custom_note"], "keep")
        self.assertEqual(stored["low_threshold"], 25)

        code, payload, _ = run_json(
            ["config", "set", "push.target", "https://example.com/hook", "--confirm"])
        self.assertEqual(code, 0)
        code, payload, _ = run_json(
            ["config", "set", "push.enabled", "true", "--confirm"])
        self.assertEqual(code, 0)
        stored = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertEqual(stored["push"], {"target": "https://example.com/hook", "enabled": True})

        code, shown, _ = run_json(["config", "show"])
        self.assertEqual(code, 0)
        self.assertEqual(shown["source"], "file")
        self.assertEqual(shown["config"]["low_threshold"], 25)
        self.assertEqual(shown["config"]["push"]["provider"], "wecom")   # 默认值补齐
        self.assertTrue(shown["config"]["push"]["on_low"])

    def test_config_set_idempotent(self):
        write_json(self.cfg, {"low_threshold": 20})
        before = self.cfg.read_text(encoding="utf-8")
        code, payload, _ = run_json(["config", "set", "low_threshold", "20", "--confirm"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["applied"])
        self.assertFalse(payload["changed"])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), before)

    def test_config_set_parses_bool_and_provider(self):
        write_json(self.cfg, {})
        for key, raw, expected in (("notify_low", "false", False),
                                   ("push.enabled", "1", True),
                                   ("push.provider", "ServerChan", "serverchan"),
                                   ("push.target", "  SCT123  ", "SCT123"),
                                   ("poll_seconds", "0x3C", 60)):
            code, payload, _ = run_json(["config", "set", key, raw, "--confirm"])
            self.assertEqual(code, 0, (key, raw, payload))
        stored = json.loads(self.cfg.read_text(encoding="utf-8"))
        self.assertIs(stored["notify_low"], False)
        self.assertIs(stored["push"]["enabled"], True)
        self.assertEqual(stored["push"]["provider"], "serverchan")
        self.assertEqual(stored["push"]["target"], "SCT123")
        self.assertEqual(stored["poll_seconds"], 60)

    def test_config_set_rejects_invalid_key_and_value(self):
        write_json(self.cfg, {"low_threshold": 20})
        before = self.cfg.read_text(encoding="utf-8")
        cases = [
            (["config", "set", "bogus_key", "1", "--confirm"], "INVALID_CONFIG_KEY"),
            (["config", "set", "low_threshold", "250", "--confirm"], "INVALID_VALUE"),
            (["config", "set", "low_threshold", "abc", "--confirm"], "INVALID_VALUE"),
            (["config", "set", "poll_seconds", "5", "--confirm"], "INVALID_VALUE"),
            (["config", "set", "notify_low", "maybe", "--confirm"], "INVALID_VALUE"),
            (["config", "set", "push.provider", "nope", "--confirm"], "INVALID_VALUE"),
            (["config", "set", "push.min_interval_minutes", "0", "--confirm"], "INVALID_VALUE"),
        ]
        for argv, expected in cases:
            code, payload, _ = run_json(argv)
            self.assertEqual(code, cli.EXIT_USAGE, argv)
            self.assertEqual(payload["error"]["code"], expected, argv)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), before)
        code, payload, _ = run_json(["config", "set", "bogus_key", "1", "--dry-run"])
        self.assertEqual(payload["error"]["details"]["allowed_keys"], sorted(cli.CONFIG_RULES))

    def test_config_validate_reports_schema_errors(self):
        write_json(self.cfg, {
            "poll_seconds": 5,
            "notify_low": "yes",
            "push": {"provider": "nope", "min_interval_minutes": 0, "extra": 1},
        })
        code, payload, _ = run_json(["config", "validate"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(payload["error"]["code"], "CONFIG_SCHEMA_ERROR")
        paths = {e["path"] for e in payload["error"]["details"]["errors"]}
        self.assertEqual(paths, {"poll_seconds", "notify_low", "push.provider",
                                 "push.min_interval_minutes"})
        warnings = {w["path"] for w in payload["error"]["details"]["warnings"]}
        self.assertIn("push.extra", warnings)

        before = self.cfg.read_text(encoding="utf-8")
        for argv, expected_code in (
                (["config", "show"], "CONFIG_INVALID"),
                (["config", "set", "low_threshold", "30", "--dry-run"], "CONFIG_INVALID"),
                (["config", "set", "low_threshold", "30", "--confirm"], "CONFIG_INVALID")):
            code, payload, _ = run_json(argv)
            self.assertEqual(code, cli.EXIT_USAGE, argv)
            self.assertEqual(payload["error"]["code"], expected_code, argv)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), before)

    def test_config_validate_malformed_json(self):
        self.cfg.write_text("{not json", encoding="utf-8")
        code, payload, _ = run_json(["config", "validate"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(payload["error"]["code"], "CONFIG_SCHEMA_ERROR")
        code, payload, _ = run_json(["config", "show"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(payload["error"]["code"], "CONFIG_INVALID")
        before = self.cfg.read_text(encoding="utf-8")
        code, payload, _ = run_json(["config", "set", "low_threshold", "30", "--confirm"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), before)

    def test_config_warnings_go_to_stderr_only(self):
        write_json(self.cfg, {"poll_seconds": 60, "future_option": 1})
        code, payload, err = run_json(["config", "validate"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["warnings"][0]["path"], "future_option")
        self.assertIn("[warn]", err)
        code, payload, err = run_json(["config", "show"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["warnings"][0]["path"], "future_option")
        self.assertIn("[warn]", err)

    def test_config_set_human_output(self):
        write_json(self.cfg, {"low_threshold": 20})
        code, out, err = run_cli(["config", "set", "low_threshold", "25", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("[dry-run]", out)
        self.assertEqual(err, "")
        code, out, _ = run_cli(["config", "set", "low_threshold", "25", "--confirm"])
        self.assertEqual(code, 0)
        self.assertIn("已更新 low_threshold", out)


# ---------------------------------------------------------------- 开机自启

class AutostartTest(CliTestBase):
    REG = "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\MouseBatteryTray"

    def _patches(self, state, apply_side_effect=None):
        state_mock = mock.Mock(return_value=state)
        apply_mock = mock.Mock(side_effect=apply_side_effect)
        cmd_mock = mock.Mock(return_value='"C:\\fake\\MouseBatteryTray.exe"')
        return state_mock, apply_mock, cmd_mock

    def _patch_all(self, state_mock, apply_mock, cmd_mock):
        for name, value in (("autostart_state", state_mock), ("apply_autostart", apply_mock),
                            ("autostart_command", cmd_mock)):
            patcher = mock.patch.object(tray_app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_status(self):
        state_mock, apply_mock, cmd_mock = self._patches(
            {"enabled": True, "value": '"C:\\old\\MouseBatteryTray.exe"', "registry_path": self.REG})
        self._patch_all(state_mock, apply_mock, cmd_mock)
        code, payload, _ = run_json(["autostart", "status"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["registry_path"], self.REG)
        apply_mock.assert_not_called()

    def test_enable_guard_dry_run_and_confirm(self):
        state_mock, apply_mock, cmd_mock = self._patches(
            {"enabled": False, "value": None, "registry_path": self.REG})
        self._patch_all(state_mock, apply_mock, cmd_mock)
        code, payload, _ = run_json(["autostart", "enable"])
        self.assertEqual(code, cli.EXIT_CONFLICT)
        self.assertEqual(payload["error"]["code"], "CONFIRM_REQUIRED")
        apply_mock.assert_not_called()

        code, payload, _ = run_json(["autostart", "enable", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["applied"])
        self.assertTrue(payload["changed"])
        self.assertEqual(payload["after"]["value"], '"C:\\fake\\MouseBatteryTray.exe"')
        apply_mock.assert_not_called()

        code, payload, _ = run_json(["autostart", "enable", "--confirm"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["applied"])
        self.assertTrue(payload["changed"])
        apply_mock.assert_called_once_with(True)

    def test_disable_already_disabled_is_noop(self):
        state_mock, apply_mock, cmd_mock = self._patches(
            {"enabled": False, "value": None, "registry_path": self.REG})
        self._patch_all(state_mock, apply_mock, cmd_mock)
        code, payload, _ = run_json(["autostart", "disable", "--confirm"])
        self.assertEqual(code, 0)
        self.assertFalse(payload["changed"])
        apply_mock.assert_not_called()

    def test_disable_enabled_calls_apply(self):
        state_mock, apply_mock, cmd_mock = self._patches(
            {"enabled": True, "value": '"C:\\fake\\MouseBatteryTray.exe"', "registry_path": self.REG})
        self._patch_all(state_mock, apply_mock, cmd_mock)
        code, payload, _ = run_json(["autostart", "disable", "--confirm"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["enabled"], False)
        self.assertIsNone(payload["value"])
        apply_mock.assert_called_once_with(False)

    def test_registry_errors_exit_5(self):
        state_mock, apply_mock, cmd_mock = self._patches({})
        state_mock.side_effect = OSError("access denied")
        self._patch_all(state_mock, apply_mock, cmd_mock)
        for argv in (["autostart", "status"], ["autostart", "enable", "--dry-run"]):
            code, payload, _ = run_json(argv)
            self.assertEqual(code, cli.EXIT_IO, argv)
            self.assertEqual(payload["error"]["code"], "IO_ERROR")

    def test_apply_error_exit_5(self):
        state_mock, apply_mock, cmd_mock = self._patches(
            {"enabled": False, "value": None, "registry_path": self.REG},
            apply_side_effect=OSError("cannot write"))
        self._patch_all(state_mock, apply_mock, cmd_mock)
        code, payload, _ = run_json(["autostart", "enable", "--confirm"])
        self.assertEqual(code, cli.EXIT_IO)
        self.assertEqual(payload["error"]["code"], "IO_ERROR")


# ---------------------------------------------------------------- 推送测试

class PushTest(CliTestBase):
    WECOM = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret-key-123"

    def _write_push_config(self, **push_overrides):
        cfg = {"push": {"enabled": False, "provider": "wecom", "target": self.WECOM,
                        "on_low": True, "min_interval_minutes": 30}}
        cfg["push"].update(push_overrides)
        write_json(self.cfg, cfg)

    def test_dry_run_redacts_secret_and_never_sends(self):
        self._write_push_config()
        with mock.patch.object(notify, "send_request", side_effect=AssertionError("不应发送")) as send:
            code, out, err = run_cli(["push", "test", "--dry-run", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertNotIn("secret-key-123", out)
        payload = json.loads(out)
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["applied"])
        self.assertEqual(payload["provider"], "wecom")
        self.assertIn("key=***", payload["target"])
        self.assertEqual(payload["request"]["body"]["msgtype"], "text")
        self.assertEqual(payload["request"]["body"]["text"]["content"], cli.DEFAULT_PUSH_TEST_TEXT)
        send.assert_not_called()

    def test_confirm_sends_custom_text(self):
        self._write_push_config()
        captured = {}

        def fake_send(request):
            captured["request"] = request
            return '{"errcode":0}'

        with mock.patch.object(notify, "send_request", side_effect=fake_send):
            code, out, _ = run_cli(
                ["push", "test", "--confirm", "--text", "hello mouse", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertFalse(payload["dry_run"])
        self.assertTrue(payload["applied"])
        self.assertTrue(payload["sent"])
        self.assertEqual(payload["response"], '{"errcode":0}')
        self.assertNotIn("secret-key-123", out)
        request = captured["request"]
        self.assertEqual(request.url, self.WECOM)
        self.assertEqual(json.loads(request.body.decode("utf-8"))["text"]["content"], "hello mouse")

    def test_send_failure_exit_5(self):
        self._write_push_config()
        with mock.patch.object(notify, "send_request", side_effect=OSError("network down")):
            code, payload, _ = run_json(["push", "test", "--confirm"])
        self.assertEqual(code, cli.EXIT_IO)
        self.assertEqual(payload["error"]["code"], "PUSH_FAILED")
        self.assertIn("network down", payload["error"]["details"]["response"])
        self.assertNotIn("secret-key-123", json.dumps(payload, ensure_ascii=False))

    def test_missing_target_exit_4(self):
        self._write_push_config(target="   ")
        for extra in (["--dry-run"], ["--confirm"]):
            code, payload, _ = run_json(["push", "test", *extra])
            self.assertEqual(code, cli.EXIT_NOT_FOUND, extra)
            self.assertEqual(payload["error"]["code"], "PUSH_NOT_CONFIGURED")
        with mock.patch.object(notify, "send_request") as send:
            run_json(["push", "test", "--confirm"])
            send.assert_not_called()

    def test_invalid_provider_in_config_exit_2(self):
        self._write_push_config(provider="nope")
        for extra in (["--dry-run"], ["--confirm"]):
            code, payload, _ = run_json(["push", "test", *extra])
            self.assertEqual(code, cli.EXIT_USAGE, extra)
            self.assertEqual(payload["error"]["code"], "CONFIG_INVALID")

    def test_pushplus_token_redacted_in_target_and_body(self):
        self._write_push_config(provider="pushplus", target="tok-secret-456")
        code, out, _ = run_cli(["push", "test", "--dry-run", "--json"])
        self.assertEqual(code, 0)
        self.assertNotIn("tok-secret-456", out)
        payload = json.loads(out)
        self.assertEqual(payload["target"], "***")
        self.assertEqual(payload["request"]["body"]["token"], "***")
        self.assertEqual(payload["request"]["body"]["content"], cli.DEFAULT_PUSH_TEST_TEXT)

    def test_empty_text_rejected(self):
        self._write_push_config()
        code, payload, _ = run_json(["push", "test", "--text", "  ", "--dry-run"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertEqual(payload["error"]["code"], "INVALID_VALUE")


# ---------------------------------------------------------------- 电量读取

class FakeMouse:
    found = True
    result = None
    error = None
    last = None

    def __init__(self):
        self.path = r"\\?\hid#vid_3554&pid_f55d&mi_01&col05#fake"
        self.stopped = False
        self.timeout = None
        FakeMouse.last = self

    def open(self):
        return FakeMouse.found

    def battery(self, timeout=mb.DEFAULT_TIMEOUT):
        self.timeout = timeout
        if FakeMouse.error is not None:
            raise FakeMouse.error
        return FakeMouse.result

    def stop(self):
        self.stopped = True


class StatusTest(CliTestBase):
    FRAME = bytes.fromhex("08040000000237000f3d000000000000c4")

    def setUp(self) -> None:
        super().setUp()
        FakeMouse.found = True
        FakeMouse.error = None
        FakeMouse.last = None
        FakeMouse.result = mb.BatteryStatus(percent=55, charging=False, voltage_mv=3901,
                                            raw=self.FRAME)
        patcher = mock.patch.object(mb, "MouseBattery", FakeMouse)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_status_success_json(self):
        write_json(self.cfg, {"low_threshold": 60})
        code, payload, err = run_json(["status", "--timeout", "3"])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(payload["percent"], 55)
        self.assertFalse(payload["charging"])
        self.assertEqual(payload["charging_text"], "电池供电")
        self.assertEqual(payload["voltage_mv"], 3901)
        self.assertEqual(payload["voltage_v"], 3.901)
        self.assertTrue(payload["is_low"])
        self.assertEqual(payload["low_threshold"], 60)
        self.assertEqual(payload["raw_hex"], "08 04 00 00 00 02 37 00 0f 3d 00 00 00 00 00 00 c4")
        self.assertIn("T", payload["read_at"])
        self.assertEqual(FakeMouse.last.timeout, 3.0)
        self.assertTrue(FakeMouse.last.stopped)

    def test_status_default_threshold_from_missing_config(self):
        code, payload, _ = run_json(["status"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["low_threshold"], 20)
        self.assertFalse(payload["is_low"])
        self.assertFalse(self.cfg.exists())

    def test_status_human_output(self):
        code, out, _ = run_cli(["status"])
        self.assertEqual(code, 0)
        self.assertIn("电量 55%", out)
        self.assertIn("3.90 V", out)
        self.assertIn("电池供电", out)

    def test_device_not_found_exit_4(self):
        FakeMouse.found = False
        code, payload, _ = run_json(["status"])
        self.assertEqual(code, cli.EXIT_NOT_FOUND)
        self.assertEqual(payload["error"]["code"], "DEVICE_NOT_FOUND")
        self.assertTrue(FakeMouse.last.stopped)

    def test_no_response_exit_4(self):
        FakeMouse.result = None
        code, payload, _ = run_json(["status"])
        self.assertEqual(code, cli.EXIT_NOT_FOUND)
        self.assertEqual(payload["error"]["code"], "NO_RESPONSE")
        self.assertTrue(FakeMouse.last.stopped)

    def test_device_lost_exit_4(self):
        FakeMouse.error = mb.DeviceLost("handle closed")
        code, payload, _ = run_json(["status"])
        self.assertEqual(code, cli.EXIT_NOT_FOUND)
        self.assertEqual(payload["error"]["code"], "NO_RESPONSE")
        self.assertTrue(FakeMouse.last.stopped)

    def test_device_command(self):
        with mock.patch.object(mb, "find_devices", return_value=[r"\\?\hid#a", r"\\?\hid#b"]):
            code, payload, _ = run_json(["device"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["devices"], [r"\\?\hid#a", r"\\?\hid#b"])
        self.assertEqual(payload["vid"], "3554")
        self.assertEqual(payload["pid"], "F55D")
        self.assertEqual(payload["usage_page"], "FF02")

    def test_device_command_not_found(self):
        with mock.patch.object(mb, "find_devices", return_value=[]):
            code, payload, _ = run_json(["device"])
        self.assertEqual(code, cli.EXIT_NOT_FOUND)
        self.assertEqual(payload["error"]["code"], "DEVICE_NOT_FOUND")
        self.assertEqual(payload["error"]["details"]["devices"], [])


# ---------------------------------------------------------------- doctor / logs / version

class DiagnosticsTest(CliTestBase):
    def _patch_env(self, *, device=None, tray=None, autostart=None):
        patches = [
            mock.patch.object(mb, "find_devices", return_value=device if device is not None else []),
            mock.patch.object(tray_app, "tray_process_info",
                              return_value=tray or {"running": False, "pid": None, "hwnd": None}),
            mock.patch.object(tray_app, "autostart_state",
                              return_value=autostart or {"enabled": False, "value": None,
                                                         "registry_path": "HKCU\\...\\MouseBatteryTray"}),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_doctor_healthy(self):
        self._patch_env(device=[r"\\?\hid#a"],
                        tray={"running": True, "pid": 1234, "hwnd": 77},
                        autostart={"enabled": True, "value": '"x.exe"',
                                   "registry_path": "HKCU\\...\\MouseBatteryTray"})
        self.log_path.write_text("line1\nline2\n", encoding="utf-8")
        code, payload, _ = run_json(["doctor"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["healthy"])
        self.assertEqual(payload["problems"], [])
        self.assertTrue(payload["checks"]["config"]["valid"])
        self.assertEqual(payload["checks"]["config"]["source"], "defaults")
        self.assertEqual(payload["checks"]["device"]["count"], 1)
        self.assertTrue(payload["checks"]["tray"]["running"])
        self.assertEqual(payload["checks"]["tray"]["pid"], 1234)
        self.assertTrue(payload["checks"]["autostart"]["enabled"])
        self.assertTrue(payload["checks"]["log"]["exists"])

    def test_doctor_reports_problems_but_exits_zero(self):
        self.cfg.write_text(json.dumps({"poll_seconds": 5}), encoding="utf-8")
        self._patch_env(device=[])
        code, payload, _ = run_json(["doctor"])
        self.assertEqual(code, 0)
        self.assertFalse(payload["healthy"])
        self.assertEqual(set(payload["problems"]), {"config", "device"})
        self.assertEqual(payload["checks"]["config"]["errors"][0]["path"], "poll_seconds")

    def test_doctor_human_output(self):
        self._patch_env(device=[], tray={"running": False, "pid": None, "hwnd": None})
        code, out, _ = run_cli(["doctor"])
        self.assertEqual(code, 0)
        self.assertIn("环境自检", out)
        self.assertIn("[FAIL] 接收器", out)

    def test_logs_tail(self):
        self.log_path.write_text("\n".join(f"line-{i}" for i in range(1, 6)), encoding="utf-8")
        code, payload, _ = run_json(["logs", "--lines", "2"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["lines"], ["line-4", "line-5"])
        self.assertEqual(payload["count"], 2)
        self.assertTrue(payload["exists"])
        code, out, _ = run_cli(["logs", "--lines", "1"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "line-5")

    def test_logs_missing_file_is_ok(self):
        code, payload, _ = run_json(["logs"])
        self.assertEqual(code, 0)
        self.assertFalse(payload["exists"])
        self.assertEqual(payload["lines"], [])

    def test_logs_read_error_exit_5(self):
        self.log_path.write_text("x\n", encoding="utf-8")
        with mock.patch("builtins.open", side_effect=PermissionError("denied")):
            code, payload, _ = run_json(["logs"])
        self.assertEqual(code, cli.EXIT_IO)
        self.assertEqual(payload["error"]["code"], "IO_ERROR")

    def test_version(self):
        code, payload, _ = run_json(["version"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["name"], "MouseBatteryTray")
        self.assertEqual(payload["version"], tray_app.APP_VERSION)
        code, out, _ = run_cli(["version"])
        self.assertEqual(code, 0)
        self.assertIn(tray_app.APP_VERSION, out)


# ---------------------------------------------------------------- 托盘进程管理

class TrayTest(CliTestBase):
    IDLE = {"running": False, "pid": None, "hwnd": None}
    RUNNING = {"running": True, "pid": 4321, "hwnd": 99}

    def _patch(self, name, **kwargs):
        patcher = mock.patch.object(tray_app, name, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def test_status(self):
        self._patch("tray_process_info", return_value=self.RUNNING)
        code, payload, _ = run_json(["tray", "status"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["running"])
        self.assertEqual(payload["pid"], 4321)

    def test_start_dry_run_does_not_spawn(self):
        self._patch("tray_process_info", return_value=self.IDLE)
        self._patch("tray_command", return_value=["C:\\fake\\MouseBatteryTray.exe"])
        self._patch("app_dir", return_value=str(self.tmpdir))
        with mock.patch.object(cli.subprocess, "Popen", side_effect=AssertionError("不应启动")) as popen:
            code, payload, _ = run_json(["tray", "start", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["dry_run"])
        self.assertTrue(payload["would_start"])
        self.assertEqual(payload["launch_command"], ["C:\\fake\\MouseBatteryTray.exe"])
        popen.assert_not_called()

    def test_start_guard(self):
        self._patch("tray_process_info", return_value=self.IDLE)
        self._patch("tray_command", return_value=["C:\\fake\\MouseBatteryTray.exe"])
        self._patch("app_dir", return_value=str(self.tmpdir))
        with mock.patch.object(cli.subprocess, "Popen") as popen:
            code, payload, _ = run_json(["tray", "start"])
        self.assertEqual(code, cli.EXIT_CONFLICT)
        self.assertEqual(payload["error"]["code"], "CONFIRM_REQUIRED")
        popen.assert_not_called()

    def test_start_already_running_conflict(self):
        self._patch("tray_process_info", return_value=self.RUNNING)
        self._patch("tray_command", return_value=["C:\\fake\\MouseBatteryTray.exe"])
        self._patch("app_dir", return_value=str(self.tmpdir))
        with mock.patch.object(cli.subprocess, "Popen") as popen:
            code, payload, _ = run_json(["tray", "start", "--confirm"])
        self.assertEqual(code, cli.EXIT_CONFLICT)
        self.assertEqual(payload["error"]["code"], "ALREADY_RUNNING")
        self.assertEqual(payload["error"]["details"]["pid"], 4321)
        popen.assert_not_called()

    def test_start_spawns_detached_process(self):
        self._patch("tray_command", return_value=["C:\\fake\\MouseBatteryTray.exe"])
        self._patch("app_dir", return_value=str(self.tmpdir))
        info_mock = self._patch("tray_process_info",
                                side_effect=[self.IDLE, self.RUNNING])
        fake_proc = SimpleNamespace(pid=555)
        fake_env = {"PATH": "x", "_PYI_ARCHIVE_FILE": "archive", "_PYI_PARENT_PROCESS_LEVEL": "1",
                    "_PYI_SPLASH_IPC": "1", "PYINSTALLER_RESET_ENVIRONMENT": "1",
                    "KEEP_ME": "yes"}
        with mock.patch.dict(cli.os.environ, fake_env, clear=True), \
                mock.patch.object(cli.subprocess, "Popen", return_value=fake_proc) as popen:
            code, payload, _ = run_json(["tray", "start", "--confirm"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["started"])
        self.assertEqual(payload["pid"], 4321)
        self.assertEqual(payload["process_pid"], 555)
        self.assertEqual(info_mock.call_count, 2)
        args, kwargs = popen.call_args
        self.assertEqual(args[0], ["C:\\fake\\MouseBatteryTray.exe"])
        self.assertEqual(kwargs["cwd"], str(self.tmpdir))
        self.assertEqual(kwargs["stdin"], cli.subprocess.DEVNULL)
        self.assertTrue(kwargs["creationflags"] & cli.subprocess.DETACHED_PROCESS)
        child_env = kwargs["env"]
        self.assertFalse([k for k in child_env if k.startswith("_PYI_")])
        self.assertEqual(child_env["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.assertEqual(child_env["KEEP_ME"], "yes")

    def test_start_timeout_exit_5(self):
        self._patch("tray_command", return_value=["C:\\fake\\MouseBatteryTray.exe"])
        self._patch("app_dir", return_value=str(self.tmpdir))
        self._patch("tray_process_info", return_value=self.IDLE)
        fake_proc = SimpleNamespace(pid=556)
        with mock.patch.object(cli.subprocess, "Popen", return_value=fake_proc), \
                mock.patch.object(cli.time, "time", side_effect=[0.0, 10.0]):
            code, payload, _ = run_json(["tray", "start", "--confirm"])
        self.assertEqual(code, cli.EXIT_IO)
        self.assertEqual(payload["error"]["code"], "START_FAILED")

    def test_stop_guard_and_dry_run(self):
        self._patch("tray_process_info", return_value=self.RUNNING)
        with mock.patch.object(tray_app, "request_tray_quit") as quit_mock:
            code, payload, _ = run_json(["tray", "stop"])
            self.assertEqual(code, cli.EXIT_CONFLICT)
            self.assertEqual(payload["error"]["code"], "CONFIRM_REQUIRED")
            code, payload, _ = run_json(["tray", "stop", "--dry-run"])
            self.assertEqual(code, 0)
            self.assertTrue(payload["would_stop"])
            self.assertEqual(payload["pid"], 4321)
            quit_mock.assert_not_called()

    def test_stop_confirm(self):
        info_mock = self._patch("tray_process_info",
                                side_effect=[self.RUNNING, self.IDLE])
        with mock.patch.object(tray_app, "request_tray_quit", return_value=True) as quit_mock:
            code, payload, _ = run_json(["tray", "stop", "--confirm"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["stopped"])
        self.assertEqual(payload["pid"], 4321)
        quit_mock.assert_called_once_with(99)
        self.assertEqual(info_mock.call_count, 2)

    def test_stop_not_running_exit_4(self):
        self._patch("tray_process_info", return_value=self.IDLE)
        with mock.patch.object(tray_app, "request_tray_quit") as quit_mock:
            code, payload, _ = run_json(["tray", "stop", "--confirm"])
        self.assertEqual(code, cli.EXIT_NOT_FOUND)
        self.assertEqual(payload["error"]["code"], "TRAY_NOT_RUNNING")
        quit_mock.assert_not_called()

    def test_stop_request_failure_exit_5(self):
        self._patch("tray_process_info", return_value=self.RUNNING)
        with mock.patch.object(tray_app, "request_tray_quit", return_value=False):
            code, payload, _ = run_json(["tray", "stop", "--confirm"])
        self.assertEqual(code, cli.EXIT_IO)
        self.assertEqual(payload["error"]["code"], "IO_ERROR")

    def test_stop_timeout_exit_5(self):
        self._patch("tray_process_info", return_value=self.RUNNING)
        with mock.patch.object(tray_app, "request_tray_quit", return_value=True), \
                mock.patch.object(cli.time, "time", side_effect=[0.0, 10.0]):
            code, payload, _ = run_json(["tray", "stop", "--confirm"])
        self.assertEqual(code, cli.EXIT_IO)
        self.assertEqual(payload["error"]["code"], "STOP_TIMEOUT")


if __name__ == "__main__":
    unittest.main()
