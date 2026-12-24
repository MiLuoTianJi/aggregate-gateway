"""打包配置回归：产物名、版本资源、图标与发布路径保持一致。"""
from __future__ import annotations

import ast
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "Agent-Bridge.spec"
RELEASE = ROOT / "make_release.py"
VERSION = ROOT / "version_info.txt"
ICON = ROOT / "app.ico"
SMOKE = ROOT.parent / "validation" / "smoke_desktop.py"


def spec_datas():
    tree = ast.parse(SPEC.read_text(encoding="utf-8"), str(SPEC))
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "datas":
            return ast.literal_eval(node.value)
    raise AssertionError("spec has no datas list")


def ico_entries(path):
    data = path.read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert reserved == 0 and kind == 1
    entries = []
    for index in range(count):
        offset = 6 + index * 16
        width, height, _, _, planes, bpp, size, start = struct.unpack("<BBBBHHII", data[offset:offset + 16])
        blob = data[start:start + size]
        entries.append({"width": width or 256, "height": height or 256, "bpp": bpp, "png": blob[:8] == b"\x89PNG\r\n\x1a\n", "bytes": size})
    return entries


class PackagingTest(unittest.TestCase):
    def test_spec_names_new_binary_and_resources(self):
        text = SPEC.read_text(encoding="utf-8")
        self.assertIn("name='Aggregate-Gateway'", text)
        self.assertIn("icon=['app.ico']", text)
        self.assertIn("version='version_info.txt'", text)

    def test_spec_data_files_exist(self):
        missing = [source for source, _ in spec_datas() if not (ROOT / source).exists()]
        self.assertEqual(missing, [])

    def test_icon_has_visible_multi_size_png_frames(self):
        entries = ico_entries(ICON)
        self.assertGreaterEqual(len(entries), 5)
        self.assertIn(256, [item["width"] for item in entries])
        for item in entries:
            self.assertTrue(item["png"], item)
            self.assertGreater(item["bytes"], 200, item)

    def test_version_resource_strings(self):
        text = VERSION.read_text(encoding="utf-8")
        self.assertIn("StringStruct('ProductName', '聚合网关')", text)
        self.assertIn("StringStruct('FileVersion', '0.3.0.0')", text)
        self.assertIn("StringStruct('OriginalFilename', '聚合网关.exe')", text)

    def test_release_copies_new_names(self):
        text = RELEASE.read_text(encoding="utf-8")
        self.assertIn('root / "dist" / "Aggregate-Gateway.exe"', text)
        self.assertIn('out / "聚合网关.exe"', text)
        self.assertIn("聚合网关.sha256", text)
        self.assertIn("prune_legacy()", text)

    def test_desktop_window_passes_packaged_icon(self):
        text = (ROOT / "bridge" / "desktop.py").read_text(encoding="utf-8")
        self.assertIn('title: str = "聚合网关"', text)
        self.assertIn("webview.start(**options)", text)
        self.assertIn('options["icon"] = icon', text)

    def test_smoke_checks_chinese_binary_and_window_title(self):
        text = SMOKE.read_text(encoding="utf-8")
        self.assertIn("outputs/聚合网关.exe", text)
        self.assertIn("title.value == '聚合网关'", text)
        self.assertIn("ProductName", text)


if __name__ == "__main__":
    unittest.main()
