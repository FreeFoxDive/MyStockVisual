# -*- coding: utf-8 -*-
"""筹码分布 的周期闸门测试。

需求: 筹码分布在 日/周/月K 可用 (分时与 1/5/15/30/60 分不适用)。
周/月K 不是换算法, 而是把日线回看窗口加长 (见 chips.WINDOW_BY_PERIOD);
前端必须把 period 带进 /api/chips 请求, 且本地缓存按 (symbol, period) 隔离。

从 index.html 抽取 isChipPeriod **真实源码**执行 (抽不到即失败),
并静态防止闸门被改回写死日K、防止 fetchChips 丢失 period。

运行:
    venv/Scripts/python.exe -u visual/test/test_chip_period_js.py
"""

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

_VISUAL_DIR = Path(__file__).resolve().parents[1]
INDEX_HTML = _VISUAL_DIR / "static" / "index.html"


def _extract_fn(src: str, name: str) -> str:
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", src)
    if not m:
        raise AssertionError(f"index.html 中找不到 function {name}")
    start = src.index("{", m.end() - 1)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():i + 1]
    raise AssertionError(f"function {name} 大括号不配对")


class ChipPeriodTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_HTML.read_text(encoding="utf-8")
        cls.script = (_extract_fn(cls.src, "isChipPeriod") + "\n"
                      + "const ps = JSON.parse(process.argv[1]);"
                      + "process.stdout.write(JSON.stringify(ps.map(p => isChipPeriod(p))));")

    @unittest.skipUnless(shutil.which("node"), "需要 node 才能跑前端镜像测试")
    def test_applies_to_daily_weekly_monthly_only(self):
        periods = ["1d", "1w", "1M", "1m", "5m", "15m", "30m", "60m", "intraday", ""]
        proc = subprocess.run(["node", "-e", self.script, json.dumps(periods)],
                              capture_output=True, check=True)
        out = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(out, [True, True, True] + [False] * 7)

    def test_gate_not_hardcoded_to_daily(self):
        """isChipPeriod 必须含周/月, 不得退回只认 '1d'。"""
        fn = _extract_fn(self.src, "isChipPeriod")
        for p in ("'1w'", "'1M'"):
            self.assertIn(p, fn, f"isChipPeriod 缺少 {p}")

    def test_fetch_chips_carries_period(self):
        """请求与本地缓存都必须按周期区分, 否则周/月K 会串日K 的筹码。"""
        fn = _extract_fn(self.src, "fetchChips")
        self.assertIn("const period = STATE.period", fn)
        self.assertIn("&period=${period}", fn)
        self.assertIn("`vc_${symbol}_${period}`", fn)
        # 竞态守卫: 切周期后旧响应必须丢弃
        self.assertIn("STATE.period !== period", fn)

    @unittest.skipUnless(shutil.which("node"), "需要 node")
    def test_refresh_preserves_chips_until_the_current_views_data_changes(self):
        script = "\n".join(_extract_fn(self.src, fn) for fn in (
            "fetchData", "fetchChips", "isChipPeriod", "cancelHistoryLoading")) + r"""
const assert = require('node:assert/strict');
const STATE = {symbol: '000001.SZ', period: '1d', _requestSeq: 0};
const marketClock = {state: {phase: 'trading', today: '2026-09-18'}};
const DAILY_COUNT = 300, MINUTE_COUNTS = {}, MINUTE_PERIODS = [];
const cancelPremium = () => {}, gapsEnabledForPeriod = () => false, _cleanLocalStorage = () => {};
const document = {getElementById: id => id === 'chk-chip' ? {checked: true} : null};
const storage = new Map();
const localStorage = {getItem: key => storage.get(key) || null, setItem: (key, v) => storage.set(key, v)};
// 只考察前台 K 线请求刚开始时面板是否跳动，让行情请求独立于筹码请求结束。
const fetchKlineWithRetry = async () => { throw new DOMException('cancelled', 'AbortError'); };
const redraws = [], updateChart = () => redraws.push(STATE.chips);
const result = chips => ({ok: true, json: async () => ({chips})});
let fetch = async () => result({avgCost: 10});
(async () => {
  await fetchData();
  await fetchChips();
  await fetchData();                    // 手动刷新当前视窗
  assert.deepEqual(STATE.chips, {avgCost: 10});
  await fetchChips();                   // 命中本地缓存
  storage.clear();
  await fetchChips();                   // 网络回相同数据
  assert.equal(redraws.length, 1);

  storage.clear();
  let releaseOld;
  fetch = () => new Promise(resolve => { releaseOld = resolve; });
  const old = fetchChips();
  STATE.period = '1w';
  await fetchData();
  assert.equal(STATE.chips, null);
  STATE.period = '1d';
  await fetchData();
  fetch = async () => result({avgCost: 12});
  await fetchChips();
  releaseOld(result({avgCost: 9}));     // 切走再切回后的迟到响应
  await old;
  assert.deepEqual(redraws, [{avgCost: 10}, {avgCost: 12}]);

  storage.clear();
  fetch = async () => { throw new Error('offline'); };
  await fetchChips();
  assert.deepEqual(STATE.chips, {avgCost: 12});
  fetch = async () => result(null);     // 明确无筹码才撤掉面板
  await fetchChips();
  assert.deepEqual(redraws, [{avgCost: 10}, {avgCost: 12}, null]);
})().catch(error => { console.error(error); process.exit(1); });
"""
        proc = subprocess.run(["node", "-e", script], capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
