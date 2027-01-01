"""i9 journal 外发转发器与接收器端到端测试（纯线程 + 真 TCP 回环，无 subprocess）。"""
import importlib.util
import json
import tempfile
import threading
import time
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _load(name, fname):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / fname)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class JournalForensicsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fwd_mod = _load("i9_fwd_test", "i9_journal_forwarder.py")
        cls.rcv_mod = _load("i9_rcv_test", "i9_journal_receiver.py")

    def _start_rcv(self, allow="127.0.0.1", out_dir=None, port=0):
        td = tempfile.TemporaryDirectory() if out_dir is None else None
        d = out_dir or td.name
        srv = self.rcv_mod.make_server("127.0.0.1", port, allow, d)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        return srv, d, td

    def test_end_to_end_delivery_and_non_allowlisted_rejected(self):
        srv, out_dir, td = self._start_rcv(allow="127.0.0.1")
        port = srv.server_address[1]
        fwd = self.fwd_mod.Forwarder("127.0.0.1", port, max_buffer=500, reconnect_max_sec=1.0)
        t = threading.Thread(target=fwd.run, daemon=True)
        t.start()
        try:
            for i in range(80):
                fwd.enqueue(f"marker-line-{i}")
            files = list(Path(out_dir).glob("*.jsonl"))
            deadline = time.time() + 5
            while time.time() < deadline:
                files = list(Path(out_dir).glob("*.jsonl"))
                if files and sum(1 for _ in open(files[0])) >= 80:
                    break
                time.sleep(0.1)
            self.assertTrue(files, "receiver wrote no file")
            rows = [json.loads(l) for l in open(files[0])]
            self.assertEqual(len(rows), 80)
            self.assertEqual(rows[0]["m"], "marker-line-0")
            self.assertIn("received_at", rows[0])

            # 不允许的来源 IP 连接后数据不落地
            srv.allow_ip = "10.255.255.1"
            before = sum(1 for _ in open(files[0]))
            fwd.enqueue("should-be-rejected")
            time.sleep(0.5)
            after = sum(1 for _ in open(files[0]))
            self.assertEqual(after, before, "rejected peer line must not be written")
        finally:
            fwd.stop()
            t.join(timeout=5)
            srv.shutdown()
            srv.server_close()
            if td is not None:
                td.cleanup()

    def test_receiver_outage_buffers_and_reconnects_without_crash(self):
        srv, out_dir, td = self._start_rcv(allow="127.0.0.1")
        port = srv.server_address[1]
        srv.shutdown()
        srv.server_close()

        fwd = self.fwd_mod.Forwarder("127.0.0.1", port, max_buffer=50, reconnect_max_sec=1.0)
        t = threading.Thread(target=fwd.run, daemon=True)
        t.start()
        try:
            for i in range(100):
                fwd.enqueue(f"outage-line-{i}")
            time.sleep(0.5)
            self.assertTrue(t.is_alive(), "forwarder must survive receiver outage")
            self.assertLessEqual(len(fwd.q), 50, "queue must stay bounded by max_buffer")

            srv2 = self.rcv_mod.make_server("127.0.0.1", port, "127.0.0.1", out_dir)
            t2 = threading.Thread(target=srv2.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            t2.start()
            try:
                deadline = time.time() + 6
                got = []
                while time.time() < deadline:
                    files = list(Path(out_dir).glob("*.jsonl"))
                    if files:
                        got = [json.loads(l)["m"] for l in open(files[0])]
                        if len(got) >= 40:
                            break
                    time.sleep(0.2)
                self.assertGreaterEqual(len(got), 40, f"expected buffered backlog after reconnect, got {len(got)}")
                self.assertEqual(got, sorted(got, key=lambda s: int(s.rsplit('-', 1)[1])),
                                 "lines should keep FIFO order")
            finally:
                srv2.shutdown()
                srv2.server_close()
        finally:
            fwd.stop()
            t.join(timeout=5)
            if td is not None:
                td.cleanup()


if __name__ == "__main__":
    unittest.main()


class JournalReceiverRetentionTests(unittest.TestCase):
    def test_gc_runs_on_persistent_connection_without_close(self):
        mod = _load("i9_rcv_gc_test", "i9_journal_receiver.py")
        with tempfile.TemporaryDirectory() as td:
            oldf = Path(td) / "unit-node-04-20000101.jsonl"
            oldf.write_text('{"m": "old"}\n')
            old_t = time.time() - 5 * 86400
            import os
            os.utime(oldf, (old_t, old_t))
            srv = mod.make_server("127.0.0.1", 0, "127.0.0.1", td, keep_days=3.0)
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            t.start()
            port = srv.server_address[1]
            try:
                import socket
                with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
                    s.sendall(b'{"m": "keep-alive-line"}\n')
                    deadline = time.time() + 5
                    while time.time() < deadline:
                        files = [f for f in Path(td).glob("unit-node-04-*.jsonl") if f.name != oldf.name]
                        line_written = any("keep-alive-line" in f.read_text() for f in files)
                        if line_written and not oldf.exists():
                            break
                        time.sleep(0.05)
                self.assertFalse(oldf.exists(), "过期取证文件应在连接保持期间被定期清理")
                files = [f for f in Path(td).glob("*.jsonl") if "keep-alive-line" in f.read_text()]
                self.assertEqual(len(files), 1)
            finally:
                srv.shutdown()
                srv.server_close()
