"""宿主机告警独立运行。标准输入第一行为标题，其余是正文。"""

import base64
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlencode


def _credentials():
    keys = ("DINGDING_WEB_HOOK_TOKEN", "DINGDING_BOT_SIGN")
    values = {key: os.environ.get(key, "").strip() for key in keys}
    if not all(values.values()):
        path = Path(os.environ.get("HOST_MEMWATCH_ENV") or Path(__file__).resolve().parents[1] / ".env")
        try:
            # 只补齐签名所需的值，绝不 source 配置文件或展开 shell 表达式。
            with path.open(encoding="utf-8-sig") as stream:
                for line in stream:
                    key, sep, value = line.strip().partition("=")
                    key = key.strip()
                    if key.startswith("export "):
                        key = key[7:].strip()
                    if sep and key in values and not values[key]:
                        values[key] = value.strip().strip('"').strip("'").strip()
        except (OSError, UnicodeError):
            pass
    return tuple(values[key] for key in keys)


def _post(token, secret, title, text):
    stamp = str(round(time.time() * 1000))
    digest = hmac.new(secret.encode(), (stamp + "\n" + secret).encode(), hashlib.sha256).digest()
    query = urlencode({"access_token": token, "timestamp": stamp, "sign": base64.b64encode(digest)})
    payload = {"msgtype": "markdown", "markdown": {"title": title, "text": f"### {title}\n\n{text}"}}
    # 固定 HTTPS 目标，不把带签名的请求路径转发到重定向地址。
    conn = http.client.HTTPSConnection("oapi.dingtalk.com", timeout=10)
    try:
        conn.request("POST", "/robot/send?" + query, json.dumps(payload, ensure_ascii=False).encode(),
                     {"Content-Type": "application/json; charset=utf-8"})
        response = conn.getresponse()
        if response.status != 200:
            return f"HTTP {response.status}"
        code = json.loads(response.read(65536)).get("errcode")
        if type(code) is not int:
            return "响应无有效错误码"
        return f"errcode={code}" if code else None
    finally:
        conn.close()


def send(title, text):
    try:
        token, secret = _credentials()
        if not token or not secret:
            print("host_memwatch: 未配置完整的钉钉签名凭据，跳过推送", file=sys.stderr)
            return False
        error = _post(token, secret, title, text)
    except Exception as exc:
        # HTTP 异常和机器人响应可能包含完整签名 URL，只记录错误类型或数字码。
        error = type(exc).__name__
    if error:
        print(f"host_memwatch: 钉钉推送失败 ({error})", file=sys.stderr)
        return False
    return True


if __name__ == "__main__":
    title, _, text = sys.stdin.buffer.read().decode("utf-8", "replace").partition("\n")
    send(title, text)
