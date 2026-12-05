#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""Accept infra-ops-01 service events into the system fleet cycle's local alert state."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import selectors
import stat
import subprocess
import sys
import time
import types
from pathlib import Path

from fleetlib import INVENTORY, load_toml, local_config_dir, state_dir

HUB = "control-01"
M4_HUB = "unit-mac-03"
CHECKPOINT_DIR = "service-incidents-accepted"
PROTOCOL_SHA = "de435baf2195108980c6a7592d4bc380fabf49c889d21ed9126a73fe449741f6"
READER_HOST = "ops@100.111.221.105"
ROUTES = {"dns": {"udp", "tcp", "address"}, "https-summary": {"https", "tls_expiry", "address"}}
SOURCE_FIELDS = {"seq", "sha256", "host", "check"}
LISTENER_ALERT_CHECK = "svc:listener-registration"
RESPIRE_CURSOR_CHECK = "svc:respire-readiness"
SERVICE_CHECK = re.compile(r"svc:(?:feed-source|listener-registration|respire-readiness|[a-z0-9][a-z0-9-]{0,79}:[a-z_]{1,24})")
ACKNOWLEDGED = {"OPEN": {"sent", "silenced", "cooldown", "duplicate"},
                "RESOLVE": {"resolved", "no_change", "duplicate"}}


class IngressError(Exception):
    pass


def _owned_file(path: Path, modes: tuple[int, ...], limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) not in modes):
            raise IngressError("UNSAFE_INPUT")
        raw = file.read(limit + 1)
    if not raw or len(raw) > limit:
        raise IngressError("INVALID_INPUT_SIZE")
    return raw


def _private_dir(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise IngressError("UNSAFE_DIRECTORY")


def _reader_config(path: Path) -> tuple[Path, str]:
    def single_keys(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("duplicate JSON key")
        return value

    config = json.loads(_owned_file(path, (0o600,), 4096), object_pairs_hook=single_keys)
    if (not isinstance(config, dict) or type(config.get("schema")) is not int
            or not isinstance(config.get("reader_dir"), str)):
        raise IngressError("INVALID_CONFIG")
    if config["schema"] == 1 and config.keys() == {"schema", "reader_dir"}:
        collector = HUB
    elif (config["schema"] == 2 and config.keys() == {"schema", "reader_dir", "collector"}
          and config["collector"] == M4_HUB):
        collector = M4_HUB
    else:
        raise IngressError("INVALID_CONFIG")
    path = Path(config["reader_dir"])
    if not path.is_absolute() or ".." in path.parts:
        raise IngressError("INVALID_CONFIG")
    _private_dir(path)
    return path, collector


def _config(path: Path) -> Path:
    path, _ = _reader_config(path)
    return path


def _load_protocol(reader: Path):
    path = reader / "incident_feed_consumer.py"
    source = _owned_file(path, (0o600, 0o700), 32_768)
    if hashlib.sha256(source).hexdigest() != PROTOCOL_SHA:
        raise IngressError("PROTOCOL_CHECKSUM_MISMATCH")
    protocol = types.ModuleType("fleet_service_feed_protocol")
    exec(compile(source, str(path), "exec"), protocol.__dict__)
    return protocol


def _verify_hub(config: Path) -> Path:
    base = local_config_dir()
    if config != base / "service-incidents.json":
        raise IngressError("NOT_ENABLED")
    reader, collector = _reader_config(config)
    if any(_owned_file(base / name, (0o600, 0o644), 128).strip() != collector.encode()
           for name in ("host", "hub")):
        raise IngressError("NOT_OFFICIAL_HUB")
    return reader


def _ssh_feed(reader: Path, size_limit: int) -> io.BytesIO:
    key, known_hosts = reader / "reader", reader / "known_hosts"
    for path in (key, known_hosts):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise IngressError("UNSAFE_READER")
    argv = [
        "/usr/bin/ssh", "-F", "/dev/null", "-nT", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UpdateHostKeys=no",
        "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", "IdentityAgent=none",
        "-o", "IdentitiesOnly=yes", "-o", "ControlPath=none", "-o", "ConnectTimeout=5",
        "-i", str(key), READER_HOST, "fleet-service-incidents-feed",
    ]
    deadline = time.monotonic() + 12
    data = bytearray()
    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                if not selector.select(max(0, deadline - time.monotonic())):
                    raise IngressError("TRANSPORT_TIMEOUT")
                chunk = os.read(process.stdout.fileno(), min(8192, size_limit - len(data) + 1))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > size_limit:
                    raise IngressError("FEED_SIZE_INVALID")
        if process.wait(timeout=max(0, deadline - time.monotonic())) != 0:
            raise IngressError("FEED_UNAVAILABLE")
    except subprocess.TimeoutExpired as error:
        raise IngressError("TRANSPORT_TIMEOUT") from error
    finally:
        process.stdout.close()
        if process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass
    return io.BytesIO(data)


def _checkpoint(protocol, directory_fd: int) -> dict | None:
    try:
        fd = os.open(protocol.CHECKPOINT, os.O_RDONLY | protocol.PRIVATE_FILE_FLAGS, dir_fd=directory_fd)
    except FileNotFoundError:
        return None
    try:
        with os.fdopen(fd, "rb") as file:
            protocol.validate_private_file(file.fileno())
            previous = protocol.parse_json(file, protocol.MAX_CHECKPOINT_BYTES)
    except (OSError, ValueError, RecursionError) as error:
        raise protocol.Rejected("INVALID_CHECKPOINT") from error
    if (not protocol.valid_envelope(previous, protocol.CHECKPOINT_KEYS | {"pending"})
            or previous["mode"] != "accepted" or not protocol.sequence(previous["last_seq"])
            or not protocol.timestamp(previous["ledger_updated_at"])):
        raise protocol.Rejected("INVALID_CHECKPOINT")
    last, anchor, pending = previous["last_seq"], previous["last_event_sha256"], previous["pending"]
    if (last == 0 and anchor is not None) or (last > 0 and not protocol.matches(protocol.DIGEST, anchor)):
        raise protocol.Rejected("INVALID_CHECKPOINT")
    if pending is not None and (
        not isinstance(pending, dict) or pending.keys() != SOURCE_FIELDS
        or not protocol.sequence(pending["seq"], 1) or pending["seq"] != last + 1
        or not protocol.matches(protocol.DIGEST, pending["sha256"])
        or not protocol.matches(protocol.ENDPOINT, pending["host"])
        or not protocol.matches(SERVICE_CHECK, pending["check"])
        or (pending["check"] == LISTENER_ALERT_CHECK and pending["host"] not in protocol.LISTENER_HOSTS)
        or (pending["check"] == RESPIRE_CURSOR_CHECK and pending["host"] != protocol.RESPIRE_HOST)
    ):
        raise protocol.Rejected("INVALID_CHECKPOINT")
    return previous


def _target(protocol, inventory: dict, event: dict) -> tuple[str, str]:
    if event["kind"] == "SOURCE":
        host, check = protocol.PRODUCER, "svc:feed-source"
    elif event["check"] == protocol.RESPIRE_CHECK:
        host, check = event["endpoint"], RESPIRE_CURSOR_CHECK
        if host != protocol.RESPIRE_HOST:
            raise protocol.Rejected("UNKNOWN_ENDPOINT")
    elif event["check"] == protocol.LISTENER_CHECK:
        host, check = event["endpoint"], LISTENER_ALERT_CHECK
        if host not in protocol.LISTENER_HOSTS:
            raise protocol.Rejected("UNKNOWN_ENDPOINT")
    else:
        name = event["endpoint"]
        matching = [ep for ep in inventory.get("endpoint", []) if ep.get("id") == name]
        if len(matching) != 1 or matching[0].get("status") not in ("active", "retired"):
            raise protocol.Rejected("UNKNOWN_ENDPOINT")
        endpoint = matching[0]
        if event["reason"] == protocol.RETIRED_REASON and endpoint["status"] != "retired":
            raise protocol.Rejected("ENDPOINT_NOT_RETIRED")
        if event["check"] not in ROUTES.get(endpoint.get("health", {}).get("type"), ()):
            raise protocol.Rejected("CHECK_NOT_REGISTERED")
        host = endpoint.get("host")
        check = f"svc:{name}:{event['check']}"
    matching = [node for node in inventory["host"] if node.get("id") == host]
    if (len(matching) != 1 or matching[0].get("status") != "active"
            or not protocol.matches(protocol.ENDPOINT, host)):
        raise protocol.Rejected("INACTIVE_HOST")
    return host, check


def accept_feed(protocol, handle, directory: Path, inventory: dict, apply_event, now: float) -> dict:
    feed = protocol.read_feed(handle, now)
    with protocol.open_state(directory) as directory_fd:
        previous = _checkpoint(protocol, directory_fd)
        status, complete, count = protocol.advance(feed, previous)
        unseen = feed["events"][-count:] if count else []
        targets = [_target(protocol, inventory, event) for event in unseen]
        checkpoint = previous or {
            **complete, "mode": "accepted", "last_seq": 0, "last_event_sha256": None, "pending": None,
        }
        if checkpoint["pending"] is not None and not unseen:
            raise protocol.Rejected("WATERMARK_REGRESSION")
        for event, (host, check) in zip(unseen, targets):
            digest = protocol.event_digest(event)
            pending = {"seq": event["seq"], "sha256": digest, "host": host, "check": check}
            if checkpoint["pending"] is None:
                checkpoint = {**checkpoint, "pending": pending}
                protocol.write_checkpoint(directory_fd, checkpoint)
            elif checkpoint["pending"] != pending:
                raise protocol.Rejected("PENDING_CHANGED")
            # Respire notifications are owned by the M4 readiness sampler.
            if check != RESPIRE_CURSOR_CHECK:
                event_id = f"{protocol.PRODUCER}:{feed['stream_id']}:{event['seq']}"
                try:
                    reason = event["reason"]
                    message = "服务已退役" if reason == protocol.RETIRED_REASON else f"服务检查 {reason}"
                    answer = apply_event(host, check, event["action"], message, event_id, now=now)
                    if answer.get("action") not in ACKNOWLEDGED[event["action"]]:
                        raise ValueError("event was not accepted")
                except (OSError, ValueError, TypeError, AttributeError) as error:
                    raise protocol.Rejected("APPLY_FAILED") from error
            checkpoint = {**checkpoint, "last_seq": event["seq"], "last_event_sha256": digest,
                          "ledger_updated_at": feed["updated_at"], "pending": None}
            protocol.write_checkpoint(directory_fd, checkpoint)
        if previous is None and not unseen:
            protocol.write_checkpoint(directory_fd, checkpoint)
        return {"status": status, "mode": "accepted", "last_seq": checkpoint["last_seq"], "accepted": count}


def _isolated_state(base: Path) -> None:
    production = (Path.home() / ".local/state/fleet-ops").resolve()
    if (not os.environ.get("FLEET_OPS_STATE") or base.resolve().is_relative_to(production)
            or production.is_relative_to(base.resolve())):
        raise IngressError("STDIN_REQUIRES_ISOLATED_STATE")
    _private_dir(base)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--stdin", action="store_true", help="Consume a fixture using an isolated FLEET_OPS_STATE")
    args = parser.parse_args()
    os.umask(0o077)
    protocol = None
    try:
        base = state_dir()
        if args.stdin:
            _isolated_state(base)
            reader = _config(args.config)
        else:
            reader = _verify_hub(args.config)
        protocol = _load_protocol(reader)
        handle = sys.stdin.buffer if args.stdin else _ssh_feed(reader, protocol.MAX_FEED_BYTES)
        directory = base / CHECKPOINT_DIR
        directory.mkdir(mode=0o700, exist_ok=True)
        from notify import apply_service_event
        report = accept_feed(protocol, handle, directory, load_toml(INVENTORY), apply_service_event, time.time())
    except IngressError as error:
        print(json.dumps({"status": str(error), "mode": "accepted"}), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, ImportError, RecursionError) as error:
        print(json.dumps({"status": "INGRESS_FAILURE", "mode": "accepted",
                          "error": type(error).__name__}), file=sys.stderr)
        return 1
    except Exception as error:
        if protocol is None or not isinstance(error, protocol.Rejected):
            raise
        print(json.dumps({"status": error.status, "mode": "accepted"}), file=sys.stderr)
        return 75 if error.status == "CHECKPOINT_BUSY" else 1
    print(json.dumps(report, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
