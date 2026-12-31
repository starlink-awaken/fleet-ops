#!/opt/homebrew/bin/python3.13
# /// script
# requires-python = ">=3.11"
# ///
"""按本机生效地图探测在册 DERP 中继，核验 TLS 后读取 /derp/probe。

结果原子写入 <state>/derp_tls.json。加 --notify 时沿用 Fleet Ops 告警通道。
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import re
import select
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Callable

import notify
from fleetlib import load_inventory, local_host_id, state_dir as default_state_dir

# 在册 DERP 中继(按 region 登记) —— **由 config/derp_map.toml 派生, 不再手抄第二份**。
#
# 为什么派生: 端点表与期望值表曾是两份各说各话的副本(2026-12-09 之前), 两处不一致
# ⇒ ⇒ **没有任何工具会发现**(derp_map_check 只看期望值表, derp_tls_check 只看端点表)
# ⇒ ⇒ 派生之后"同批同步四处"这条靠人记的纪律, 从根上少了一处。
#
# 派生规则(与 node_matches 的两支严格对应):
#   cert_name = "sha256-raw:<hex>" ⇒ 指纹钉住 ⇒ 节点 IPv4 必须等于 hostname(IP 当主机名)
#   cert_name = "" 或 = hostname   ⇒ 按证书名(CN)验证 ⇒ 节点必须**无 IPv4**
#   写成"一半" ⇒ **直接报错**, 不静默带病运行(否则会变成"拨测不到、也不报警")。
#
# ⚠ 2026-12-09 起 900 与 901 指的是**同一台物理中继**(tencent-sh 宿主 43.142.115.242,
# HostName=derp.fshwjw.top, DERPPort 8443)——两个 region 身份、一个物理端点。
# ⇒ ⇒ 两个条目的 host_id 相同(告警按 host 聚合, 见 update_alerts 的说明), 用 label 区分
#      是哪个 region 的身份。
# ⚠ bd-bj(120.48.23.127, 0.0998 MB/s)已于 2026-12-09 从 901 退位，作为冷备保留，
#   但不在当前七个现役 Region 的 `config/derp_map.toml` 拨测集合内。Region 903/bwg3、
#   904/hk-vm、905/tencent-sv、906/tencent-light-01 与 907/aly
#   是当前纳管的独立端点。Region 908/bj-aly 已因长连接 reset 退役，保留历史回执，不纳入拨测。
DERP_MAP_CONFIG = Path(__file__).resolve().parent.parent / "config" / "derp_map.toml"


class EndpointConfigError(Exception):
    """期望值文件里的在册端点形态非法 —— 仓内配置问题, 不是控制台漂移。"""


def load_endpoints(path: Path | str = DERP_MAP_CONFIG) -> tuple[dict[str, object], ...]:
    """config/derp_map.toml → 在册端点表(唯一真源派生)。

    读不到 / TOML 非法 / 字段类型非法 / 形态自相矛盾 ⇒ 抛 EndpointConfigError。
    ⚠ 这里是**导入期**求值: 期望值文件坏掉 ⇒ 工具直接起不来 ⇒ 周期作业会显式失败,
    绝不会带着一份"半形态"的期望值去拨测(那正好是本工具要消灭的假绿灯)。
    """
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise EndpointConfigError(f"期望值文件读不到: {p} ({exc})") from exc
    except UnicodeDecodeError as exc:
        raise EndpointConfigError(f"期望值文件不是合法的 UTF-8 文本: {p} ({exc})") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise EndpointConfigError(f"期望值文件 TOML 非法: {p} ({exc})") from exc
    out: list[dict[str, object]] = []
    for row in data.get("region") or ():
        rid = row.get("region_id")
        if isinstance(rid, bool) or not isinstance(rid, int):
            raise EndpointConfigError(f"期望值文件字段非法: {p} (region_id 必须是整数)")
        hostname = row.get("hostname", "")
        ipv4 = row.get("ipv4", "")
        cert_name = row.get("cert_name", "")
        host_id = row.get("host_id", "")
        label = row.get("label", "")
        port = row.get("port", 8443)
        for name, value in (("hostname", hostname), ("ipv4", ipv4), ("cert_name", cert_name),
                            ("host_id", host_id), ("label", label)):
            if not isinstance(value, str):
                raise EndpointConfigError(
                    f"期望值文件字段非法: {p} (region {rid} 的 {name} 必须是字符串)")
        if isinstance(port, bool) or not isinstance(port, int):
            raise EndpointConfigError(
                f"期望值文件字段非法: {p} (region {rid} 的 port 必须是整数)")
        if not hostname:
            raise EndpointConfigError(f"期望值文件字段非法: {p} (region {rid} 缺 hostname)")
        endpoint: dict[str, object] = {
            "host_id": host_id, "label": label, "hostname": hostname,
            "port": port, "region_id": rid,
        }
        if cert_name.startswith("sha256-raw:"):
            # 指纹钉住那一支: node_matches 要求节点的 IPv4 == hostname。
            pin = cert_name.split(":", 1)[1]
            if not pin or ipv4 != hostname:
                raise EndpointConfigError(
                    f"期望值文件形态自相矛盾: {p} (region {rid} 用了 sha256-raw 钉住, "
                    f"则 ipv4 必须等于 hostname; 现在 ipv4={ipv4!r} hostname={hostname!r})")
            endpoint["cert_sha256"] = pin
        else:
            # 没钉住那一支: 节点无 IPv4, CertName ∈ {"", hostname}。
            if ipv4:
                raise EndpointConfigError(
                    f"期望值文件形态自相矛盾: {p} (region {rid} 未钉证书, 则 ipv4 必须留空; "
                    f"现在 ipv4={ipv4!r})")
            if cert_name not in ("", hostname):
                raise EndpointConfigError(
                    f"期望值文件形态自相矛盾: {p} (region {rid} 的 cert_name={cert_name!r} "
                    f"既不是空也不是 hostname={hostname!r})")
        out.append(endpoint)
    if not out:
        raise EndpointConfigError(f"期望值文件里没有 [[region]] 条目: {p}")
    return tuple(out)


DERP_ENDPOINTS: tuple[dict[str, object], ...] = load_endpoints()
CUSTOM_REGIONS = range(900, 1000)
MAP_TIMEOUT = 5.0
MAP_MAX_BYTES = 1024 * 1024
PROBE_RESULT_MAX_BYTES = 4096
PROBE_STARTUP_SLACK = 1.0


def unique_fields(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate JSON field")
        result[name] = value
    return result


def reject_json_constant(_value):
    raise ValueError("non-finite JSON value")


def read_command_output(argv: list[str], timeout: float, max_bytes: int) -> bytes:
    deadline = time.monotonic() + timeout
    proc = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, start_new_session=True,
    )
    assert proc.stdout is not None
    success = False
    try:
        output = bytearray()
        fd = proc.stdout.fileno()
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                raise TimeoutError("child stdout read timed out")
            part = os.read(fd, min(65536, max_bytes + 1 - len(output)))
            if not part:
                break
            output.extend(part)
            if len(output) > max_bytes:
                raise ValueError("child stdout is oversized")
        rc = proc.wait(timeout=time_left(deadline))
        if rc != 0:
            raise ValueError(f"child exited with status {rc}")
        success = True
        return bytes(output)
    finally:
        proc.stdout.close()
        if not success:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass


def read_effective_map() -> object:
    wrapper = Path.home() / ".local/bin/tailscale"
    if wrapper.exists() or wrapper.is_symlink():
        if not wrapper.is_file() or not os.access(wrapper, os.X_OK):
            raise OSError("Tailscale local wrapper is not executable")
        cli = str(wrapper)
    else:
        cli = shutil.which("/usr/bin/tailscale") or shutil.which("tailscale")
        if cli is None:
            raise FileNotFoundError("Tailscale CLI unavailable")
    output = read_command_output([cli, "debug", "derp-map"], MAP_TIMEOUT, MAP_MAX_BYTES)
    return json.loads(output, object_pairs_hook=unique_fields, parse_constant=reject_json_constant)


def node_matches(node: object, endpoint: dict[str, object]) -> bool:
    if not isinstance(node, dict):
        return False
    pin = endpoint.get("cert_sha256")
    hostname = endpoint["hostname"]
    cert_names = (f"sha256-raw:{pin}",) if pin else ("", hostname)
    derp_port = node.get("DERPPort", 0)
    stun_port = node.get("STUNPort", 0)
    return (
        type(node.get("RegionID")) is int
        and node["RegionID"] == endpoint["region_id"]
        and node.get("HostName") == hostname
        and node.get("IPv4", "") == (hostname if pin else "")
        and node.get("IPv6", "") == ""
        and node.get("CertName", "") in cert_names
        and type(derp_port) is int
        and (derp_port or 443) == endpoint["port"]
        and type(stun_port) is int
        and stun_port in (0, 3478)
        and node.get("STUNOnly", False) is False
        and node.get("InsecureForTests", False) is False
    )


def select_endpoints(effective: object) -> tuple[list[dict[str, object]], list[int], list[int]]:
    if not isinstance(effective, dict) or not isinstance(effective.get("Regions"), dict):
        raise ValueError("DERP map is malformed")
    regions = effective["Regions"]
    if any(
        not isinstance(key, str) or re.fullmatch(r"[1-9][0-9]{0,15}", key) is None or int(key) >= 2**53
        for key in regions
    ):
        raise ValueError("DERP map has invalid region ids")
    expected = {ep["region_id"]: ep for ep in DERP_ENDPOINTS}
    matched = set()
    unsupported = set()
    for key, region in regions.items():
        region_id = int(key)
        if region_id not in CUSTOM_REGIONS:
            continue
        if (
            region_id not in expected or not isinstance(region, dict)
            or type(region.get("RegionID")) is not int or region["RegionID"] != region_id
            or region.get("NoMeasureNoHome", False) is not False
        ):
            unsupported.add(region_id)
            continue
        nodes = region.get("Nodes")
        if not isinstance(nodes, list) or len(nodes) != 1 or not node_matches(nodes[0], expected[region_id]):
            unsupported.add(region_id)
            continue
        matched.add(region_id)
    return [ep for rid, ep in expected.items() if rid in matched], sorted(expected.keys() - matched), sorted(unsupported)


def time_left(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("DERP probe deadline exceeded")
    return remaining


def pinned_cert_days_left(der: bytes, deadline: float) -> float:
    # CERT_NONE 的 getpeercert() 不返回日期。只给本机 OpenSSL 已核验的公开 DER 叶证书。
    dates = subprocess.run(
        ["/usr/bin/openssl", "x509", "-inform", "DER", "-noout", "-dates"],
        input=der, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=time_left(deadline),
    ).stdout.decode("ascii")
    lines = dates.splitlines()
    fields = dict(line.split("=", 1) for line in lines)
    if len(lines) != 2 or fields.keys() != {"notBefore", "notAfter"}:
        raise ValueError("pinned certificate dates unavailable")
    begins, expires = (ssl.cert_time_to_seconds(fields[name]) for name in ("notBefore", "notAfter"))
    now = time.time()
    if not begins <= now <= expires:
        raise ValueError("pinned certificate is outside its validity period")
    return round((expires - now) / 86400, 1)


def probe_http_status(sock: ssl.SSLSocket, host: str, port: int, deadline: float) -> int:
    request = f"GET /derp/probe HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n"
    sock.settimeout(time_left(deadline))
    sock.sendall(request.encode("ascii"))
    line = bytearray()
    while b"\r\n" not in line and len(line) < 1024:
        sock.settimeout(time_left(deadline))
        data = sock.recv(min(256, 1024 - len(line)))
        if not data:
            break
        line.extend(data)
    status_line, ending, _ = line.partition(b"\r\n")
    match = re.fullmatch(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: [^\r\n]*)?", status_line)
    if not ending or match is None:
        raise ValueError("invalid /derp/probe HTTP response")
    return int(match.group(1))


def probe_endpoint(
    host: str,
    port: int = 8443,
    timeout: float = 5.0,
    *,
    cert_sha256: str | None = None,
) -> dict[str, object]:
    """核验 TLS 证书后再发健康请求。钉扎使用整张叶证书及其有效期。"""
    t0 = time.monotonic()
    deadline = t0 + timeout
    phase = "TCP"
    status = None
    days_left = None
    error = None
    try:
        with socket.create_connection((host, port), timeout=time_left(deadline)) as sock:
            phase = "TLS"
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            if cert_sha256:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            else:
                ctx.load_default_certs()
            sock.settimeout(time_left(deadline))
            with ctx.wrap_socket(sock, server_hostname=None if cert_sha256 else host) as tls:
                if cert_sha256:
                    phase = "CERT_PIN"
                    der = tls.getpeercert(binary_form=True)
                    if not der or not hmac.compare_digest(hashlib.sha256(der).hexdigest(), cert_sha256):
                        raise ValueError("pinned certificate digest mismatch")
                    phase = "CERT_TIME"
                    days_left = pinned_cert_days_left(der, deadline)
                else:
                    cert = tls.getpeercert() or {}
                    not_after = cert.get("notAfter")
                    if not_after:
                        days_left = round((ssl.cert_time_to_seconds(not_after) - time.time()) / 86400, 1)
                phase = "HTTP"
                status = probe_http_status(tls, host, port, deadline)
                if status != 200:
                    raise ValueError(f"/derp/probe returned HTTP {status}")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        error = f"{type(exc).__name__}: {exc}"[:200]
    return {
        "ok": error is None,
        "latency_ms": round((time.monotonic() - t0) * 1000, 1),
        "cert_days_left": days_left,
        "error": error,
        "phase": phase,
        "http_status": status,
    }


def probe_region(endpoint: dict[str, object], timeout: float) -> dict[str, object]:
    pin = endpoint.get("cert_sha256")
    kwargs = {"cert_sha256": str(pin)} if pin else {}
    return probe_endpoint(str(endpoint["hostname"]), int(endpoint["port"]), timeout, **kwargs)


# 直连出口判据: 与同仓兄弟 probes.d/derp_tcp.sh 的 FLEET_EGRESS **同一判据**
# (TCP 连国内公共 DNS 的 53 端口 —— 不依赖 DNS 解析, 也不依赖 ICMP)⇒ ⇒ 不另立标准。
EGRESS_PROBE_TARGETS = (("223.5.5.5", 53),)

# 拨测"不适用"时的统一措辞(状态文件与告警文案都用它 ⇒ 一眼能看出不是"中继坏了")。
SKIP_NO_EGRESS = "本机无直连出口 ⇒ 直连拨测不适用(与 probes.d/derp_tcp.sh 的 FLEET_EGRESS 同判据)"


def has_direct_egress(timeout: float = 3.0,
                      targets: tuple[tuple[str, int], ...] = EGRESS_PROBE_TARGETS) -> bool:
    """本机有没有**直连**公网出口。

    为什么必须有它(2026-12-11 实测, 台账 §0.77):
      站点机(中枢 unit-mac-03)走救援代理, **没有直连出口** ⇒ tailscaled 是经代理到
      DERP 的, 尾网照常工作 ⇒ ⇒ 此时「直连 DERP 拨测」在本机**根本测不到 DERP**,
      只会每轮都超时 ⇒ ⇒ 报「DERP 拨测失败」= **假告警**
      (实测中枢 cycle.log 里 derp-sh 与 derp-bj 各 1857 次连续 FAIL, 同一时段尾网与
       中继全部正常 —— 一条假告警连续响了半个多月)。
      ⇒ ⇒ 与同仓兄弟 probes.d/derp_tcp.sh 的约定**同判据**: 本机没有直连出口时,
        直连拨测**不适用** ⇒ ⇒ 不产出"在役中继断了"的结论
        (不是 0, 也不是 1, 是"这条测法在本机不适用")
        ⇒ ⇒ 状态文件里如实记 egress=0 / probe_applicable=false ⇒ 不制造假绿灯。
    """
    for host, port in targets:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def validate_child_probe_result(result: object) -> dict[str, object]:
    if not isinstance(result, dict) or result.keys() != {
        "ok", "latency_ms", "cert_days_left", "error", "phase", "http_status",
    }:
        raise ValueError("invalid isolated probe payload")
    ok = result["ok"]
    latency, days = result["latency_ms"], result["cert_days_left"]
    phase, status = result["phase"], result["http_status"]
    error = result["error"]
    if (
        type(ok) is not bool
        or type(latency) not in (int, float) or not math.isfinite(latency) or latency < 0
        or (days is not None and (type(days) not in (int, float) or not math.isfinite(days)))
        or phase not in ("TCP", "TLS", "CERT_PIN", "CERT_TIME", "HTTP")
        or (status is not None and (type(status) is not int or not 100 <= status <= 599))
        or (ok and (phase != "HTTP" or status != 200 or error is not None))
        or (not ok and (not isinstance(error, str) or not 0 < len(error) <= 200))
    ):
        raise ValueError("invalid isolated probe evidence")
    return result


def run_probe_child(endpoint: dict[str, object], timeout: float) -> dict[str, object]:
    # DNS 解析和多地址连接受整个子进程的限时约束。
    t0 = time.monotonic()
    argv = [
        sys.executable, "-B", str(Path(__file__).resolve()),
        "--probe-region", str(endpoint["region_id"]), "--timeout", str(timeout),
    ]
    try:
        raw = read_command_output(argv, timeout + PROBE_STARTUP_SLACK, PROBE_RESULT_MAX_BYTES)
        result = json.loads(raw, object_pairs_hook=unique_fields, parse_constant=reject_json_constant)
        return validate_child_probe_result(result)
    except (TimeoutError, subprocess.TimeoutExpired):
        phase, error = "DEADLINE", "isolated DERP probe exceeded the time limit"
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError, OverflowError):
        phase, error = "PROBE", "isolated DERP probe failed or returned invalid evidence"
    return {
        "ok": False, "latency_ms": round((time.monotonic() - t0) * 1000, 1),
        "cert_days_left": None, "error": error, "phase": phase, "http_status": None,
    }


def write_result(directory: Path, out: dict[str, object]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    state = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, prefix=".derp_tls.", delete=False)
    tmp = Path(state.name)
    try:
        with state:
            json.dump(out, state, ensure_ascii=False, indent=2)
        tmp.replace(directory / "derp_tls.json")
    finally:
        tmp.unlink(missing_ok=True)


def update_alerts(out: dict, map_host: str, cert_warn_days: float,
                  expected_offline: set[str] | None = None) -> None:
    """告警按**物理 host** 聚合: 同一台机上的多个 region 共用一条告警键。

    为什么必须聚合: 2026-12-09 region 901 切到 derp.fshwjw.top 之后, 900 与 901 是
    **同一台物理中继**, 两个 region 身份落在同一个 host_id 上 ⇒ ⇒ 告警键(host/check)
    会撞车 ⇒ ⇒ 若还"逐端点 resolve", 同一个 host 上后一个 region 的 resolve 会把前一个
    region 的失败清掉 ⇒ ⇒ **失败被静默吞掉**(本仓最忌讳的那种假绿灯)。
    ⇒ ⇒ 口径: 该 host 的**任一** region 失败 ⇒ 告警; 该 host 的**全部** region 通过 ⇒ 才恢复。
    证书告警同理(同一台机只有一张证书 ⇒ 取最小余量判定)。
    """
    results = out["endpoints"]
    if out["map_status"] == "UNAVAILABLE":
        notify.send(map_host, "derp-map", "crit", "无法读取本机生效的 DERP 地图")
    elif out["map_status"] == "DRIFT":
        notify.send(
            map_host, "derp-map", "warn" if results else "crit",
            f"DERP 地图监控缺少在册区域 {out['missing_regions']}，含未支持区域 {out['unsupported_regions']}",
        )
    else:
        notify.resolve(map_host, "derp-map")
    fail_sev = "crit" if out["failed_count"] >= 2 else "warn"
    # 清单里标了 expected_offline 的宿主（属主已知并接受的临时离线）⇒ 按 info 呈现，
    # 与 collect.reach_severity 的口径一致（expected = info），不再按故障 warn/crit。
    offline = set(expected_offline or ())
    by_host: dict[str, list[dict]] = {}
    for item in results:
        by_host.setdefault(str(item["host_id"]), []).append(item)
    for hid, items in by_host.items():
        host_fail_sev = "info" if hid in offline else fail_sev
        # ⚠ "不适用"**不算失败**(2026-12-11 §0.77): 本机没有直连出口时, 拨测压根
        #   测不到中继 ⇒ ⇒ 把它算成失败 = 构造性假阴性 ⇒ ⇒ 这里把它排除在失败集之外,
        #   并把 derp-tls / derp-cert 解掉(它们从未在本机成立过)。
        failed = [item for item in items if not item["ok"] and not item.get("skipped")]
        skipped = [item for item in items if item.get("skipped")]
        if failed:
            detail = "; ".join(
                f"{item['label']} ({item['hostname']}:{int(item['port'])}) 拨测失败: {item['error']}"
                for item in failed
            )
            notify.send(
                hid, "derp-tls", host_fail_sev,
                f"DERP 拨测失败: {detail} (通过 {out['ok_count']}/{out['total']})",
            )
        else:
            notify.resolve(hid, "derp-tls")
        if skipped and not failed:
            # 单独一个键 ⇒ ⇒ 不会把人引到"中继坏了"的方向(info 级: 只进日志, 不进菜单栏)
            notify.send(
                hid, "derp-probe-skip", "info",
                "本机无直连出口 ⇒ 直连 DERP 拨测不适用(中继经代理可达, 尾网正常)",
            )
        elif not skipped:
            # 本机正在正常执行直连探针时，「无直连出口不适用」标记即为假，无论被测中继成败都消解它。
            notify.resolve(hid, "derp-probe-skip")
        days_values = [
            float(item["cert_days_left"]) for item in items if item.get("cert_days_left") is not None
        ]
        if not days_values:
            if skipped and not failed:
                notify.resolve(hid, "derp-cert")
            continue
        days = min(days_values)
        if days < cert_warn_days:
            labels = ", ".join(str(item["label"]) for item in items)
            notify.send(hid, "derp-cert", "info" if hid in offline else "warn",
                        f"{labels} ({items[0]['hostname']}) 证书将在 {days:.1f} 天后过期")
        else:
            notify.resolve(hid, "derp-cert")


def run(
    *,
    notify_on: bool = False,
    probe_fn: Callable[..., dict[str, object]] | None = None,
    state_dir: Path | None = None,
    cert_warn_days: float = 14.0,
    timeout: float = 5.0,
    retries: int = 0,
    retry_pause: float = 0.3,
    sleep_fn: Callable[[float], None] = time.sleep,
    map_reader: Callable[[], object] = read_effective_map,
    map_alert_host: str | None = None,
    egress_fn: Callable[[], bool] | None = None,
) -> dict[str, object]:
    """筛出地图中可证明一致的端点，保留未确认端点的既有告警状态。"""
    try:
        endpoints, missing_regions, unsupported_regions = select_endpoints(map_reader())
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        endpoints, missing_regions, unsupported_regions = [], [], []
        map_status = "UNAVAILABLE"
    else:
        map_status = "DRIFT" if missing_regions or unsupported_regions else "OK"
    results = []
    # ⚠ 同一个**物理端点**只拨测一次, 结果回填到它的每个 region。
    #   为什么: 2026-12-09 起 900 与 901 是同一台中继 ⇒ ⇒ 原来每轮打两次 TLS 握手 +
    #   两次 /derp/probe(白花一倍开销)⇒ ⇒ 而且两次结果可能不一致, 于是"同一台机
    #   一个 region 坏、另一个好"的假象会出现 ⇒ ⇒ 按 (hostname, port, pin) 去重。
    #   ⚠ 注意: endpoints 里仍然是**按 region** 记的(状态文件要能看出哪个 region 由哪台
    #   中继承载)⇒ ⇒ ok_count/total 仍是"按 region 计"(两个 region 共用一台机时,
    #   那台机挂 ⇒ 0/2)⇒ ⇒ 告警文案说的是"几个 region 通了", 不是"探了几次"。
    #
    # ⚠⚠ 2026-12-11(台账 §0.77): 本机**没有直连出口**时(站点机走救援代理)⇒ ⇒
    #   直连拨测在本机**测不到 DERP**(它只测得到"我连不出去")⇒ ⇒ 那样报"拨测失败"
    #   是**构造性假阴性**(实测中枢 1857 次连续 FAIL)⇒ ⇒ 此时判为"这条测法在本机
    #   不适用"⇒ ⇒ 不产出失败结论、不点亮失败告警, 状态文件如实记 egress=0。
    egress = bool(egress_fn()) if egress_fn is not None else has_direct_egress()
    probed: dict[tuple[str, int, str | None], dict] = {}
    if not egress:
        results = [{**endpoint, "ok": False, "skipped": True, "latency_ms": 0.0,
                    "cert_days_left": None, "error": SKIP_NO_EGRESS, "phase": "SKIP",
                    "http_status": None} for endpoint in endpoints]
    else:
        for endpoint in endpoints:
            pin = endpoint.get("cert_sha256")
            key = (str(endpoint["hostname"]), int(endpoint["port"]),
                   str(pin) if pin else None)
            if key not in probed:
                def _once(ep: dict[str, object] = endpoint, p: str | None = str(pin) if pin else None) -> dict[str, object]:
                    if probe_fn is None:
                        return run_probe_child(ep, timeout)
                    kwargs = {"cert_sha256": p} if p else {}
                    return probe_fn(str(ep["hostname"]), int(ep["port"]), timeout, **kwargs)

                attempt = _once()
                # 跨境链路偶发瞬时重传会让单次 5s 预算超时；首次失败原地短停后重试，重试仍失败才判失败。
                n_retry = 0
                while not attempt["ok"] and n_retry < max(0, retries):
                    n_retry += 1
                    if retry_pause > 0:
                        sleep_fn(retry_pause)
                    attempt = _once()
                probed[key] = attempt
            results.append({**endpoint, **probed[key]})
    total = len(results)
    skipped_count = sum(bool(item.get("skipped")) for item in results)
    ok_count = sum(bool(item["ok"]) for item in results)
    out = {
        "ts": time.time(),
        "ok_count": ok_count,
        "failed_count": total - ok_count - skipped_count,
        "skipped_count": skipped_count,
        "total": total,
        "probe_count": len(probed),
        "egress": 1 if egress else 0,
        "probe_applicable": bool(egress),
        "endpoints": results,
        "map_status": map_status,
        "missing_regions": missing_regions,
        "unsupported_regions": unsupported_regions,
    }
    write_result(state_dir if state_dir is not None else default_state_dir(), out)
    if notify_on:
        try:
            offline_ids = {str(h["id"]) for h in load_inventory() if h.get("expected_offline")}
        except Exception:  # noqa: BLE001 清单读不到时不改变既有告警口径
            offline_ids = set()
        update_alerts(out, map_alert_host or local_host_id() or socket.gethostname().split(".")[0], cert_warn_days,
                      expected_offline=offline_ids)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--notify", action="store_true", help="将失败/恢复结果同步到 fleet-ops 告警引擎")
    ap.add_argument("--json", action="store_true", help="输出 JSON 格式结果")
    ap.add_argument("--timeout", type=float, default=5.0, help="单端点探测超时秒数（默认 5.0）")
    ap.add_argument("--retries", type=int, default=1, help="首次失败后的重试次数（默认 1，设 0 关闭重试）")
    # 子进程探测入口必须随唯一端点真源扩展，不能把新增 region 锁死在旧编号上。
    ap.add_argument("--probe-region", type=int,
                    choices=tuple(int(ep["region_id"]) for ep in DERP_ENDPOINTS),
                    help=argparse.SUPPRESS)
    args = ap.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        ap.error("--timeout 必须为有限正数")
    if not 0 <= args.retries <= 5:
        ap.error("--retries 必须在 0..5 之间")
    if args.probe_region is not None:
        endpoint = next(ep for ep in DERP_ENDPOINTS if ep["region_id"] == args.probe_region)
        print(json.dumps(probe_region(endpoint, args.timeout), ensure_ascii=False, allow_nan=False))
        return 0

    out = run(notify_on=args.notify, timeout=args.timeout, retries=args.retries)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"DERP 探测完成，地图 {out['map_status']}，可用 {out['ok_count']}/{out['total']}")
        for item in out["endpoints"]:
            if item["ok"]:
                days = item["cert_days_left"]
                cert_desc = f"证书余 {days} 天" if days is not None else "证书余期未知"
                print(f"[OK] {item['label']} ({item['hostname']}:{item['port']}) {item['latency_ms']}ms {cert_desc}")
            elif item.get("skipped"):
                # ⚠ 措辞必须跟上: 「不适用」**不是**失败 ⇒ ⇒ 日志里写 [SKIP],
                #   不许写 [FAIL] —— 否则读日志的人还是会以为中继坏了(白噪声的源头)。
                print(f"[SKIP] {item['label']} ({item['hostname']}:{item['port']}) {item['error']}")
            else:
                print(f"[FAIL] {item['label']} ({item['hostname']}:{item['port']}) {item['latency_ms']}ms {item['error']}")
    return {"OK": 0, "UNAVAILABLE": 2, "DRIFT": 3}[out["map_status"]]


if __name__ == "__main__":
    sys.exit(main())
