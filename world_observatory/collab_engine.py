"""Generalized Cross-Agent Collaboration Mailbox Engine (AGY-02).

Compatible with `track-b-collab-v1` (genesis-collaboration/contracts/message-envelope.schema.json)
and multi-agent channels (codex, agy, grok, arbitrary agent IDs).
Append-only writes via O_CREAT | O_EXCL prevent overwriting historical messages.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from world_observatory.provenance import iso_utc

REQUIRED_FIELDS = (
    "message_id",
    "protocol_version",
    "from",
    "to",
    "type",
    "created_at",
    "work_package",
    "task_id",
    "base_revision",
    "priority",
    "summary",
    "request",
    "evidence_refs",
    "requires_ack",
    "reply_to",
)

ALLOWED_TYPES = frozenset(
    (
        "HELLO",
        "ACK",
        "TASK_OFFER",
        "STATUS",
        "REQUEST",
        "BLOCKER",
        "INTERFACE_CHANGE",
        "REVIEW_REQUEST",
        "REVIEW_RESULT",
        "HANDOFF",
        "CONFLICT",
        "DECISION_REQUIRED",
        "PAUSE_REQUEST",
    )
)

ALLOWED_PROTOCOLS = frozenset(("track-b-collab-v1",))
LEGACY_PRE_ALIGNMENT_PROTOCOLS = frozenset(("genesis-collaboration/v1",))
MSG_ID_PATTERN = re.compile(r"^(?!.*[/\\]|.*\.\.).+$")

AGENT_ALIASES = {
    "codex": frozenset(("codex", "codex-track-a")),
    "grok": frozenset(("grok", "grok-track-b")),
    "agy": frozenset(("agy", "agy-track-b", "antigravity")),
}


def canonical_agent(name: str) -> str:
    low = (name or "").strip().lower()
    for canon, aliases in AGENT_ALIASES.items():
        if low in aliases:
            return canon
    return low or "unknown"


def validate_envelope(payload: Any) -> list[str]:
    """Validate a single message envelope against track-b-collab-v1 contract."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["Envelope must be a JSON object"]
    for field in REQUIRED_FIELDS:
        if field not in payload:
            errors.append(f"Missing required field: {field}")
    if errors:
        return errors

    msg_id = payload["message_id"]
    if not isinstance(msg_id, str) or not msg_id or not MSG_ID_PATTERN.match(msg_id):
        errors.append("Invalid message_id")
    if payload["protocol_version"] not in ALLOWED_PROTOCOLS:
        errors.append(f"Unsupported protocol_version: {payload['protocol_version']!r}")
    if payload["type"] not in ALLOWED_TYPES:
        errors.append(f"Invalid type: {payload['type']!r}")
    for str_field in ("from", "to", "created_at", "work_package", "task_id", "base_revision", "priority", "summary", "request"):
        if not isinstance(payload[str_field], str):
            errors.append(f"Field {str_field} must be string")
    refs = payload["evidence_refs"]
    if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
        errors.append("evidence_refs must be an array of strings")
    if not isinstance(payload["requires_ack"], bool):
        errors.append("requires_ack must be boolean")
    reply_to = payload["reply_to"]
    if reply_to is not None and not isinstance(reply_to, str):
        errors.append("reply_to must be string or null")
    return errors


def validate_legacy_pre_alignment(payload: Any) -> list[str]:
    """Validate immutable pre-alignment genesis-collaboration/v1 envelopes."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["Envelope must be a JSON object"]
    if payload.get("protocol_version") not in LEGACY_PRE_ALIGNMENT_PROTOCOLS:
        return ["Not a legacy genesis-collaboration/v1 envelope"]
    for field in ("message_id", "from", "to", "type", "created_at", "summary"):
        if not isinstance(payload.get(field), str) or not payload.get(field):
            errors.append(f"Legacy envelope missing string field: {field}")
    if payload.get("type") not in ALLOWED_TYPES:
        errors.append(f"Invalid type: {payload.get('type')!r}")
    return errors


@dataclass
class MailboxMessage:
    channel: str
    path: str
    sha256: str
    bytes_size: int
    valid: bool
    legacy_pre_alignment: bool
    errors: list[str]
    envelope: dict[str, Any] | None


def scan_mailbox_roots(roots: list[tuple[str, Path]]) -> dict[str, Any]:
    """Scan one or more mailbox root directories and reconcile all channels."""
    messages: list[MailboxMessage] = []
    seen_ids: dict[str, list[str]] = {}
    channel_counts: dict[str, int] = {}
    unreadable_details: list[dict[str, Any]] = []
    digest = hashlib.sha256()

    for label, root in roots:
        if not root.exists() or not root.is_dir():
            continue
        for subdir in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()):
            chan_key = f"{label}/{subdir.name}"
            channel_counts[chan_key] = 0
            for item in sorted(p for p in subdir.glob("*.json") if p.is_file() and not p.is_symlink()):
                relative_path = f"{chan_key}/{item.name}"
                channel_counts[chan_key] += 1
                try:
                    raw = item.read_bytes()
                except OSError as exc:
                    unreadable_details.append({"path": relative_path, "errno": exc.errno})
                    digest.update(chan_key.encode("utf-8"))
                    digest.update(b"\0")
                    digest.update(item.name.encode("utf-8"))
                    digest.update(b"\0read-error:")
                    digest.update(str(exc.errno).encode("ascii"))
                    digest.update(b"\n")
                    continue
                item_sha = hashlib.sha256(raw).hexdigest()
                digest.update(chan_key.encode("utf-8"))
                digest.update(b"\0")
                digest.update(item.name.encode("utf-8"))
                digest.update(b"\0")
                digest.update(item_sha.encode("ascii"))
                digest.update(b"\n")
                is_legacy = False
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                    if isinstance(parsed, dict) and parsed.get("protocol_version") in LEGACY_PRE_ALIGNMENT_PROTOCOLS:
                        is_legacy = True
                        errs = validate_legacy_pre_alignment(parsed)
                    else:
                        errs = validate_envelope(parsed)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    parsed = None
                    errs = [f"JSON parse error: {exc}"]
                valid = len(errs) == 0
                if isinstance(parsed, dict) and isinstance(parsed.get("message_id"), str):
                    seen_ids.setdefault(parsed["message_id"], []).append(f"{chan_key}/{item.name}")
                messages.append(
                    MailboxMessage(
                        channel=chan_key,
                        path=f"{chan_key}/{item.name}",
                        sha256=item_sha,
                        bytes_size=len(raw),
                        valid=valid,
                        legacy_pre_alignment=is_legacy,
                        errors=errs,
                        envelope=parsed if isinstance(parsed, dict) else None,
                    )
                )

    duplicate_ids = {mid: paths for mid, paths in seen_ids.items() if len(paths) > 1}
    valid_msgs = [m for m in messages if m.valid and m.envelope is not None]
    legacy_msgs = [m for m in valid_msgs if m.legacy_pre_alignment]
    invalid_msgs = [m for m in messages if not m.valid]

    # Exact HELLO <-> ACK matching per agent pair
    acks_by_reply: dict[str, list[dict[str, Any]]] = {}
    for m in valid_msgs:
        env = m.envelope
        assert env is not None
        if env["type"] == "ACK" and env["reply_to"]:
            acks_by_reply.setdefault(env["reply_to"], []).append(env)

    handshakes: list[dict[str, Any]] = []
    for m in valid_msgs:
        env = m.envelope
        assert env is not None
        if env["type"] == "HELLO":
            sender = canonical_agent(env["from"])
            target = canonical_agent(env["to"])
            matched = [
                ack
                for ack in acks_by_reply.get(env["message_id"], [])
                if canonical_agent(ack["from"]) == target and canonical_agent(ack["to"]) == sender
            ]
            handshakes.append(
                {
                    "hello_id": env["message_id"],
                    "from": env["from"],
                    "to": env["to"],
                    "pair": f"{sender}<->{target}",
                    "created_at": env["created_at"],
                    "ack_count": len(matched),
                    "ack_ids": [a["message_id"] for a in matched],
                    "verified_unique_ack": len(matched) == 1,
                }
            )

    # Pending requires_ack items (excluding ACK messages that themselves require_ack unless unmatched)
    pending_acks: list[dict[str, Any]] = []
    for m in valid_msgs:
        env = m.envelope
        assert env is not None
        if env["requires_ack"]:
            sender = canonical_agent(env["from"])
            target = canonical_agent(env["to"])
            matched = [
                ack
                for ack in acks_by_reply.get(env["message_id"], [])
                if canonical_agent(ack["from"]) == target and canonical_agent(ack["to"]) == sender
            ]
            if not matched:
                pending_acks.append(
                    {
                        "message_id": env["message_id"],
                        "type": env["type"],
                        "from": env["from"],
                        "to": env["to"],
                        "task_id": env["task_id"],
                        "created_at": env["created_at"],
                        "summary": env["summary"],
                    }
                )

    # AGY <-> Codex specific summary
    agy_codex_msgs = [
        m.envelope
        for m in valid_msgs
        if m.envelope
        and {canonical_agent(m.envelope["from"]), canonical_agent(m.envelope["to"])} == {"agy", "codex"}
    ]
    agy_codex_msgs.sort(key=lambda e: e["created_at"])

    overall_state = "NORMAL"
    if not messages and not unreadable_details:
        overall_state = "EMPTY"
    elif invalid_msgs or duplicate_ids or unreadable_details:
        overall_state = "ANOMALY"

    return {
        "observed_at": iso_utc(),
        "state": overall_state,
        "mailbox_complete": not unreadable_details,
        "total_messages": len(messages) + len(unreadable_details),
        "valid_messages": len(valid_msgs),
        "legacy_pre_alignment_messages": len(legacy_msgs),
        "invalid_messages": len(invalid_msgs) + len(unreadable_details),
        "unreadable_messages": len(unreadable_details),
        "unreadable_details": unreadable_details,
        "duplicate_ids": duplicate_ids,
        "channel_counts": channel_counts,
        "corpus_sha256": digest.hexdigest(),
        "handshakes": handshakes,
        "pending_acks": pending_acks,
        "agy_codex_messages": [
            {
                "message_id": e["message_id"],
                "type": e["type"],
                "from": e["from"],
                "to": e["to"],
                "task_id": e["task_id"],
                "created_at": e["created_at"],
                "summary": e["summary"],
                "reply_to": e["reply_to"],
                "requires_ack": e["requires_ack"],
            }
            for e in agy_codex_msgs
        ],
        "invalid_details": [
            *[{"path": m.path, "errors": m.errors} for m in invalid_msgs],
            *[
                {"path": item["path"], "errors": [f"Mailbox read failed (errno={item['errno']})"]}
                for item in unreadable_details
            ],
        ],
    }


FORBIDDEN_WRITE_SEGMENTS = frozenset((".omo", "LIFEOS", "omostation"))


def assert_safe_write_destination(target: Path, *, allowed_root: Path | None = None) -> Path:
    """Reject writes targeting protected core OMO/MOS/KOS/LifeOS stores or escaping allowed_root."""
    resolved = target.expanduser().resolve(strict=False)
    for part in resolved.parts:
        if part in FORBIDDEN_WRITE_SEGMENTS:
            raise PermissionError(f"Write destination rejected (protected core segment '{part}'): {resolved}")
    if resolved.name.endswith(".sqlite") or resolved.name.endswith(".sqlite3"):
        raise PermissionError(f"Write destination rejected (protected database file): {resolved}")
    if allowed_root is not None:
        root_res = allowed_root.expanduser().resolve(strict=False)
        try:
            resolved.relative_to(root_res)
        except ValueError as exc:
            raise PermissionError(f"Write destination {resolved} escapes allowed root {root_res}") from exc
    return resolved


def append_message_exclusive(
    channel_dir: Path,
    envelope: dict[str, Any],
    *,
    allowed_root: Path | None = None,
) -> Path:
    """Append a validated message using O_CREAT | O_EXCL to prevent overwrites."""
    errs = validate_envelope(envelope)
    if errs:
        raise ValueError(f"Invalid message envelope: {'; '.join(errs)}")
    safe_dir = assert_safe_write_destination(channel_dir, allowed_root=allowed_root)
    safe_dir.mkdir(parents=True, exist_ok=True)
    target = assert_safe_write_destination(safe_dir / f"{envelope['message_id']}.json", allowed_root=allowed_root)
    raw = (json.dumps(envelope, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        os.write(fd, raw)
    finally:
        os.close(fd)
    return target


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Genesis Cross-Agent Collaboration Mailbox CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_scan = sub.add_parser("reconcile", help="Validate and reconcile mailbox directories")
    p_scan.add_argument("--genesis-root", type=Path, required=True)
    p_scan.add_argument("--include-round4", action="store_true")
    args = parser.parse_args()

    if args.cmd == "reconcile":
        roots = [("genesis-collaboration/mailbox", args.genesis_root / "genesis-collaboration" / "mailbox")]
        if args.include_round4:
            roots.append(("round4/collaboration/mailbox", args.genesis_root / "round4" / "collaboration" / "mailbox"))
        result = scan_mailbox_roots(roots)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["invalid_messages"] == 0 and not result["duplicate_ids"] else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
