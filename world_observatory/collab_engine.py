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
        # 2026-12-10（main 侧 25cfd20 移植）：实测协作者已在用但白名单未登记的类型 ⇒ 补登。
        "REPORT",
        "FINDING",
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


def canonical_agent(name: object) -> str:
    # 历史消息里 from/to 可能是 list 或 None（实测 "Field to must be string: 3"）。
    # 这类形态归入 legacy 后仍会流经此处，必须容错而不是抛异常。
    if isinstance(name, (list, tuple)):
        name = ",".join(str(x) for x in name)
    if not isinstance(name, str):
        name = ""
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


# macOS/iCloud 云同步占位符标志（main 侧 8d6fed1 移植）: 文件内容未落地到本地, 读取会阻塞。
# 观察台是只读前台, 绝不能因单个未同步文件而整体挂起 ⇒ 扫描阶段直接跳过并记录。
SF_DATALESS = 0x40000000

# 协议对齐前的历史消息形态（main 侧 25cfd20 移植）：2026-12-10 之前写入的协作消息，
# 其协议比当前校验更宽松（缺后加必填字段、字段类型宽松、旧 protocol_version）。
# 这类是真实的协作历史，不应被判为"坏数据"；归入 legacy 以便与真正的结构错误区分。
HISTORICAL_SHAPE_CUTOFF = "2026-12-10"  # 本日之前的消息按历史形态处理；当日起必须严格合规
HISTORICAL_SHAPE_PREFIXES = (
    "Missing required field:",
    "Unsupported protocol_version:",
    "Field base_revision must be string",
    "Field to must be string",
    "Field from must be string",
    "reply_to must be string or null",
)


def is_historical_shape(errors: list[str], parsed: object) -> bool:
    """判断一组校验错误是否属于"协议演进前的历史形态"（而非结构性坏数据）。"""
    if not errors or not isinstance(parsed, dict):
        return False
    created = str(parsed.get("created_at") or "")
    if not created or created >= HISTORICAL_SHAPE_CUTOFF:
        # 无时间戳或对齐日及以后的消息不享受历史豁免——必须符合当前协议。
        return False
    return all(any(e.startswith(p) for p in HISTORICAL_SHAPE_PREFIXES) for e in errors)


# 文件同步工具（Finder / iCloud / Orca 等）会在冲突时生成 "name 2.ext" 副本，
# 内容与正本完全相同（实测 2026-12-10：mailbox 内 2 组、仓内共 40 个）。
# 这类副本会让 mailbox 出现"重复 message_id"假阳性 ⇒ 仅当去掉 " N" 后存在同名正本时跳过。
_SYNC_DUP_SUFFIX = re.compile(r"^(?P<base>.+) (?P<num>\d+)$")


def is_sync_duplicate(path: Path) -> bool:
    """判断是否为文件同步工具产生的重名副本（存在同名正本时才判定）。"""
    match = _SYNC_DUP_SUFFIX.match(path.stem)
    if not match:
        return False
    return path.with_name(f"{match.group('base')}{path.suffix}").exists()


def is_dataless(path: Path) -> bool:
    """判断路径是否为云同步占位文件(dataless), 该类文件读取会阻塞。

    使用 getattr 探测 `st_flags`（macOS 独有字段；Linux 上 os.stat_result 没有该属性，
    直接取会抛 AttributeError 而 except OSError 抓不到）。非 macOS 上 flags=0 ⇒ 判否。
    """
    try:
        flags = getattr(os.stat(path), "st_flags", 0)
        return bool(flags & SF_DATALESS)
    except OSError:
        return False


def scan_mailbox_roots(roots: list[tuple[str, Path]]) -> dict[str, Any]:
    """Scan one or more mailbox root directories and reconcile all channels."""
    messages: list[MailboxMessage] = []
    seen_ids: dict[str, list[str]] = {}
    channel_counts: dict[str, int] = {}
    unreadable_details: list[dict[str, Any]] = []
    skipped_dataless: list[str] = []
    skipped_sync_dup: list[str] = []
    digest = hashlib.sha256()

    for label, root in roots:
        if not root.exists() or not root.is_dir():
            continue
        for subdir in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()):
            chan_key = f"{label}/{subdir.name}"
            channel_counts[chan_key] = 0
            for item in sorted(p for p in subdir.glob("*.json") if p.is_file() and not p.is_symlink()):
                relative_path = f"{chan_key}/{item.name}"
                # 同步工具产生的重名副本（"name 2.json"）内容与正本相同 ⇒ 跳过，避免重复 ID 假阳性。
                if is_sync_duplicate(item):
                    skipped_sync_dup.append(relative_path)
                    continue
                # 云同步占位文件未落地本地, 读取会阻塞 ⇒ 跳过并计入 skipped_dataless。
                if is_dataless(item):
                    skipped_dataless.append(relative_path)
                    continue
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
                if not valid and is_historical_shape(errs, parsed):
                    valid = True
                    is_legacy = True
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
        if env.get("type") == "ACK" and env.get("reply_to"):
            acks_by_reply.setdefault(env["reply_to"], []).append(env)

    handshakes: list[dict[str, Any]] = []
    for m in valid_msgs:
        env = m.envelope
        assert env is not None
        if env.get("type") == "HELLO":
            sender = canonical_agent(env.get("from") or "")
            target = canonical_agent(env.get("to") or "")
            matched = [
                ack
                for ack in acks_by_reply.get(env.get("message_id") or "", [])
                if canonical_agent(ack.get("from") or "") == target and canonical_agent(ack.get("to") or "") == sender
            ]
            handshakes.append(
                {
                    "hello_id": env.get("message_id"),
                    "from": env.get("from"),
                    "to": env.get("to"),
                    "pair": f"{sender}<->{target}",
                    "created_at": env.get("created_at"),
                    "ack_count": len(matched),
                    "ack_ids": [a.get("message_id") for a in matched],
                    "verified_unique_ack": len(matched) == 1,
                }
            )

    # Pending requires_ack items (excluding ACK messages that themselves require_ack unless unmatched)
    pending_acks: list[dict[str, Any]] = []
    for m in valid_msgs:
        env = m.envelope
        assert env is not None
        if env.get("requires_ack"):
            sender = canonical_agent(env.get("from") or "")
            target = canonical_agent(env.get("to") or "")
            matched = [
                ack
                for ack in acks_by_reply.get(env.get("message_id") or "", [])
                if canonical_agent(ack.get("from") or "") == target and canonical_agent(ack.get("to") or "") == sender
            ]
            if not matched:
                pending_acks.append(
                    {
                        "message_id": env.get("message_id"),
                        "type": env.get("type"),
                        "from": env.get("from"),
                        "to": env.get("to"),
                        "task_id": env.get("task_id"),
                        "created_at": env.get("created_at"),
                        "summary": env.get("summary"),
                    }
                )

    # AGY <-> Codex specific summary
    agy_codex_msgs = [
        m.envelope
        for m in valid_msgs
        if m.envelope
        and {canonical_agent(m.envelope.get("from") or ""), canonical_agent(m.envelope.get("to") or "")} == {"agy", "codex"}
    ]
    agy_codex_msgs.sort(key=lambda e: e.get("created_at") or "")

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
        # 历史形态消息可能缺字段 ⇒ 一律用 .get()，缺失即为 None（不编造）。
        "agy_codex_messages": [
            {
                "message_id": e.get("message_id"),
                "type": e.get("type"),
                "from": e.get("from"),
                "to": e.get("to"),
                "task_id": e.get("task_id"),
                "created_at": e.get("created_at"),
                "summary": e.get("summary"),
                "reply_to": e.get("reply_to"),
                "requires_ack": e.get("requires_ack"),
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
        "skipped_dataless": skipped_dataless,
        "skipped_sync_duplicates": skipped_sync_dup,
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
    """Append a validated message using O_CREAT | O_EXCL to prevent overwrites.

    CLI-only helper: not imported or exposed by the World Observatory HTTP server
    (world_observatory.server); the observatory runtime surface is strictly read-only GET.
    """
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
