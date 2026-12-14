"""宿主告警离线测试。模拟 Linux 内存、Docker 事件与钉钉 HTTPS 接口。"""
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("host_memwatch_dingtalk", SCRIPTS / "host_memwatch_dingtalk.py")
robot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(robot)


class HostMemwatchTest(unittest.TestCase):
    def setUp(self):
        # WindowsApps/bash.exe 是 WSL 启动器，本地脚本用 Git Bash。
        self.bash = (r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else shutil.which("bash"))
        if not self.bash or not Path(self.bash).is_file():
            self.skipTest("bash unavailable")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = tmp.name

    def run_mode(self, mode):
        # 运行真实入口和冷却逻辑。仅替换外部进程，不加载实际的 .env。
        script = r"""
python3() {
  printf 'argv: %s\n' "$*"
  printf 'NOTIFIED: '
  cat
  printf '\n'
}
awk() {
  case "$2" in
    key=MemAvailable) echo 102400 ;;
    key=SwapTotal) echo 1024000 ;;
    key=SwapFree) echo 102400 ;;
    *) command awk "$@" ;;
  esac
}
docker() {
  echo '1234567890 oom other 137'
  echo '1234567890 oom stock-visual 137'
  echo '1234567890 die stock-visual 137'
  for i in 1 2 3 4; do echo '1234567890 die stock-visual 1'; done
}
source "$0" "$1"
"""
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HOST_", "DINGDING_"))}
        env.update(HOST_MEMWATCH_STATE="state", HOST_MEMWATCH_ENV="unused.env",
                   DINGDING_WEB_HOOK_TOKEN="dummy-access-token", DINGDING_BOT_SIGN="dummy-secret")
        result = subprocess.run([self.bash, "-c", script, (SCRIPTS / "host_memwatch.sh").as_posix(), mode],
                                cwd=self.cwd, env=env, capture_output=True, text=True,
                                encoding="utf-8", timeout=10, check=True)
        for credential in ("dummy-access-token", "dummy-secret"):
            self.assertNotIn(credential, result.stdout + result.stderr)
        for line in result.stdout.splitlines():
            if line.startswith("argv:"):
                self.assertRegex(line, r"^argv: -I -S .*/host_memwatch_dingtalk\.py$")
        return result.stdout

    def test_check_low_memory_and_swap_have_separate_cooldowns(self):
        first = self.run_mode("check")
        self.assertIn("NOTIFIED: 宿主机内存不足", first)
        self.assertIn("MemAvailable 100MB < 120MB", first)
        self.assertIn("NOTIFIED: 宿主机 swap 偏高", first)
        self.assertIn("swap 已用 90% > 60%", first)
        self.assertEqual(self.run_mode("check"), "")

    def test_oom_and_restart_storm_keep_deduplication(self):
        messages = self.run_mode("events")
        self.assertEqual(messages.count("NOTIFIED:"), 2)
        self.assertEqual(messages.count("NOTIFIED: stock-visual OOM"), 1)
        self.assertIn("action=oom exit=137", messages)
        self.assertIn("NOTIFIED: stock-visual 重启风暴", messages)
        self.assertIn("600s 内退出 4 次", messages)


class HostDingTalkTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env_file = Path(tmp.name) / "host.env"
        env = patch.dict(os.environ, {"HOST_MEMWATCH_ENV": str(self.env_file)}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        mock = patch.object(robot.http.client, "HTTPSConnection")
        self.https = mock.start()
        self.addCleanup(mock.stop)
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"errcode":0}'

    def test_env_file_and_environment_override_signed_markdown(self):
        self.env_file.write_text('DINGDING_WEB_HOOK_TOKEN=file-token\nexport DINGDING_BOT_SIGN = "SEC-demo"\n',
                                 encoding="utf-8-sig")
        os.environ["DINGDING_WEB_HOOK_TOKEN"] = "token+/="
        with patch.object(robot.time, "time", return_value=1700000000.25):
            self.assertTrue(robot.send("宿主机内存不足", "低于 120MB"))
        self.https.assert_called_once_with("oapi.dingtalk.com", timeout=10)
        method, url, data, headers = self.conn.request.call_args.args
        self.assertEqual((method, urlsplit(url).path), ("POST", "/robot/send"))
        self.assertEqual(parse_qs(urlsplit(url).query), {
            "access_token": ["token+/="], "timestamp": ["1700000000250"],
            "sign": ["HUNdUcjxyZMCBHXnLRRApa20MQeZLipXNUjukns8+ho="],
        })
        self.assertIn("application/json", headers["Content-Type"])
        self.assertEqual(json.loads(data), {"msgtype": "markdown", "markdown": {
            "title": "宿主机内存不足", "text": "### 宿主机内存不足\n\n低于 120MB"}})
        self.conn.close.assert_called_once()

    def test_default_visual_dotenv(self):
        os.environ.pop("HOST_MEMWATCH_ENV")
        self.env_file.with_name(".env").write_text(
            "DINGDING_WEB_HOOK_TOKEN=token\nDINGDING_BOT_SIGN='SEC-demo'", encoding="utf-8")
        with patch.object(robot, "__file__", str(self.env_file.parent / "scripts" / "helper.py")):
            self.assertEqual(robot._credentials(), ("token", "SEC-demo"))

    def test_missing_configuration_skips_without_network(self):
        for token in ("", "dummy-access-token"):
            os.environ["DINGDING_WEB_HOOK_TOKEN"] = token
            with redirect_stderr(io.StringIO()) as logs:
                self.assertFalse(robot.send("测试", "正文"))
            self.assertIn("跳过推送", logs.getvalue())
            self.assertNotIn("dummy-access-token", logs.getvalue())
        self.https.assert_not_called()

    def test_http_and_robot_failures_do_not_disclose_request_or_response(self):
        os.environ.update(DINGDING_WEB_HOOK_TOKEN="token-value", DINGDING_BOT_SIGN="secret-value")
        sensitive = "/robot/send?access_token=token-value&sign=secret-value"
        for status, body, exception, expected in [
            (403, b"", None, "HTTP 403"),
            (200, json.dumps({"errcode": 310000, "errmsg": sensitive}).encode(), None, "errcode=310000"),
            (200, json.dumps({"errcode": sensitive}).encode(), None, "无有效错误码"),
            (200, b"", OSError(sensitive), "OSError"),
        ]:
            self.response.status = status
            self.response.read.return_value = body
            self.conn.request.side_effect = exception
            with self.subTest(expected=expected), redirect_stderr(io.StringIO()) as logs:
                self.assertFalse(robot.send("测试", "正文"))
                self.assertIn(expected, logs.getvalue())
                self.assertNotRegex(logs.getvalue(), r"token-value|secret-value|/robot/send|sign=")
