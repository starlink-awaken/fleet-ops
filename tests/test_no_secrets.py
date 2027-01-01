"""防止密钥误入仓。仓库是私有的,但"私有"不是理由:历史一旦写进 git 就很难彻底清除。"""
import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _run_guard  # noqa: E402

REPO = Path(__file__).resolve().parent.parent

PATTERNS = {
    "OpenAI/兼容 key": re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    "GitHub token": re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}"),
    "私钥": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "企业微信 webhook": re.compile(r"qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=\S+"),
    "Bark 推送地址": re.compile(r"api\.day\.app/[A-Za-z0-9]{10,}"),
    "Telegram bot token": re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"),
    "AWS key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
}


def tracked_text_files():
    out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=REPO,
                         capture_output=True, text=True, check=True).stdout.split("\n")
    for rel in filter(None, out):
        p = REPO / rel
        if p.name == "test_no_secrets.py" or not p.is_file():
            continue
        try:
            yield rel, p.read_text()
        except (UnicodeDecodeError, OSError):
            continue


class NoSecrets(unittest.TestCase):
    def test_no_secret_patterns(self):
        hits = [(rel, name) for rel, text in tracked_text_files()
                for name, pat in PATTERNS.items() if pat.search(text)]
        self.assertEqual(hits, [], f"疑似密钥: {hits}")

    def test_local_only_files_are_ignored(self):
        ignored = (REPO / ".gitignore").read_text()
        for needle in ("channels.toml", "state.json", ".env"):
            self.assertIn(needle, ignored)


if __name__ == "__main__":
    unittest.main()
