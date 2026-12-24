"""手动路径选择：验证 Win32 原生对话框封装，不依赖 Tcl/Tk。"""
import unittest
from unittest import mock

from bridge.store import StateStore


class PickFileTest(unittest.TestCase):
    def test_selected_path_is_returned(self):
        expected = "D:\\APP\\WorkBuddy\\WorkBuddy.exe"

        def fake_dialog(ofn, path_buffer):
            path_buffer.value = expected
            return True

        with mock.patch.object(StateStore, "_win32_open_file_dialog", side_effect=fake_dialog):
            self.assertEqual(StateStore.pick_file("选择应用程序"), expected)

    def test_cancel_returns_empty_string(self):
        with mock.patch.object(StateStore, "_win32_open_file_dialog", return_value=False):
            self.assertEqual(StateStore.pick_file(), "")


if __name__ == "__main__":
    unittest.main()
