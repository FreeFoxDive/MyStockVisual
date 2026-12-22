"""复盘笔级 MACD 轻点、取消与回退。"""
from pathlib import Path
import unittest

from js_test_util import run_node


class ChanEvidenceTapsTest(unittest.TestCase):
    def test_tap_selection_drag_and_rewind(self):
        module = Path(__file__).with_name("chan_evidence_taps.js")
        run_node("require(process.argv[1])", str(module.resolve()))
