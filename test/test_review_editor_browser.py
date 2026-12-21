"""Offline Chromium exercise of the professional toolbox and the save contract."""
import html
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from test_chart_browser import chrome_binary


ROOT = Path(__file__).resolve().parents[1]


class ReviewEditorBrowserTest(unittest.TestCase):
    def test_toolbox(self):
        import review_store

        chrome = chrome_binary()
        if not chrome:
            if os.getenv("VISUAL_REQUIRE_CHROME") == "1":
                self.fail("需要 Chrome 或 Chromium")
            self.skipTest("未安装 Chrome/Chromium")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp)
            page = folder / 'toolbox.html'
            static = ROOT / 'static'
            resources = ['vendor/echarts-5.5.0.min.js', 'js/draw-input.js',
                         'js/drawings.js', 'js/chart-indicators.js', 'js/review-replay.js',
                         'js/drawing-store.js', 'js/macd-ellipses.js',
                         'js/macd-ellipse-ui.js', 'js/bar-readouts.js', 'js/review-chart.js', 'js/review-editor.js',
                         'js/review-pack.js']
            page.write_text(
                '<!doctype html><meta charset="utf-8">'
                f'<link rel="stylesheet" href="{(static / "css/review.css").as_uri()}">'
                f'<link rel="stylesheet" href="{(static / "css/review-editor.css").as_uri()}">'
                f'<link rel="stylesheet" href="{(static / "css/macd-ellipse.css").as_uri()}">'
                '<div id="stage" style="width:600px;height:400px">'
                '<div id="chart"></div><canvas id="ink"></canvas></div>'
                '<div id="toolbar"></div><div id="properties"></div><div id="layers"></div>'
                '<div id="quote"></div><pre id="result">missing</pre>'
                + ''.join(f'<script src="{(static / x).as_uri()}"></script>' for x in resources)
                + '<script>' + Path(__file__).with_name('review_editor_browser.js').read_text('utf-8') + '</script>',
                encoding="utf-8")
            flags = ["--headless=new", "--disable-background-networking", "--disable-extensions",
                     "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--window-size=1200,900",
                     f"--user-data-dir={folder / 'profile'}", "--dump-dom", page.as_uri()]
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                flags.insert(1, "--no-sandbox")
            result = subprocess.run([chrome, *flags], capture_output=True, timeout=35,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.assertEqual(result.returncode, 0, result.stderr[-500:])
            match = re.search(r'<pre id="result">(.+?)</pre>', result.stdout.decode('utf-8', 'replace'), re.S)
            self.assertIsNotNone(match)
            raw = html.unescape(match.group(1))
            self.assertTrue(raw.startswith('['), raw[:400])
            objects = json.loads(raw)
            self.assertEqual({o["type"] for o in objects}, review_store.TOOLS)
            review_store.check_document(
                dict(schema=1, type="interval", title="Test", symbol="000001.SH",
                     period="1m", warm=0, tail=0, length=60, objects=objects),
                dict(kind="interval", bar_count=60))


if __name__ == '__main__':
    unittest.main()
