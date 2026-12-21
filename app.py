"""Flask application factory for Visual K-line web app."""
from __future__ import annotations

import gzip
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

try:
    from compression.zstd import compress as _compress_zstd
except ImportError:
    try:
        from zstandard import compress as _compress_zstd
    except ImportError:
        _compress_zstd = None

# ── 路径 + .env (须在 import market / routes 之前) ──
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def _load_dotenv():
    for env_dir in (SCRIPT_DIR, PROJECT_DIR):
        env_file = env_dir / ".env"
        if not env_file.exists():
            continue
        with open(env_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip()
                    if k not in os.environ:
                        os.environ[k] = v


_load_dotenv()

# The web service has a 400 MiB budget. Allocate one BLAS scratch pool before
# loading numpy/pandas. Keep explicitly configured deployments unchanged.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from flask import Flask, Response, g, redirect, request, send_from_directory  # noqa: E402
from werkzeug.exceptions import HTTPException  # noqa: E402

from security import (  # noqa: E402
    CSP_HEADER,
    CSRF_COOKIE,
    PUBLIC_API_GET,
    PUBLIC_API_POST,
    RATE_LIMIT_EXEMPT,
    apply_csrf_cookie,
    check_rate_limit,
    current_user_from_request,
    new_csrf_token,
    secure_cookies,
    validate_csrf,
)

log = logging.getLogger("app")
STATIC_DIR = SCRIPT_DIR / "static"

# 版本化第三方库 (文件名带版本号 → URL 变则内容变): 可长缓存; 其余静态一律 no-store
# (HTML / 无版本 JS 改了必须立刻生效, 否则用户拿到旧 JS 与后端口径不一致)
_IMMUTABLE_VENDOR = re.compile(r"^vendor/[\w.-]+-\d[\w.]*\.(?:js|css)$")
_VENDOR_CACHE = "public, max-age=31536000, immutable"
_COMPRESSIBLE_JSON_ROUTES = frozenset({
    "/api/kline", "/api/kline/tail", "/api/kline/deferred", "/api/intraday",
    "/api/chan-lines", "/api/chan-preview",
    "/api/chips", "/api/quote", "/api/quotes", "/api/depth", "/api/stock-info",
    "/api/screener/status",
})


def _compress_api_json(response):
    size = response.content_length
    if (request.path not in _COMPRESSIBLE_JSON_ROUTES
            or request.method != "GET"
            or response.status_code != 200 or response.mimetype != "application/json"
            or response.is_streamed or response.direct_passthrough
            or response.headers.get("Content-Encoding") or response.cache_control.no_transform
            or size is None or size < 1024):
        return
    response.vary.add("Accept-Encoding")
    accepted = request.accept_encodings
    # Older clients may send a wildcard without advertising zstd support.
    offers = ("zstd", "gzip") if _compress_zstd and any(name.lower() == "zstd" for name, _ in accepted) else ("gzip",)
    encoding = accepted.best_match(offers)
    if encoding is None or accepted[encoding] < accepted["identity"]:
        return
    body = response.get_data()
    if encoding == "zstd":
        compressed = _compress_zstd(body, level=1)
    else:
        compressed = gzip.compress(body, compresslevel=3, mtime=0)
    if len(compressed) < size:
        response.set_data(compressed)
        response.headers["Content-Encoding"] = encoding


def _api_json_error(msg, code):
    import json
    resp = Response(json.dumps({"error": msg}, ensure_ascii=False), status=code,
                    mimetype="application/json")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


def create_app():
    from logger import configure as _log_configure
    _log_configure()

    # 未预期异常交回 Flask 原生处理(HTML 500 + 自动 traceback 日志);
    # 由日志观察者异步取告警, 不注册 errorhandler(Exception) 以免禁用框架自动日志。
    from error_notify import install_log_handler
    install_log_handler()

    app = Flask(
        __name__,
        static_folder=None,  # 自管静态路径 (URL 无 /static 前缀)
    )
    app.config["MAX_CONTENT_LENGTH"] = 1_000_000
    # 与自定义 session cookie 对齐的 Flask 配置 (文档/一致性; 鉴权仍走 SQLite token)
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_PATH"] = "/"
    app_compress_json = os.getenv("VISUAL_HTTP_COMPRESSION", "app").strip().lower() != "proxy"

    from api import api_bp, auth_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(api_bp)

    @app.errorhandler(HTTPException)
    def _http_error(e):
        """/api/ 下把 HTTP 错误序列化为统一 JSON; 其他路径保持原生行为。

        用 e.get_response() 只替换 body, 保留 Allow / WWW-Authenticate /
        Retry-After 等框架生成的响应头。
        5xx 直接放行: 未预期异常经 InternalServerError 进入此处, 保持 Flask
        原生 HTML 500(日志仍由框架自动记录), 只由日志观察者取告警。
        """
        if not request.path.startswith("/api/"):
            return e
        if e.code is not None and e.code >= 500:
            return e
        import json
        resp = e.get_response()
        resp.data = json.dumps({"error": e.name}, ensure_ascii=False)
        resp.content_type = "application/json"
        resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.before_request
    def _before():
        if request.path.startswith("/api/"):
            g.api_start = time.perf_counter()
        if request.endpoint == "favicon":
            return None  # 空图标响应与会话无关。
        g.user = current_user_from_request()
        g.https = secure_cookies(request)

        if not request.path.startswith("/api/"):
            return None

        if request.path not in RATE_LIMIT_EXEMPT and not check_rate_limit():
            return _api_json_error("请求过于频繁，请稍后重试", 429)

        method = request.method.upper()
        # These two endpoints accept a scoped service credential only. Never
        # promote a service key to a web user or exempt browser mutations.
        if request.endpoint in ("api.weekly_snapshot", "api.weekly_results"):
            from api.weekly import authenticate_service
            return authenticate_service()
        if method == "GET":
            is_public = request.path in PUBLIC_API_GET
        elif method == "POST":
            is_public = request.path in PUBLIC_API_POST
        else:
            is_public = False

        if not is_public and not g.user:
            return _api_json_error("未登录", 401)

        # CSRF: 变更方法需 cookie + header 双提交
        if method in ("POST", "PUT", "DELETE"):
            header_tok = (
                request.headers.get("X-CSRF-Token")
                or request.headers.get("X-CSRFToken")
            )
            csrf_cookie = request.cookies.get(CSRF_COOKIE)

            if request.path in PUBLIC_API_POST:
                # login/logout: 无 csrf cookie 时放行; 有则校验
                if csrf_cookie and not validate_csrf(csrf_cookie, header_tok):
                    return _api_json_error("CSRF 校验失败", 403)
            else:
                if not validate_csrf(csrf_cookie, header_tok):
                    resp = _api_json_error("CSRF 校验失败", 403)
                    if not csrf_cookie:
                        apply_csrf_cookie(
                            resp, new_csrf_token(),
                            https=getattr(g, "https", False),
                        )
                    return resp
        return None

    @app.after_request
    def _after(resp):
        if hasattr(g, "api_start") and not resp.is_streamed:
            json_bytes = resp.content_length
            if app_compress_json:
                _compress_api_json(resp)
            ms = (time.perf_counter() - g.api_start) * 1000
            resp.headers.add("Server-Timing", f"request;dur={ms:.1f}")
            if os.getenv("VISUAL_API_PERF_LOG") == "1":
                log.info("api_perf method=%s endpoint=%s status=%s json_bytes=%s encoded_bytes=%s total_ms=%.1f",
                         request.method, request.endpoint, resp.status_code, json_bytes, resp.content_length, ms)
        resp.headers["Content-Security-Policy"] = CSP_HEADER
        # 首次访问 HTML / auth/me 时下发 csrf cookie
        if request.method == "GET":
            path = request.path
            need_bootstrap = (
                path == "/"
                or path.endswith(".html")
                or path == "/api/auth/me"
            )
            if need_bootstrap and not request.cookies.get(CSRF_COOKIE):
                already = CSRF_COOKIE in (resp.headers.getlist("Set-Cookie") or []) or any(
                    str(v).startswith(f"{CSRF_COOKIE}=")
                    for v in resp.headers.getlist("Set-Cookie")
                )
                if not already:
                    https = secure_cookies(request)
                    apply_csrf_cookie(resp, new_csrf_token(), https=https)
        return resp

    def _redirect_login(target):
        next_url = ""
        if target and target.startswith("/") and not target.startswith("//"):
            next_url = "?next=" + quote(target)
        resp = redirect("/login.html" + next_url, code=302)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def _send_static(rel):
        # 防穿越: send_from_directory 已限制在 STATIC_DIR
        resp = send_from_directory(STATIC_DIR, rel)
        resp.headers["Cache-Control"] = (
            _VENDOR_CACHE if _IMMUTABLE_VENDOR.match(rel) else "no-store"
        )
        return resp

    @app.route("/login.html")
    def login_page():
        return _send_static("login.html")

    @app.route("/")
    @app.route("/index.html")
    def index_page():
        if not g.user:
            return _redirect_login(request.path if request.path != "/" else "/index.html")
        return _send_static("index.html")

    @app.route("/css/<path:filename>")
    def css_files(filename):
        return _send_static(f"css/{filename}")

    @app.route("/js/<path:filename>")
    def js_files(filename):
        return _send_static(f"js/{filename}")

    @app.route("/favicon.ico")
    def favicon():
        # 未提供站点图标：浏览器的默认探测直接返回空响应，避免命中 SPA 兜底。
        return Response(status=204, headers={"Cache-Control": "public, max-age=86400"})

    @app.route("/<path:filename>")
    def pages_or_spa(filename):
        if filename.startswith("api/"):
            # 未知 /api/* 不落到 SPA, 交给 HTTPException handler 统一返回 JSON 404
            from werkzeug.exceptions import NotFound
            raise NotFound()
        if filename.endswith((".js", ".css")):
            return _send_static(filename)
        if filename.endswith(".html"):
            if not g.user:
                return _redirect_login("/" + filename)
            return _send_static(filename)
        # SPA fallback
        if not g.user:
            return _redirect_login("/" + filename)
        return _send_static("index.html")

    return app


def bootstrap_admin():
    """初始化 DB 并从 ADMIN_USERNAME/PASSWORD 同步管理员。"""
    import trades

    try:
        trades.init_db()
        log.info(f"交易记录数据库已就绪: {trades._db_path}")
    except Exception as e:
        log.warning(f"交易记录数据库初始化失败: {e}")

    admin_user = os.environ.get("ADMIN_USERNAME", "").strip()
    admin_pass = os.environ.get("ADMIN_PASSWORD", "")
    if admin_user and admin_pass:
        try:
            if trades.count_admins() == 0:
                trades.create_user(admin_user, admin_pass, is_admin=True)
                log.info(f"已创建管理员账号: {admin_user}")
            else:
                status = trades.sync_admin_password(admin_user, admin_pass)
                if status == "updated":
                    log.info(f"管理员 {admin_user} 口令已与 .env 同步 (旧口令/会话已失效)")
                elif status == "unchanged":
                    log.info("管理员口令与 .env 一致")
                elif status == "not_admin":
                    log.warning(f"用户 {admin_user} 存在但非管理员, 忽略 .env 口令")
                else:
                    log.warning(f"已存在其他管理员, 忽略 .env 的 {admin_user}")
        except Exception as e:
            log.warning(f"管理员账号同步失败: {e}")
    elif admin_user or admin_pass:
        log.warning("ADMIN_USERNAME 与 ADMIN_PASSWORD 需同时设置")
    else:
        log.warning("未设置 ADMIN_USERNAME/ADMIN_PASSWORD，无管理员时无法创建用户")


def start_background_jobs():
    """磁盘缓存清理、股票列表预热、质押定时刷新、持仓监控。"""
    import market
    import quote_snapshots

    try:
        quote_snapshots.start(market.AF_API_KEY)
    except Exception as exc:
        log.warning("全池快照启动失败，使用按标的取数: %s", type(exc).__name__)

    try:
        market._disk_cache.cleanup()
        log.info(f"磁盘缓存已清理 (上限 {market.CACHE_MAX_MB}MB)")
    except Exception:
        pass

    try:
        market.cleanup_cache_tmp_dirs()
    except Exception:
        pass

    # 静态列表预热: 走后台线程, 避免"24h 后第一次取用"落在用户请求上同步刷新
    # (指数/股票走麦蕊, 港美股走 AF/akshare, 冷启动或上游慢时不阻塞搜索)
    def _warm_static_lists():
        for name, fn in (("股票列表", lambda: market._load_stock_list()),
                         ("指数列表", lambda: market._load_index_cache()),
                         ("港股列表", lambda: market._load_universe("hk")),
                         ("美股列表", lambda: market._load_universe("us"))):
            try:
                fn()
            except Exception as e:
                log.warning(f"{name} 预热失败: {e}")
        try:
            market._build_search_index()
        except Exception as e:
            log.warning(f"本地搜索索引构建失败，保留旧索引并回退列表搜索: {e}")

    threading.Thread(target=_warm_static_lists, daemon=True).start()
    def _search_index_scheduler():
        while True:
            time.sleep(6 * 3600)
            try:
                market._build_search_index()
            except Exception as e:
                log.warning(f"定时搜索索引构建失败，继续使用旧索引: {e}")
            # 顺带周期清理: 磁盘缓存过期/配额与 .cache 残留 (此前仅启动时执行一次,
            # 常驻数月的容器会同时违反 24h/50MB 规则)
            try:
                market._disk_cache.cleanup()
            except Exception as e:
                log.warning(f"磁盘缓存定期清理失败: {e}")
            try:
                market.cleanup_cache_tmp_dirs()
            except Exception as e:
                log.warning(f".cache 临时目录清理失败: {e}")
    threading.Thread(target=_search_index_scheduler, daemon=True).start()
    threading.Thread(target=market._pledge_scheduler, daemon=True).start()

    try:
        import monitor as _mon
        _mon.start_background(market.get_af, fallback_quotes=market.fetch_quotes)
        log.info("持仓监控线程已启动")
        # 交易日到点提醒「未设止盈/保本/止损」的持仓 (独立线程, 不拉行情)
        _mon.start_risk_reminder()
        log.info("未设风控价提醒线程已启动")
    except Exception as e:
        log.warning(f"持仓监控启动失败: {e}")

    try:
        from api import screener as _scr
        _scr.start_worker()
        log.info("选股任务 worker 已启动")
    except Exception as e:
        log.warning(f"选股 worker 启动失败: {e}")

    try:
        import factors as _fac
        _fac.start_scheduler()
        log.info("因子库调度线程已启动")
    except Exception as e:
        log.warning(f"因子库调度启动失败: {e}")

    try:
        import build_daily_chart_cache as _chart_cache
        _chart_cache.start_scheduler()
        log.info("图表日K预热调度已启动")
    except Exception as e:
        log.warning(f"图表日K预热调度启动失败: {e}")

    try:
        import watchdog as _wd
        _wd.start_background(market.get_af, fallback_quotes=market.fetch_quotes)
        log.info("看门狗线程已启动")
    except Exception as e:
        log.warning(f"看门狗启动失败: {e}")

    try:
        import memguard as _mg
        _mg.start_background()
        log.info("内存看门狗线程已启动")
    except Exception as e:
        log.warning(f"内存看门狗启动失败: {e}")
