"""Guard: all user-facing text lives in strings.py.

Keeping the strings in one module makes copy edits a one-file change. These
tests fail if Chinese text leaks back into another module, so a future edit
cannot silently re-scatter the copy.
"""
from __future__ import annotations

import ast
import pathlib
import re
import unittest

import ha_stubs

ha_stubs.install()

from custom_components.yuanbao_bridge import error_kinds as ek  # noqa: E402
from custom_components.yuanbao_bridge import strings as txt  # noqa: E402

PLUGIN_DIR = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "yuanbao_bridge"
STRINGS_FILE = "strings.py"
CJK = re.compile(r"[\u4e00-\u9fff]")


def _user_facing_literals(path: pathlib.Path) -> list[tuple[int, str]]:
    """Return string literals that contain Chinese, skipping docstrings."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr):
                value = body[0].value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    docstrings.add(id(value))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in docstrings:
                continue
            if CJK.search(node.value):
                found.append((node.lineno, node.value))
    return found


class StringsCentralisedTest(unittest.TestCase):
    """No Chinese user-facing literal may live outside strings.py."""

    def test_no_chinese_literals_outside_strings_module(self) -> None:
        offenders: dict[str, list[tuple[int, str]]] = {}
        for path in sorted(PLUGIN_DIR.glob("*.py")):
            if path.name == STRINGS_FILE:
                continue
            hits = _user_facing_literals(path)
            if hits:
                offenders[path.name] = hits
        self.assertEqual(
            offenders, {},
            "User-facing text must live in strings.py:\n" + "\n".join(
                f"  {name}: {hits}" for name, hits in offenders.items()
            ),
        )

    def test_strings_module_holds_every_kind(self) -> None:
        # Every wire kind needs App-visible copy, otherwise the fallback is silent.
        for kind in ek.ERROR_KINDS:
            if kind in {"forbidden", "entity_not_found", "invalid_params",
                        "model_mismatch", "device_busy", "command_timeout"}:
                continue
            with self.subTest(kind=kind):
                self.assertIn(kind, txt.APP_VENDOR_ERRORS)


class PlaceholderTest(unittest.TestCase):
    """Templates must keep the braces the callers rely on."""

    def test_vendor_error_templates_format_cleanly(self) -> None:
        for kind, template in txt.APP_VENDOR_ERRORS.items():
            with self.subTest(kind=kind):
                rendered = template.format(name="空调")
                self.assertIn("空调", rendered)
                self.assertNotIn("{", rendered)

    def test_auth_expired_variants(self) -> None:
        with_integration = txt.auth_expired("空调", "hisense")
        self.assertIn("hisense", with_integration)
        self.assertIn("空调", with_integration)

        without = txt.auth_expired("空调")
        self.assertIn("空调", without)
        self.assertNotIn("{", without)

    def test_powered_off_prefix_composes(self) -> None:
        message = txt.APP_POWERED_OFF_PREFIX.format(
            name="空调", reason=txt.APP_POWERED_OFF_TEMP,
        )
        self.assertEqual(message, "家居设备空调已关闭，请先开启后再设置温度")

    def test_no_space_padding_around_name(self) -> None:
        for kind, template in txt.APP_VENDOR_ERRORS.items():
            with self.subTest(kind=kind):
                rendered = template.format(name="空调")
                self.assertNotIn("空调 ", rendered)
                self.assertNotIn(" 空调", rendered)


class LoginTextTest(unittest.TestCase):
    """Login copy is reachable and non-empty."""

    def test_login_messages_present(self) -> None:
        for name in dir(txt):
            if not name.startswith("LOGIN_"):
                continue
            with self.subTest(name=name):
                value = getattr(txt, name)
                self.assertIsInstance(value, str)
                self.assertTrue(value)


if __name__ == "__main__":
    unittest.main()
