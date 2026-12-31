"""unit-mac-04 备用实例监督器（scripts/standby_supervisor.sh）的**行为**契约。

## 为什么是行为测试而不是字符串断言
2026-12-22 之前只有静态契约（文件里有没有某个端口字面量）。
但这个脚本的全部价值在三个**运行时**行为上，静态断言一个都验不了：

  1. **幂等**：实例健康时重复调用不能把它重启（否则每 2 分钟抖一次）；
  2. **自愈**：实例死了要能自己拉回来（cron 监督的全部意义）；
  3. **不误杀**：端口被别人占着时不能乱杀（只能动确实是本服务的进程）。

旧脚本（ops_console_standby_supervisor.sh）正是靠 cron 才活下来的，
而它当时只有静态契约 ⇒ 改坏了也不会红。这里用真进程 + 真端口把它钉住。
"""
from __future__ import annotations

import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
SUPERVISOR = REPO / "scripts" / "standby_supervisor.sh"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


FAKE_APP = """
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *_a):
        pass


port = 0
host = "127.0.0.1"
for i, a in enumerate(sys.argv):
    if a == "--port":
        port = int(sys.argv[i + 1])
    if a == "--host":
        host = sys.argv[i + 1]
ThreadingHTTPServer((host, port), H).serve_forever()
"""


class StandbySupervisorBehaviour(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="fo-standby-test-"))
        self.app_dir = self.tmp / "tools"
        self.app_dir.mkdir(parents=True)
        self.app = self.app_dir / "fake_app.py"
        self.app.write_text(FAKE_APP, encoding="utf-8")
        self.port = _free_port()
        self.state = self.tmp / "state"
        self.logs = self.tmp / "logs"

    def tearDown(self):
        subprocess.run(["pkill", "-f", str(self.app)], check=False,
                       timeout=30, stdin=subprocess.DEVNULL)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env.update({
            "STANDBY_APP_ROOT": str(self.tmp),
            "STANDBY_STATE": str(self.state),
            "STANDBY_LOGDIR": str(self.logs),
            "STANDBY_BIND_IP": "127.0.0.1",
            "STANDBY_SERVICES": "fake|tools/fake_app.py|%d" % self.port,
        })
        return subprocess.run(["bash", str(SUPERVISOR)], env=env,
                              capture_output=True, text=True, timeout=90)

    def _pid(self) -> int:
        pf = self.state / "fake-standby.pid"
        self.assertTrue(pf.exists(), "pidfile 没写出来")
        return int(pf.read_text().strip())

    def _alive(self, pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def test_starts_instance_and_writes_pidfile(self):
        r = self._run()
        self.assertEqual(r.returncode, 0, "监督器返回码非 0：%s %s" % (r.stdout, r.stderr))
        pid = self._pid()
        self.assertTrue(self._alive(pid))
        self.assertTrue((self.logs / "fake-standby.log").exists())

    def test_second_run_is_idempotent(self):
        self._run()
        first = self._pid()
        time.sleep(1)
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self._pid(), first,
                         "重复调用把健康实例重启了（幂等被破坏）")
        self.assertTrue(self._alive(first), "健康实例被杀了")

    def test_restarts_dead_instance(self):
        self._run()
        first = self._pid()
        os.kill(first, 9)
        time.sleep(1)
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        second = self._pid()
        self.assertNotEqual(second, first, "实例死了却没被拉起来（自愈失效）")
        self.assertTrue(self._alive(second))

    def test_restarts_wedged_process_with_listening_port(self):
        """TCP 仍在监听但 /healthz 持续 503 的假死进程必须被替换。"""
        wedge_app = """
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(503)
        self.end_headers()
    def log_message(self, *_a):
        pass
port = int(sys.argv[sys.argv.index("--port") + 1])
host = sys.argv[sys.argv.index("--host") + 1]
ThreadingHTTPServer((host, port), H).serve_forever()
"""
        self.app.write_text(wedge_app, encoding="utf-8")
        r0 = subprocess.run(
            ["bash", "-c", f'nohup python3 "{self.app}" --port {self.port} --host 127.0.0.1 </dev/null >/dev/null 2>&1 & echo $!'],
            capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        wedged_pid = int(r0.stdout.strip().splitlines()[-1])
        try:
            for _ in range(40):
                try:
                    with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.1)
            # 重写磁盘脚本为健康版，供监督器拉起的新实例使用
            self.app.write_text(FAKE_APP, encoding="utf-8")
            r = self._run()
            self.assertEqual(r.returncode, 0, f"{r.stdout}\n{r.stderr}")
            for _ in range(30):
                if not self._alive(wedged_pid):
                    break
                time.sleep(0.2)
            self.assertEqual(self._alive(wedged_pid), False, "假死旧进程未被清理")
            self.assertNotEqual(self._pid(), wedged_pid)
            self.assertTrue(self._alive(self._pid()))
        finally:
            subprocess.run(["pkill", "-f", str(self.app)], check=False,
                           timeout=10, stdin=subprocess.DEVNULL)

    def test_does_not_kill_foreign_process_on_same_port(self):
        """端口被**别的**程序占着时，不能乱杀它。"""
        import http.server

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()

            def log_message(self, *_a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), H)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            r = self._run()
            # 端口被占 ⇒ 拉不起来是**预期**（返回 1），但外来进程必须还活着
            self.assertNotEqual(r.returncode, 0)
            self.assertTrue(srv.socket.fileno() != -1)
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
