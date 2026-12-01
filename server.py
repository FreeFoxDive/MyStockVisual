#!/usr/bin/env python3
"""
Visual K线图 HTTP 服务器
========================
Flask + Waitress；行情数据见 market.py，鉴权/限流见 security.py。

用法:
  python -u visual/server.py                   # 默认 localhost:8888
  python -u visual/server.py --port 9999
  python -u visual/server.py --host 0.0.0.0
"""
from __future__ import annotations

import argparse
import io
import logging
import os
import socket
import sys
from contextlib import ExitStack
from pathlib import Path

# Windows GBK 编码兼容
if sys.platform == "win32":
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from app import bootstrap_admin, create_app, start_background_jobs  # noqa: E402
from security import RATE_LIMIT_PER_MIN, proxy_options  # noqa: E402

log = logging.getLogger("server")


def _install_thread_excepthook():
    """线程未捕获异常不走 logging(默认只写 stderr), 这里记录到日志。

    以 ERROR + exc_info 记录, 由 error_notify 的日志观察者异步取告警并节流,
    因此无需在此重复推送。钩子整体 try/except, 绝不影响主流程。
    """
    import threading

    def _hook(args):
        try:
            thread = getattr(args, "thread", None)
            name = getattr(thread, "name", None) or "?"
            exc = getattr(args, "exc_value", None)
            if exc is None:
                exc = getattr(args, "exc_type", Exception)("unhandled thread error")
            log.error(f"线程 {name} 未捕获异常: {exc}", exc_info=exc)
        except Exception:
            pass

    threading.excepthook = _hook


def main():
    parser = argparse.ArgumentParser(description="Visual K线图 HTTP 服务器")
    parser.add_argument("--port", type=int, default=8888, help="监听端口 (default: 8888)")
    parser.add_argument("--host", type=str, default="localhost", help="监听地址 (default: localhost)")
    args = parser.parse_args()

    with ExitStack() as stack:
        listen = {"host": args.host, "port": args.port}
        if sys.platform == "win32":
            # Windows 上 SO_REUSEADDR 允许两个 Waitress 实例同时接收同一端口的请求。
            # 先独占绑定所有地址，再初始化数据库和后台任务。
            from waitress.adjustments import Adjustments

            sockets = []
            for family, kind, proto, address in Adjustments(**listen).listen:
                sock = stack.enter_context(socket.socket(family, kind, proto))
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                if family == socket.AF_INET6:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                try:
                    sock.bind(address)
                except OSError as exc:
                    parser.exit(1, f"无法监听 {address}: {exc}\n")
                sockets.append(sock)
            listen = {"sockets": sockets}
        _run_server(args, listen)


def _run_server(args, listen):
    proxy = proxy_options()
    app = create_app()
    bootstrap_admin()
    _install_thread_excepthook()
    start_background_jobs()

    import kline_source

    chains = kline_source.describe_chains()
    print(f"""
╔══════════════════════════════════════════╗
║   📈 Visual K线图 股票可视化              ║
║   数据源链 (主源→回退, KLINE_SOURCE_*):   ║
║     分钟: {chains['minute']:<28}║
║     分时: {chains['intraday']:<28}║
║     股票: {chains['stock']:<28}║
║     指数: {chains['index']:<28}║
║     基金: {chains['fund']:<28}║
║   地址: http://{args.host}:{args.port}             ║
║   速率限制: {RATE_LIMIT_PER_MIN} 次/分钟           ║
╚══════════════════════════════════════════╝
""", flush=True)

    try:
        from waitress import serve
        threads = max(2, int(os.environ.get("WAITRESS_THREADS", "8")))
        serve(app, threads=threads, **proxy, **listen)
    except KeyboardInterrupt:
        log.info("服务器已停止")


if __name__ == "__main__":
    main()
