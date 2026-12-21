"""分钟预判和订阅生命周期，Node 时钟和 HTTP 请求全部由用例提供。"""
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "node not installed")
class ChanLiveTest(unittest.TestCase):
    def test_minute_preview_and_lifecycle(self):
        subprocess.run(["node", str(Path(__file__).with_name("chan_live_cases.js"))], check=True, timeout=20)
