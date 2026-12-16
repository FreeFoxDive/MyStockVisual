"""盘中监控二级回退的取数范围与旧接口兼容性。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import feed
import market


class FeedFallbackScopeTest(unittest.TestCase):
    def test_fallback_excludes_web_subscriptions(self):
        backend = feed.RestFeed(lambda: None, fallback_quotes=market.fetch_quotes)
        with (patch.dict(market._quote_interests, {object(): {"600519.SH"}}, clear=True),
              patch.object(market, "_fetch_quotes_locked", return_value={}) as fetch):
            backend._fallback(["000001.SH"])
        fetch.assert_called_once_with(["000001.SH"], fresh=True)

    def test_legacy_callbacks(self):
        calls = []

        def old(symbols, fresh=False):
            calls.append((symbols, fresh))
            return {}

        for callback in (old, lambda symbols: old(symbols)):
            feed.RestFeed(lambda: None, callback)._fallback(["000001.SH"])
        self.assertEqual(calls, [(["000001.SH"], True), (["000001.SH"], False)])

    def test_internal_type_error_does_not_retry_unscoped(self):
        callback = Mock(side_effect=TypeError("invalid quote"))
        with self.assertLogs("feed", level="WARNING"):
            self.assertEqual(feed.RestFeed(lambda: None, callback)._fallback(["000001.SH"]), {})
        callback.assert_called_once_with(["000001.SH"], fresh=True, only_requested=True)
