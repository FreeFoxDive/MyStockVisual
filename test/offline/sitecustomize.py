"""CI 行情、通知均使用夹具；仅允许 Python 测试进程及其子进程访问本机。"""
import ipaddress
import os
import socket
import sys

# 普通离线用例不启动常驻告警线程。通知专测会显式启用并手动消费各自的队列。
os.environ.setdefault("ERROR_NOTIFY_DISABLED", "1")


def _local_host(host):
    if host is None or host in ("", "localhost", b"localhost"):
        return True
    try:
        if isinstance(host, bytes):
            host = host.decode("ascii")
        return ipaddress.ip_address(host).is_loopback
    except (ValueError, TypeError):
        return False


def _offline(event, args):
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and args[0].family in (socket.AF_INET, socket.AF_INET6):
        host = args[1][0]
    else:
        return
    if not _local_host(host):
        raise OSError("离线测试禁止访问外部网络")


sys.addaudithook(_offline)
