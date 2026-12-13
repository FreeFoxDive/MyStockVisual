"""Flask auth / routing smoke tests (no live market data)."""
from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_VISUAL = Path(__file__).resolve().parents[1]
if str(_VISUAL) not in sys.path:
    sys.path.insert(0, str(_VISUAL))


class AuthRouteSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import security
        cls.enterClassContext(mock.patch.multiple(security, _rate_limit_tokens=float(security.RATE_LIMIT_PER_MIN),
                                                  _rate_limit_last_refill=time.time()))
        cls._tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db = Path(cls._tmpdir.name) / "test_trades.db"
        import trades
        cls._orig_db = trades._db_path
        trades.init_db(cls._db)
        if not any(u["username"] == "smoke_admin" for u in trades.list_users()):
            trades.create_user("smoke_admin", "password123", is_admin=True)

        from app import create_app
        cls.app = create_app()
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        import trades
        trades._db_path = cls._orig_db
        cls._tmpdir.cleanup()

    def _ensure_csrf(self, client=None):
        client = client or self.client
        client.get("/login.html")
        csrf = None
        try:
            c = client.get_cookie("csrf_token")
            if c is not None:
                csrf = c.value if hasattr(c, "value") else str(c)
        except Exception:
            pass
        headers = {}
        if csrf:
            headers["X-CSRF-Token"] = csrf
        return headers

    def test_ping_public(self):
        r = self.client.get("/api/ping")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json().get("ok"))

    def test_me_unauthorized(self):
        c = self.app.test_client()
        r = c.get("/api/auth/me")
        self.assertEqual(r.status_code, 401)

    def test_login_and_me(self):
        headers = self._ensure_csrf()
        r = self.client.post(
            "/api/auth/login",
            data=json.dumps({"username": "smoke_admin", "password": "password123"}),
            content_type="application/json",
            headers=headers,
        )
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(r.get_json().get("ok"))
        # Flask set_cookie 写入 session
        sess = self.client.get_cookie("session")
        self.assertIsNotNone(sess)
        self.assertTrue(getattr(sess, "value", None) or str(sess))
        r2 = self.client.get("/api/auth/me")
        self.assertEqual(r2.status_code, 200)
        body = r2.get_json()
        self.assertEqual(body.get("username"), "smoke_admin")
        self.assertTrue(body.get("is_admin"))

    def test_login_sets_csrf_via_set_cookie(self):
        headers = self._ensure_csrf()
        before = self.client.get_cookie("csrf_token")
        r = self.client.post(
            "/api/auth/login",
            data=json.dumps({"username": "smoke_admin", "password": "password123"}),
            content_type="application/json",
            headers=headers,
        )
        self.assertEqual(r.status_code, 200)
        after = self.client.get_cookie("csrf_token")
        self.assertIsNotNone(after)
        # 登录会刷新 csrf
        self.assertTrue(after.value)
        self.assertNotEqual(before.value, after.value)
        self.assertTrue(any(h.startswith("csrf_token=" + after.value + ";") for h in r.headers.getlist("Set-Cookie")))

    def test_protected_html_redirects(self):
        c = self.app.test_client()
        for page in ("/trades.html", "/screener.html", "/weekly.html"):
            with self.subTest(page=page):
                r = c.get(page, follow_redirects=False)
                self.assertEqual(r.status_code, 302)
                self.assertEqual(r.location, f"/login.html?next={page}")

    def test_waitress_proxy_and_cookie_policy(self):
        import security
        from waitress.server import create_server

        for peer, force, expected_secure, expected_ip in [
            ("", "0", False, "127.0.0.1"),
            ("127.0.0.1", "0", True, "192.0.2.20"),
            ("", "1", True, "127.0.0.1"),
        ]:
            with self.subTest(peer=peer, force=force), mock.patch.dict(os.environ, {
                "VISUAL_TRUSTED_PROXY": peer, "VISUAL_SECURE_COOKIES": force,
            }), mock.patch("api.auth.check_login_ip", return_value=True) as observed:
                server = create_server(self.app, host="127.0.0.1", port=0, map={}, threads=1,
                                       asyncore_loop_timeout=0.05, **security.proxy_options())
                thread = threading.Thread(target=server.run, daemon=True)
                thread.start()
                conn = http.client.HTTPConnection("127.0.0.1", server.effective_port, timeout=5)
                try:
                    conn.request("POST", "/api/auth/login", json.dumps({
                        "username": "smoke_admin", "password": "password123",
                    }), {"Content-Type": "application/json", "Connection": "close",
                         "X-Forwarded-For": "192.0.2.20", "X-Forwarded-Proto": "https"})
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200, resp.read())
                    cookies = resp.headers.get_all("Set-Cookie")
                    self.assertEqual(len(cookies), 2)
                    self.assertTrue(all(("; Secure" in cookie) == expected_secure for cookie in cookies))
                    observed.assert_called_once_with(expected_ip)
                finally:
                    conn.close()
                    server.task_dispatcher.shutdown()
                    # 在 select 所在的事件线程关闭套接字，避免 Windows 上的句柄竞争。
                    server.trigger.pull_trigger(server.close)
                    thread.join(2)
                    self.assertFalse(thread.is_alive())

    def test_css_public(self):
        r = self.client.get("/css/theme.css")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"--bg:", r.data)

    def test_mutating_without_csrf_forbidden(self):
        headers = self._ensure_csrf()
        self.client.post(
            "/api/auth/login",
            data=json.dumps({"username": "smoke_admin", "password": "password123"}),
            content_type="application/json",
            headers=headers,
        )
        r = self.client.post(
            "/api/models",
            data=json.dumps({"name": "x", "description": ""}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 403)

    def test_repo_maturity_endpoint(self):
        # 未登录 401
        c = self.app.test_client()
        self.assertEqual(c.get("/api/repo-maturity?entry_date=2026-08-28&tenor=1").status_code, 401)
        # 登录后: 与 trades._repo_maturity 同口径 (周末顺延)
        headers = self._ensure_csrf()
        self.client.post(
            "/api/auth/login",
            data=json.dumps({"username": "smoke_admin", "password": "password123"}),
            content_type="application/json",
            headers=headers,
        )
        r = self.client.get("/api/repo-maturity?entry_date=2026-08-28&tenor=1")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["maturity"], "2026-08-31")
        # tenor 非法 → 400
        r2 = self.client.get("/api/repo-maturity?entry_date=2026-08-28&tenor=abc")
        self.assertEqual(r2.status_code, 400)


if __name__ == "__main__":
    unittest.main()
