"""文档与命令定义同步校验。

按「命令定义 + 帮助文档自动核对」的要求，强制保证：

* ``docs/CLI_REFERENCE.md`` 的命令小节、参数表、读写属性、默认值与 ``cli.COMMAND_SPECS`` 一致；
* 命令总览表覆盖全部命令且与 ``schema --json`` 清单一致；
* 退出码表与 ``cli.EXIT_CODES`` 一致，错误码表覆盖 ``src/cli.py`` 实际抛出的全部 ``error.code``；
* 文档中的每个 ``json`` 代码块都是合法 JSON；
* ``AGENT.md`` 覆盖全部命令并指向 ``docs/CLI_REFERENCE.md``，``README.md`` 指向两份文档。

任何 CLI 改动导致文档过时，本测试立即失败。
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

if sys.platform != "win32":
    raise unittest.SkipTest("本项目仅支持 Windows，跳过测试")

import cli  # noqa: E402

DOC_PATH = ROOT / "docs" / "CLI_REFERENCE.md"
AGENT_PATH = ROOT / "AGENT.md"
README_PATH = ROOT / "README.md"
SPEC_NAMES = {" ".join(spec.path): spec for spec in cli.COMMAND_SPECS}


def _section_after(text: str, heading: str) -> str:
    """取 ``## heading`` 到下一个 ``## `` 之间的内容。"""
    assert heading in text, f"缺少小节: {heading}"
    rest = text.split(heading, 1)[1]
    return re.split(r"^## ", rest, maxsplit=1, flags=re.M)[0]


def parse_command_sections(text: str) -> dict:
    """解析 ``### `command` `` 小节，返回 ``{command: body}``。"""
    pattern = re.compile(r"^### `([^`]+)`\s*$", re.M)
    matches = list(pattern.finditer(text))
    sections: dict = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.end():end]
        cut = re.search(r"^## ", body, re.M)
        if cut:
            body = body[:cut.start()]
        name = match.group(1)
        assert name not in sections, f"命令小节重复: {name}"
        sections[name] = body
    return sections


def parse_param_table(body: str) -> dict:
    """解析命令小节里 ``**参数**`` 下方的 Markdown 表格，返回 ``{name: (type, required, default)}``。"""
    assert "**参数**" in body, "命令小节缺少 **参数** 表格"
    rest = body.split("**参数**", 1)[1]
    table_lines = []
    started = False
    for line in rest.splitlines():
        stripped = line.strip()
        if stripped.startswith("|"):
            started = True
            table_lines.append(stripped)
        elif started:
            break
    rows: dict = {}
    for line in table_lines:
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 4:
            continue
        name_cell = cells[0]
        if not (name_cell.startswith("`") and name_cell.endswith("`")):
            continue                     # 表头 / 分隔行
        name = name_cell.strip("`")
        assert name not in rows, f"参数重复: {name}"
        rows[name] = (cells[1], cells[2], cells[3])
    return rows


def parse_overview(text: str) -> dict:
    section = _section_after(text, "## 命令总览")
    rows: dict = {}
    for line in section.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 5:
            continue
        first = cells[0]
        if not (first.startswith("`") and first.endswith("`")):
            continue
        name = first.strip("`")
        rows[name] = {"mode": cells[1], "confirm": cells[2], "dry_run": cells[3]}
    return rows


def parse_keyed_table(text: str, heading: str) -> dict:
    """解析首列为反引号键的两列表格（退出码表 / 错误码表，后者取前两列）。"""
    section = _section_after(text, heading)
    rows: dict = {}
    for line in section.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 2:
            continue
        first = cells[0]
        if not (first.startswith("`") and first.endswith("`")):
            continue
        key = first.strip("`")
        assert key not in rows, f"表格键重复: {key}"
        rows[key] = [cell.strip("`") for cell in cells[1:]]
    return rows


def expected_param_rows(spec: cli.CommandSpec) -> dict:
    rows: dict = {}
    for arg in spec.args:
        required = "是" if arg.kind == "positional" else "否"
        if arg.kind == "flag":
            default = "`false`"
        elif arg.default is None:
            default = "—"
        else:
            default = f"`{arg.default}`"
        rows[arg.name] = (arg.kind, required, default)
    rows["--json"] = ("flag", "否", "`false`")
    return rows


class DocsSyncTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = DOC_PATH.read_text(encoding="utf-8")
        cls.agent = AGENT_PATH.read_text(encoding="utf-8")
        cls.readme = README_PATH.read_text(encoding="utf-8")
        cls.sections = parse_command_sections(cls.doc)

    def test_command_sections_match_registry(self):
        self.assertEqual(set(self.sections), set(SPEC_NAMES),
                         "docs/CLI_REFERENCE.md 的命令小节与 cli.COMMAND_SPECS 不一致")

    def test_overview_table_matches_registry(self):
        overview = parse_overview(self.doc)
        self.assertEqual(set(overview), set(SPEC_NAMES),
                         "命令总览表与 cli.COMMAND_SPECS 不一致")
        for spec in cli.COMMAND_SPECS:
            name = " ".join(spec.path)
            row = overview[name]
            self.assertEqual(row["mode"], "写" if spec.mutating else "只读", name)
            self.assertEqual(row["confirm"], "是" if spec.requires_confirm else "否", name)
            self.assertEqual(row["dry_run"], "是" if spec.supports_dry_run else "否", name)

    def test_overview_matches_schema_payload(self):
        schema = cli.build_schema()
        overview = parse_overview(self.doc)
        schema_items = {item["command"]: item for item in schema["commands"]}
        self.assertEqual(set(overview), set(schema_items))
        for name, item in schema_items.items():
            row = overview[name]
            self.assertEqual(row["mode"], "写" if item["mutating"] else "只读", name)
            self.assertEqual(row["confirm"], "是" if item["requires_confirm"] else "否", name)
            self.assertEqual(row["dry_run"], "是" if item["supports_dry_run"] else "否", name)

    def test_parameter_tables_match_specs(self):
        for spec in cli.COMMAND_SPECS:
            name = " ".join(spec.path)
            with self.subTest(command=name):
                self.assertIn(name, self.sections, f"缺少命令小节: ### `{name}`")
                actual = parse_param_table(self.sections[name])
                expected = expected_param_rows(spec)
                self.assertEqual(set(actual), set(expected),
                                 f"{name} 参数列表与代码定义不一致（文档: {sorted(actual)}，代码: {sorted(expected)}）")
                for arg_name, expected_row in expected.items():
                    self.assertEqual(actual[arg_name], expected_row,
                                     f"{name} 参数 {arg_name} 的类型/必填/默认值与代码定义不一致")

    def test_every_command_section_has_json_example(self):
        for spec in cli.COMMAND_SPECS:
            name = " ".join(spec.path)
            body = self.sections[name]
            self.assertRegex(body, re.compile(r"```json\s*\n.*?```", re.S),
                             f"`{name}` 小节缺少 JSON 示例")

    def test_exit_code_table_matches_constants(self):
        table = parse_keyed_table(self.doc, "## 退出码")
        actual = {code: rest[0] for code, rest in table.items()}
        expected = {str(code): meaning for code, meaning in cli.EXIT_CODES.items()}
        self.assertEqual(actual, expected, "退出码表与 cli.EXIT_CODES 不一致")

    def test_error_code_table_covers_every_cli_error(self):
        table = parse_keyed_table(self.doc, "## 错误码")
        documented = {code: rest[0] for code, rest in table.items()}
        source = (ROOT / "src" / "cli.py").read_text(encoding="utf-8")
        raised = set(re.findall(r'CliError\(\s*"([A-Z_]+)"', source))
        self.assertTrue(raised, "未在 src/cli.py 中找到任何 CliError 错误码")
        self.assertEqual(set(documented), raised,
                         "错误码表与 src/cli.py 实际抛出的 error.code 不一致")
        valid_codes = {str(code) for code in cli.EXIT_CODES}
        for code, exit_code in documented.items():
            self.assertIn(exit_code, valid_codes, f"{code} 的退出码 {exit_code} 不在退出码表中")
            self.assertIn(exit_code, {str(value) for value in (1, 2, 3, 4, 5)},
                          f"{code} 应映射到非 0 退出码")

    def test_documented_error_exit_codes_match_behavior(self):
        """关键错误码的退出码与 CLI 文档保持一致（行为级抽查）。"""
        checks = [
            (cli.EXIT_USAGE, ("INVALID_ARGS", "INVALID_VALUE", "INVALID_CONFIG_KEY",
                              "CONFIG_INVALID", "CONFIG_SCHEMA_ERROR")),
            (cli.EXIT_CONFLICT, ("CONFIRM_REQUIRED", "ALREADY_RUNNING")),
            (cli.EXIT_NOT_FOUND, ("DEVICE_NOT_FOUND", "NO_RESPONSE",
                                  "TRAY_NOT_RUNNING", "PUSH_NOT_CONFIGURED")),
            (cli.EXIT_IO, ("IO_ERROR", "PUSH_FAILED", "START_FAILED", "STOP_TIMEOUT")),
            (cli.EXIT_INTERNAL, ("INTERNAL_ERROR",)),
        ]
        table = parse_keyed_table(self.doc, "## 错误码")
        for exit_code, codes in checks:
            for code in codes:
                self.assertEqual(int(table[code][0]), exit_code, code)

    def test_all_json_blocks_are_valid(self):
        blocks = re.findall(r"```json\s*\n(.*?)```", self.doc, re.S)
        self.assertGreaterEqual(len(blocks), 12, "CLI 参考手册中的 JSON 示例过少")
        for index, block in enumerate(blocks, 1):
            with self.subTest(block=index):
                try:
                    json.loads(block)
                except ValueError as exc:
                    self.fail(f"第 {index} 个 JSON 示例不合法: {exc}\n{block[:200]}")

    def test_agent_doc_covers_all_commands_and_references(self):
        self.assertIn("docs/CLI_REFERENCE.md", self.agent)
        for token in ("--json", "--dry-run", "--confirm", "schema --json",
                      "退出码", "`0`", "`2`", "`3`", "`4`", "`5`"):
            self.assertIn(token, self.agent, f"AGENT.md 缺少关键内容: {token}")
        for spec in cli.COMMAND_SPECS:
            name = " ".join(spec.path)
            self.assertIn(f"`{name}`", self.agent, f"AGENT.md 未覆盖命令: {name}")

    def test_readme_references_ai_cli_docs(self):
        for token in ("docs/CLI_REFERENCE.md", "AGENT.md", "--json",
                      "--dry-run", "--confirm", "schema --json"):
            self.assertIn(token, self.readme, f"README.md 缺少关键内容: {token}")


if __name__ == "__main__":
    unittest.main()
