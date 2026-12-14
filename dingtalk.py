"""钉钉群机器人推送 (薄包装 myappnotify)。

配置来自环境变量 DINGDING_WEB_HOOK_TOKEN / DINGDING_BOT_SIGN,
由 server.py 的 .env 加载器注入; 单跑时本模块会自行读取 visual/.env。
失败只打日志, 不抛异常。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import myappnotify

log = logging.getLogger("dingtalk")

SCRIPT_DIR = Path(__file__).resolve().parent
_CREDENTIALS = ("DINGDING_WEB_HOOK_TOKEN", "DINGDING_BOT_SIGN")


def _load_env():
    """未设置时从 visual/.env (其次上一级) 补环境变量, 不覆盖已有值。"""
    if all(os.environ.get(key) for key in _CREDENTIALS):
        return
    for env_dir in (SCRIPT_DIR, SCRIPT_DIR.parent):
        env_file = env_dir / ".env"
        if not env_file.exists():
            continue
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    if k in _CREDENTIALS and k not in os.environ:
                        os.environ[k] = v
        except OSError as e:
            log.warning(f"读取 {env_file} 失败: {e}")
        break


def configured() -> bool:
    """与 SDK 保持一致，令牌和签名密钥均须非空。"""
    _load_env()
    return all(os.environ.get(key, "").strip() for key in _CREDENTIALS)


def _send(sender, title, text) -> bool:
    try:
        if not configured():
            log.info("未配置钉钉，跳过通知")
            return False
        return bool(sender(title, text))
    except Exception:
        # 异常原文可能含签名 URL。
        log.warning("钉钉通知发送异常")
        return False


def send_markdown(title, text) -> bool:
    """发送 Markdown 消息。未配置或发送失败返回 False。"""
    return _send(myappnotify.send_dingtalk, title, text)


def send_action_card(title, text) -> bool:
    """发送仅含标题与正文的 ActionCard。"""
    return _send(myappnotify.send_dingtalk_action_card, title, text)
