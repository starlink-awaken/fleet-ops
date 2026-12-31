#!/usr/bin/env python3
"""Genesis service backup (unit-mac-04): prometheus snapshot API + loki data + grafana db/provisioning + alertmanager + omlx-gateway config. Keep 7."""
import base64
import datetime
import glob
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import urllib.request

SSH_KEY = os.path.expanduser("~/.ssh/id_ed25519_standby")
SSHD_USER = "xiamingxing@127.0.0.1"


def _read_bytes_with_fallback(path, allow_ssh=True):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError as direct_err:
        if not allow_ssh or not os.path.isfile(SSH_KEY):
            raise
        r = subprocess.run(
            ["/usr/bin/ssh", "-F", "/dev/null", "-o", "BatchMode=yes",
             "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
             "-o", "ConnectTimeout=5", "-i", SSH_KEY, SSHD_USER,
             "cat " + shlex.quote(path)],
            capture_output=True, timeout=15, check=False)
        if r.returncode != 0 or not r.stdout:
            raise direct_err
        return r.stdout


def _add_bytes(tar, arcname, data):
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    info.mode = 0o600
    tar.addfile(info, io.BytesIO(data))


def _write_tar_atomic(dest_dir, name, add_fn):
    final_path = os.path.join(dest_dir, name)
    tmp_path = final_path + ".part"
    try:
        with tarfile.open(tmp_path, "w:gz") as t:
            add_fn(t)
        os.replace(tmp_path, final_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def main():
    base = os.path.expanduser(os.environ.get("GENESIS_MON_BASE", "~/monitoring"))
    backup_root = os.path.join(base, "backups")
    auth_file = os.path.expanduser("~/.config/genesis/service-auth.txt")
    auth_line = open(auth_file).read().strip()
    prom_password = auth_line.rsplit(":", 1)[1]
    prom_auth = base64.b64encode(("genesis:" + prom_password).encode()).decode()
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(backup_root, stamp)
    os.makedirs(dest, exist_ok=True)
    os.chmod(dest, 0o700)

    ok = True

    try:
        req = urllib.request.Request("http://127.0.0.1:9090/api/v1/admin/tsdb/snapshot", method="POST")
        req.add_header("Authorization", "Basic " + prom_auth)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        resp = json.loads(opener.open(req, timeout=120).read())
        name = resp["data"]["name"]
        snap = os.path.join(base, "prometheus", "data", "snapshots", name)
        if not os.path.isdir(snap):
            raise RuntimeError("snapshot dir missing: " + name)
        _write_tar_atomic(dest, "prometheus-snapshot.tar.gz",
                          lambda t: t.add(snap, arcname="prometheus-snapshot"))
        shutil.rmtree(snap, ignore_errors=True)
    except Exception as e:
        ok = False
        print("prometheus snapshot error:", e)

    try:
        _write_tar_atomic(dest, "loki-data.tar.gz",
                          lambda t: t.add(os.path.join(base, "loki-data"), arcname="loki-data"))
    except Exception as e:
        ok = False
        print("loki backup error:", e)

    try:
        def _add_grafana(t):
            t.add(os.path.join(base, "grafana-12.4.2", "data", "grafana.db"), arcname="grafana.db")
            t.add(os.path.join(base, "grafana-12.4.2", "conf", "provisioning"), arcname="provisioning")
        _write_tar_atomic(dest, "grafana.tar.gz", _add_grafana)
    except Exception as e:
        ok = False
        print("grafana backup error:", e)

    try:
        def _add_am(t):
            am_dir = os.path.join(base, "alertmanager-0.28.1.darwin-arm64")
            t.add(os.path.join(am_dir, "alertmanager.yml"), arcname="alertmanager.yml")
            t.add(os.path.join(am_dir, "data"), arcname="data")
        _write_tar_atomic(dest, "alertmanager.tar.gz", _add_am)
    except Exception as e:
        ok = False
        print("alertmanager backup error:", e)

    try:
        cfg_path = "/Volumes/Model/omlx/gateway/litellm-config.yaml"
        auth_py_path = ("/Volumes/Model/omlx/gateway/venv/lib/python3.13/site-packages/"
                        "litellm/proxy/auth/user_api_key_auth.py")
        cfg_raw = _read_bytes_with_fallback(cfg_path).decode("utf-8")
        cfg_safe = re.sub(r"(?m)^(\s*(?:api_key|master_key|secret_key)\s*:\s*).*$",
                          r"\1<REDACTED>", cfg_raw)
        auth_py_raw = _read_bytes_with_fallback(auth_py_path)
        run_sh = os.path.expanduser("~/.local/share/omlx/run-gateway.sh")
        plist_p = "/Library/LaunchDaemons/com.omlx.gateway.plist"
        run_sh_raw = _read_bytes_with_fallback(run_sh, allow_ssh=False) if os.path.exists(run_sh) else None
        plist_raw = _read_bytes_with_fallback(plist_p, allow_ssh=False) if os.path.exists(plist_p) else None

        def _add_omlx(t):
            _add_bytes(t, "litellm-config.yaml", cfg_safe.encode("utf-8"))
            _add_bytes(t, "litellm-user_api_key_auth.py", auth_py_raw)
            if run_sh_raw is not None:
                _add_bytes(t, "run-gateway.sh", run_sh_raw)
            if plist_raw is not None:
                _add_bytes(t, "com.omlx.gateway.plist", plist_raw)
        _write_tar_atomic(dest, "omlx-gateway.tar.gz", _add_omlx)
    except Exception as e:
        ok = False
        print("omlx gateway backup error:", e)

    try:
        dirs = sorted(d for d in glob.glob(os.path.join(backup_root, "20*")) if os.path.isdir(d))
        for d in dirs[:-7]:
            shutil.rmtree(d, ignore_errors=True)
    except Exception as e:
        print("retention error:", e)

    for f in glob.glob(os.path.join(dest, "*.tar.gz")):
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
    print(("OK " if ok else "PARTIAL ") + dest)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
