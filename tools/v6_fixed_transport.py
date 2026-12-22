"""舰队计划内 IPv6 探测的固定 SSH 传输，限两处探测点和两台资产。"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import os
import selectors
import stat
import subprocess
import tempfile
import time
from pathlib import Path

PROFILES = {
    "tencent-sv": ("43.173.115.36", "mowzRiVq4lvtt+1j/a90mc6Kp906guSJDf+efLKssMI"),
    "hk-vm": ("143.203.52.36", "b6h2aSvgBumB2bt9W52GgarHM5k8DNmdikXWzOD/ve8"),
}
ASSETS = frozenset(("control-01", "infer-01"))
# 与 config/exposure.toml 的 ports 逐项相同(v6_exposure 固定模式启动时断言),
# 也必须与远端观察脚本 fleet_v6_fixed_probe.py 的 PORTS 同值。
# 2026-12-21 补 8 个注册表在 home/mobile 区的监听口:
#   3000/4000/7890/8890/9090/9290/18080/18700
# 2026-12-22 补 8766: KOS(kairon) 由 home-mac-01 的 sshd 隧道监听 127.0.0.1:8766
#   (lsof 实测 sshd-sess LISTEN)，注册表 svc:kos 已落 home 区 ⇒ 纳入探测端口，
#   否则该口误绑全局 IPv6 时探测盲区。
PORTS = (22, 80, 443, 1234, 3000, 3425, 3430, 4000, 5000, 7000, 7890, 8000, 8090,
         8766, 8890, 9090, 9290, 11434, 18080, 18700, 34378)
MAX_REPLY = 1024
DEADLINE_SECONDS = 14


def _credentials(directory: Path, vantage: str) -> tuple[Path, bytes]:
    address, fingerprint = PROFILES[vantage]
    bundle = directory / vantage
    identity = bundle / "id_ed25519"
    owner = os.getuid()
    if not directory.is_absolute() or directory.resolve(strict=True) != directory:
        raise ValueError
    for path in (directory, bundle):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError
    info = identity.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 8192):
        raise ValueError
    descriptor = os.open(bundle / "known_hosts", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as pin:
        info = os.fstat(pin.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 1024):
            raise ValueError
        data = pin.read(1025)
    if len(data) != info.st_size or len(data.splitlines()) != 1:
        raise ValueError
    host, algorithm, blob = data.split()
    key = base64.b64decode(blob, validate=True)
    actual = base64.b64encode(hashlib.sha256(key).digest()).decode("ascii").rstrip("=")
    if (host, algorithm, actual) != (address.encode("ascii"), b"ssh-ed25519", fingerprint):
        raise ValueError
    return identity, b" ".join((host, algorithm, base64.b64encode(key))) + b"\n"


def _run(argv: tuple[str, ...]) -> tuple[bytes, str]:
    """限制观测时间和输出大小，并保留失败前收到的证据供既有解析器判定。"""
    deadline = time.monotonic() + DEADLINE_SECONDS
    output = bytearray()
    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, bufsize=0)
    try:
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    return bytes(output), "timeout"
                chunk = os.read(process.stdout.fileno(), MAX_REPLY + 1 - len(output))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > MAX_REPLY:
                    return bytes(output[:MAX_REPLY]), "invalid-reply"
        try:
            returncode = process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return bytes(output), "timeout"
        status = {0: "reply", 255: "ssh-unavailable"}.get(returncode, "receiver-rejected")
        return bytes(output), status
    finally:
        if process.stdout is not None:
            process.stdout.close()
        if process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass


def probe(directory: Path, vantage: str, asset: str, addr: str) -> tuple[bytes, str]:
    if vantage not in PROFILES or asset not in ASSETS or not isinstance(addr, str) or "%" in addr:
        return b"", "outside-scope"
    try:
        address = ipaddress.IPv6Address(addr)
    except ValueError:
        return b"", "outside-scope"
    if not address.is_global or address.is_multicast or address.ipv4_mapped is not None:
        return b"", "outside-scope"
    try:
        identity, entry = _credentials(directory, vantage)
    except (OSError, ValueError, RuntimeError):
        return b"", "local-trust-unavailable"

    hostname = PROFILES[vantage][0]
    digest = hashlib.sha256(str(address).encode("ascii")).hexdigest()
    try:
        # 将已校验的单行主机公钥冻结给 OpenSSH，避免校验后被目录内改写。
        with tempfile.TemporaryDirectory(prefix="fleet-v6-ssh-", dir="/tmp") as private:
            frozen = Path(private) / "known_hosts"
            with os.fdopen(os.open(frozen, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as pin:
                pin.write(entry)
            argv = (
                "/usr/bin/ssh", "-nT", "-F", "/dev/null", "-p", "22",
                "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oUpdateHostKeys=no",
                "-oControlMaster=no", "-oControlPath=none", "-oConnectionAttempts=1", "-oConnectTimeout=5",
                "-oPreferredAuthentications=publickey", "-oIdentitiesOnly=yes", "-oIdentityAgent=none",
                "-oIdentityFile=none", "-oCertificateFile=none", "-oPubkeyAcceptedAlgorithms=ssh-ed25519",
                "-oHostKeyAlgorithms=ssh-ed25519", f"-oHostKeyAlias={hostname}",
                f"-oUserKnownHostsFile={frozen}", "-oGlobalKnownHostsFile=/dev/null",
                "-oVerifyHostKeyDNS=no", "-oCheckHostIP=no", "-oClearAllForwardings=yes",
                "-oForwardAgent=no", "-oForwardX11=no", "-i", str(identity),
                f"fleet-v6-observer@{hostname}", f"probe-v1 {asset} {digest}",
            )
            return _run(argv)
    except (OSError, subprocess.SubprocessError):
        return b"", "ssh-unavailable"
