"""自建 DERP watchdog 的有界探测合同。"""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parent.parent
WATCHDOG = ROOT / "tools" / "derper_watchdog.sh"


class DerperWatchdogContractTests(unittest.TestCase):
    def setUp(self):
        self.source = WATCHDOG.read_text(encoding="utf-8")

    def test_local_stun_probe_has_process_timeout(self):
        self.assertIn("timeout 8s python3 /usr/local/bin/ts_stun.py", self.source)

    def test_local_https_probe_bypasses_proxy_and_verifies_certificate(self):
        self.assertIn("curl --noproxy '*'", self.source)
        self.assertIn('--cacert "$CERT"', self.source)
        self.assertIn('cert_subject=$(openssl x509', self.source)
        self.assertIn('cert_issuer=$(openssl x509', self.source)
        self.assertIn("--connect-timeout 3", self.source)

    def test_restart_has_process_timeout(self):
        self.assertIn("timeout 15s systemctl restart derper", self.source)

    def test_watchdog_keeps_expected_derper_contract(self):
        self.assertIn('PORT="${DERP_PORT:-8443}"', self.source)
        self.assertIn('grep -q -- "-a :${PORT}"', self.source)
        self.assertIn('DERP_CERT:-/etc/derper/${DOM}.crt', self.source)
        self.assertIn('https://$DOM:$PORT/generate_204', self.source)
        self.assertIn('[ "$stun_ok" = "ok" ]', self.source)
        self.assertIn('[ "$code" = "204" ]', self.source)


if __name__ == "__main__":
    unittest.main()
