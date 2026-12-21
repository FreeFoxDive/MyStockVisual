"""静态资源: 第三方库自托管 + 缓存分流 + CSP 第三方源清零。

不触网、不碰数据源, 只 GET 静态路径 / 读磁盘文件。
"""
from __future__ import annotations

import hashlib
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_VISUAL = Path(__file__).resolve().parents[1]
if str(_VISUAL) not in sys.path:
    sys.path.insert(0, str(_VISUAL))

STATIC_DIR = _VISUAL / "static"
VENDOR_DIR = STATIC_DIR / "vendor"
ECHARTS_NAME = "echarts-5.5.0.min.js"
VENDOR_URL = f"/vendor/{ECHARTS_NAME}"


class StaticAssetsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        import trades
        cls._orig_db = trades._db_path
        trades.init_db(Path(cls._tmpdir.name) / "static_assets.db")

        from app import create_app
        cls.client = create_app().test_client()

    @classmethod
    def tearDownClass(cls):
        import trades
        trades._db_path = cls._orig_db
        cls._tmpdir.cleanup()

    def _get(self, path):
        # 静态响应是文件包装: 不显式 close 会留下 ResourceWarning
        r = self.client.get(path)
        self.addCleanup(r.close)
        return r

    def test_vendored_echarts_immutable_and_matches_readme(self):
        r = self._get(VENDOR_URL)
        self.assertEqual(r.status_code, 200)
        self.assertIn("javascript", r.headers["Content-Type"])
        self.assertEqual(
            r.headers["Cache-Control"], "public, max-age=31536000, immutable"
        )

        # vendor/README.md 是来源台账: 字节数与 sha256 必须与磁盘文件一致
        ledger = (VENDOR_DIR / "README.md").read_text(encoding="utf-8")
        want_sha = re.search(r"\b([0-9a-f]{64})\b", ledger).group(1)
        want_size = int(
            re.search(r"\|\s*字节数\s*\|\s*([\d,]+)", ledger).group(1).replace(",", "")
        )
        body = r.get_data()
        self.assertEqual(len(body), want_size)
        self.assertEqual(hashlib.sha256(body).hexdigest(), want_sha)
        self.assertIn(b'version="5.5.0"', body)

    def test_vendored_reactive_runtime_is_local_and_immutable(self):
        for name in (
            "vue-3.5.13.global.prod.js",
            "vue-demi-0.14.10.iife.js",
            "pinia-2.2.6.iife.prod.js",
        ):
            r = self._get(f"/vendor/{name}")
            self.assertEqual(r.status_code, 200, name)
            self.assertEqual(r.headers["Cache-Control"], "public, max-age=31536000, immutable")
            self.assertIn(name, (VENDOR_DIR / "README.md").read_text(encoding="utf-8"))

    def test_app_js_still_no_store(self):
        r = self._get("/js/api.js")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["Cache-Control"], "no-store")

    def test_favicon_is_empty_without_session_lookup(self):
        from security import SESSION_COOKIE

        client = self.client.application.test_client()
        client.set_cookie(SESSION_COOKIE, "unused-session")
        with mock.patch("trades.get_session", side_effect=AssertionError("session lookup")) as lookup:
            for method in ("GET", "HEAD"):
                with self.subTest(method=method), client.open("/favicon.ico", method=method) as response:
                    self.assertEqual(response.status_code, 204)
                    self.assertEqual(response.data, b"")
                    self.assertEqual(response.headers["Cache-Control"], "public, max-age=86400")
            lookup.assert_not_called()

    def test_immutable_rule_only_matches_versioned_names(self):
        from app import _IMMUTABLE_VENDOR

        self.assertIsNotNone(_IMMUTABLE_VENDOR.match(f"vendor/{ECHARTS_NAME}"))
        for rel in (
            "vendor/echarts.min.js",
            "vendor/echarts-5.5.0.min.js.map",
            "js/api.js",
            "index.html",
            "vendor/README.md",
        ):
            self.assertIsNone(_IMMUTABLE_VENDOR.match(rel), rel)

    def test_no_external_script_or_resource_origin(self):
        for page in sorted(STATIC_DIR.glob("*.html")):
            text = page.read_text(encoding="utf-8")
            self.assertNotRegex(text, r'<script[^>]+src="https?://', page.name)
            self.assertNotIn('src="http', text, page.name)

    def test_chart_pages_use_vendored_echarts(self):
        for page in ("index.html", "trades.html", "weekly.html"):
            text = (STATIC_DIR / page).read_text(encoding="utf-8")
            self.assertIn(f'src="{VENDOR_URL}"', text, page)
            self.assertNotIn("cdn.jsdelivr.net", text, page)

    def test_shared_indicators_load_before_watch_and_replay(self):
        for page, consumer in (("index.html", "function rebuildHistoryIndicators("),
                               ("review.html", 'src="/js/review-replay.js"')):
            html = (STATIC_DIR / page).read_text(encoding="utf-8")
            self.assertLess(html.index('<script src="/js/chart-indicators.js">'), html.index(consumer), page)

    def test_index_paints_theme_before_blocking_vendors(self):
        """首页白屏回归: theme.css 与 body 必须先于同步 vendor, 否则首帧被 ECharts/Vue 堵住。"""
        text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        theme = text.index('href="/css/theme.css"')
        body = text.index("<body>")
        vendor = text.index("/vendor/")
        self.assertLess(theme, vendor)
        self.assertLess(body, vendor)

        vue = text.index("/vendor/vue-3.5.13.global.prod.js")
        demi = text.index("/vendor/vue-demi-0.14.10.iife.js")
        pinia = text.index("/vendor/pinia-2.2.6.iife.prod.js")
        store = text.index("/js/market-store.js")
        boot = text.index("<script>", store)
        self.assertLess(vue, demi)
        self.assertLess(demi, pinia)
        self.assertLess(pinia, store)
        self.assertLess(store, boot)

    def test_csp_has_no_third_party_origin(self):
        r = self._get("/login.html")
        csp = r.headers["Content-Security-Policy"]
        self.assertNotIn("http", csp)
        self.assertIn("script-src 'self' 'unsafe-inline'", csp)


if __name__ == "__main__":
    unittest.main()
