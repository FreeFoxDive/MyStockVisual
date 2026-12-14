# -*- coding: utf-8 -*-
"""notify 队列: 保序 / 零阻塞 / 进度去重 / 过期丢弃 / 失败降级。

用例用「挡板」让 worker 卡在发送中, 之后的 notify() 确定性地停留在队列里,
从而可以断言入队侧行为; 断言投递侧时再放行 + flush。

运行:
    venv/Scripts/python.exe -u visual/test/test_notify.py
"""
from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_VISUAL_DIR = Path(__file__).resolve().parents[1]
if str(_VISUAL_DIR) not in sys.path:
    sys.path.insert(0, str(_VISUAL_DIR))

import dingtalk  # noqa: E402
import notify  # noqa: E402


_CREDENTIALS = {"DINGDING_WEB_HOOK_TOKEN": "test-token", "DINGDING_BOT_SIGN": "test-secret"}


class DingTalkTest(unittest.TestCase):
    def test_action_card_payload_has_title_and_text_only(self):
        with mock.patch.dict("os.environ", _CREDENTIALS), \
             mock.patch("myappnotify.dingtalk.urllib.request.urlopen") as send:
            send.return_value.__enter__.return_value.read.return_value = b'{"errcode":0}'
            self.assertTrue(dingtalk.send_action_card("监控", "## 持仓"))
        send.assert_called_once()
        self.assertEqual(json.loads(send.call_args.args[0].data), {
            "msgtype": "actionCard", "actionCard": {"title": "监控", "text": "## 持仓"},
        })

    def test_missing_configuration_skips_sdk(self):
        with mock.patch.dict("os.environ", {"DINGDING_BOT_SIGN": "  "}), \
             mock.patch.object(dingtalk, "_load_env"), \
             mock.patch("myappnotify.send_dingtalk_action_card") as card, \
             mock.patch("myappnotify.send_dingtalk") as markdown:
            self.assertFalse(dingtalk.send_markdown("t", "body"))
            self.assertFalse(dingtalk.send_action_card("t", "body"))
        card.assert_not_called()
        markdown.assert_not_called()

    def test_unexpected_sdk_exception_is_not_logged_verbatim(self):
        with mock.patch.dict("os.environ", _CREDENTIALS), \
             mock.patch("myappnotify.send_dingtalk_action_card", side_effect=RuntimeError("secret-url")), \
             self.assertLogs("dingtalk", "WARNING") as logs:
            self.assertFalse(dingtalk.send_action_card("t", "body"))
        self.assertNotIn("secret-url", str(logs.output))


class _Recorder:
    """记录钉钉收到的 (格式, 标题, 正文)。"""

    BLOCK_TITLE = "__block__"

    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()

    def markdown(self, title, text):
        with self.lock:
            self.calls.append(("markdown", title, text))
        return True

    def action_card(self, title, text):
        with self.lock:
            self.calls.append(("action_card", title, text))
        return True

    def titles(self):
        return [c[1] for c in self.calls]


class NotifyQueueTest(unittest.TestCase):
    def setUp(self):
        self.rec = _Recorder()
        self._release = None
        self._gate_patch = None
        for p in (
            mock.patch.dict("os.environ", {**_CREDENTIALS, "NOTIFY_DISABLED": ""}),
            mock.patch("dingtalk.send_markdown", self.rec.markdown),
            mock.patch("dingtalk.send_action_card", self.rec.action_card),
            mock.patch.object(notify, "RETRY_BACKOFF_SEC", .01),
            mock.patch.object(notify, "_sent", 0),
            mock.patch.object(notify, "_failed", 0),
            mock.patch.object(notify, "_skipped", 0),
            mock.patch.object(notify, "_dropped", 0),
            mock.patch.object(notify, "_expired", 0),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._unblock)
        notify.flush(5.0)  # 清掉上一用例可能残留的消息

    # ── 工具 ──
    def _block(self):
        """让 worker 卡在发送「占位」消息上; 返回放行用 Event。"""
        started, release = threading.Event(), threading.Event()
        real = notify._send

        def gated(item):
            if item["title"] == _Recorder.BLOCK_TITLE:
                started.set()
                release.wait(5.0)
                return True
            return real(item)

        self._gate_patch = mock.patch.object(notify, "_send", gated)
        self._gate_patch.start()
        self._release = release
        self.assertTrue(notify.notify(_Recorder.BLOCK_TITLE, "占位"))
        self.assertTrue(started.wait(5.0), "worker 未开始发送")
        return release

    def _unblock(self):
        if self._release is not None:
            self._release.set()
        if self._gate_patch is not None:
            notify.flush(5.0)
            self._gate_patch.stop()
            self._gate_patch = None
        notify.flush(5.0)

    # ── 用例 ──
    def test_sequence_preserved(self):
        for i in range(5):
            self.assertTrue(notify.notify(f"消息{i}", f"正文{i}"))
        self.assertEqual(notify.flush(5.0), 0)
        self.assertEqual(self.rec.titles(), [f"消息{i}" for i in range(5)])
        self.assertEqual([c[0] for c in self.rec.calls], ["markdown"] * 5)

    def test_mixed_formats_share_one_fifo(self):
        with mock.patch("myappnotify.send_ntfy") as legacy:
            notify.notify("选股", "开始")
            notify.notify("监控", "预警", format="action_card")
            notify.notify("因子", "完成", format="markdown")
            self.assertEqual(notify.flush(5), 0)
        self.assertEqual(self.rec.calls, [
            ("markdown", "选股", "开始"), ("action_card", "监控", "预警"), ("markdown", "因子", "完成")])
        legacy.assert_not_called()

    def test_invalid_format_is_not_sent_as_markdown(self):
        self.assertFalse(notify.notify("监控", "预警", format="invalid"))
        self.assertEqual(notify.flush(5), 0)
        self.assertEqual(self.rec.calls, [])

    def test_producer_returns_fast_while_worker_sends(self):
        self._block()
        t0 = time.perf_counter()
        for i in range(20):
            notify.notify(f"排队{i}", "x")
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.5, "生产者不得等发送")
        with notify._cv:
            self.assertGreaterEqual(len(notify._q), 20)

    def test_progress_same_key_keeps_latest(self):
        self._block()
        notify.notify("选股 25%", "k=1", key="screener:1", kind="progress")
        notify.notify("选股 75%", "k=1", key="screener:1", kind="progress")
        notify.notify("另一个任务", "k=2", key="screener:2", kind="progress")
        self._release.set()
        self.assertEqual(notify.flush(5.0), 0)
        titles = self.rec.titles()
        self.assertNotIn("选股 25%", titles, "同 key 旧进度应被替换")
        self.assertIn("选股 75%", titles)
        self.assertIn("另一个任务", titles)

    def test_stale_progress_dropped_on_pop(self):
        self._block()
        notify.notify("过期进度", "x", key="screener:9", kind="progress",
                      ts=time.time() - notify.PROGRESS_TTL_SEC - 60)
        self._release.set()
        self.assertEqual(notify.flush(5.0), 0)
        self.assertNotIn("过期进度", self.rec.titles())
        self.assertEqual(notify._expired, 1)

    def test_event_message_delivered_even_if_old(self):
        self._block()
        notify.notify("迟到的完成", "x", ts=time.time() - notify.PROGRESS_TTL_SEC - 60)
        self._release.set()
        self.assertEqual(notify.flush(5.0), 0)
        self.assertIn("迟到的完成", self.rec.titles())

    def test_queue_full_drops_oldest_progress(self):
        with mock.patch.object(notify, "QUEUE_MAX", 3):
            self._block()
            notify.notify("事件A", "x")                                  # 队首事件
            notify.notify("进度1", "x", key="p1", kind="progress")
            notify.notify("进度2", "x", key="p2", kind="progress")
            notify.notify("进度3", "x", key="p3", kind="progress")       # 触发丢弃
        self._release.set()
        self.assertEqual(notify.flush(5.0), 0)
        self.assertEqual(notify._dropped, 1)
        titles = self.rec.titles()
        self.assertIn("事件A", titles, "事件消息不应被丢")
        self.assertNotIn("进度1", titles, "应丢最旧的进度消息")

    def test_action_card_exception_retries_same_format_before_next_message(self):
        with mock.patch("dingtalk.send_action_card", side_effect=[RuntimeError("secret-url"), True]) as card, \
             self.assertLogs("notify", "WARNING") as logs:
            self.assertTrue(notify.notify("监控", "正文", format="action_card"))
            self.assertTrue(notify.notify("后续任务", "x"))
            self.assertEqual(notify.flush(5.0), 0)
        self.assertNotIn("secret-url", str(logs.output))
        self.assertEqual(card.call_args_list, [mock.call("监控", "正文")] * 2)
        self.assertEqual(self.rec.calls, [("markdown", "后续任务", "x")])
        self.assertEqual(notify._sent, 2)
        self.assertEqual(notify._failed, 0)

    def test_failed_send_counted_and_not_retried_forever(self):
        with mock.patch("dingtalk.send_markdown", return_value=False) as send, \
             mock.patch.object(notify, "_report_failure") as rep:
            notify.notify("发不出去", "x")
            self.assertEqual(notify.flush(5.0), 0)
        self.assertEqual(notify._failed, 1)
        self.assertEqual(notify._sent, 0)
        self.assertEqual(send.call_args_list, [mock.call("发不出去", "x")] * 2)
        rep.assert_called_once()

    def test_only_legacy_credentials_skip_without_retry_or_report(self):
        old_env = {"DINGDING_WEB_HOOK_TOKEN": "", "DINGDING_BOT_SIGN": "",
                   "NTFY_URL": "https://example.invalid/test", "NTFY_USER": "a", "NTFY_PASSWORD": "b"}
        with mock.patch.dict("os.environ", old_env), mock.patch.object(dingtalk, "_load_env"), \
             mock.patch.object(notify, "_send") as send, mock.patch("myappnotify.send_ntfy") as legacy, \
             mock.patch.object(notify, "_report_failure") as rep:
            notify.notify("静默通道", "x")
            notify.notify("监控", "y", format="action_card")
            self.assertEqual(notify.flush(5.0), 0)
        send.assert_not_called()
        legacy.assert_not_called()
        self.assertEqual(notify._failed, 0)
        self.assertEqual(notify._skipped, 2)
        rep.assert_not_called()
        self.assertEqual(notify.stats()["skipped"], 2)

    def test_disabled_silences_everything(self):
        with mock.patch.dict("os.environ", {"NOTIFY_DISABLED": "1"}):
            self.assertFalse(notify.notify("静默", "x"))
        self.assertEqual(notify.flush(1.0), 0)
        self.assertEqual(self.rec.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
