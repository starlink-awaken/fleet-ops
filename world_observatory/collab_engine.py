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
        # 2026-12-10: 实测协作者已在用但白名单未登记的类型 ⇒ 补登, 否则真实消息被判无效。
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


# macOS/iCloud 云同步占位符标志: 文件内容未落地到本地, 读取会向云端请求并可能长期阻塞。
# 观察台是只读前台, 绝不能因单个未同步文件而整体挂起 ⇒ 扫描阶段直接跳过并记录。
SF_DATALESS = 0x40000000

# 协议演进前的历史消息形态（真实协作历史，非结构性坏数据）：字段类型宽松、
# 旧 protocol_version、旧类型名、evidence_refs 为对象数组、缺后加必填字段。
# 这类消息归入 legacy，与真正的坏数据（JSON 解析失败、非法 message_id 等）区分。
#
# ⚠ 2026-12-16 订正（不再用 created_at 硬 cutoff）：
#   原实现设 HISTORICAL_SHAPE_CUTOFF="2026-12-10"，假设对齐日之后消息严格合规。
#   实测真仓 1160 条消息：12-13/14/15 仍有 80~94% 用宽松形态，12-16 仍有 26% ——
#   协议对齐（COLLABORATION.md 记 12-05 Grok ACK）是声明性的，实际协作长期用宽松形态，
#   且"历史消息不重写"（append-only）⇒ 不能用日期把它们判成坏数据。
#   改为按【错误形态】判断：只要错误全部落在已知的历史宽松形态白名单内，即归入 legacy；
#   JSON 解析失败(parsed=None)、非法 message_id 等结构性错误仍保留为 invalid。
HISTORICAL_SHAPE_PREFIXES = (
    "Missing required field:",
    "Unsupported protocol_version:",
    "Invalid type:",
    "Field ",                       # Field <x> must be string（to/from/task_id/base_revision/... 宽松类型）
    "evidence_refs must be an array of strings",
    "reply_to must be string or null",
)


def is_historical_shape(errors: list[str], parsed: object) -> bool:
    """判断一组校验错误是否属于"协议演进前的历史形态"（而非结构性坏数据）。

    按错误形态判断，不看 created_at：白名单覆盖已知的宽松形态（旧类型/旧协议/字段
    类型宽松/对象数组 evidence_refs/缺字段）。任何不在白名单的错误（如 JSON parse
    error、Invalid message_id、Envelope must be a JSON object）⇒ 结构性坏数据，不豁免。
    """
    if not errors or not isinstance(parsed, dict):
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

    ⚠⚠⚥ `st_flags` 是 **macOS 独有**的 stat 字段 ⇒⇒ Linux 上 `os.stat()` 返回的
      `os.stat_result` **没有**这个属性 ⇒⇒ 直接取会抛 `AttributeError`
      ⇒⇒ 而 `except OSError` **抓不到**它 ⇒⇒ ⇒ Linux 上每次扫信箱都会崩。
      实测(2026-12-11, CI ubuntu-latest): 27 个 pytest 风格用例**真跑起来**后,
      这条**立刻**把 CI 炸红(`AttributeError: 'os.stat_result' object has no
      attribute 'st_flags'`)⇒⇒ 之前它们从没跑过 ⇒⇒ 这是「CI 绿 ≠ 跑过」的活例子。
    ⇒ ⇒ 解法与同仓另两处一致(`server.py` / `provenance.py` 都用 getattr 探测):
      先 getattr 探测 ⇒⇒ 非 macOS 上 flags=0 ⇒⇒ 一律「不是 dataless」(Linux 本来
      就没有这种占位符概念)⇒⇒ 语义正确, 不是把判据降级。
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
                # 同步工具产生的重名副本（"name 2.json"）内容与正本相同 ⇒ 跳过，避免重复 ID 假阳性。
                if is_sync_duplicate(item):
                    skipped_sync_dup.append(f"{chan_key}/{item.name}")
                    continue
                # 云同步占位文件未落地本地, 读取会阻塞 ⇒ 跳过并计入 skipped_dataless。
                if is_dataless(item):
                    skipped_dataless.append(f"{chan_key}/{item.name}")
                    channel_counts[chan_key] = channel_counts.get(chan_key, 0)
                    continue
                raw = item.read_bytes()
                item_sha = hashlib.sha256(raw).hexdigest()
                digest.update(chan_key.encode("utf-8"))
                digest.update(b"\0")
                digest.update(item.name.encode("utf-8"))
                digest.update(b"\0")
                digest.update(item_sha.encode("ascii"))
                digest.update(b"\n")
                channel_counts[chan_key] += 1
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
                    # 历史形态：算作可读的协作记录（legacy），不计入 invalid。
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
        # ⚠ 历史宽松形态里 reply_to 可能是 list/None(同 canonical_agent 的容错缘由)⇒
        #   只有 string 才能做 dict key; 非 string 的 ACK 跳过精确配对(fail-safe,
        #   不会因历史消息把整次扫描打崩, 也不会伪造握手证据)。
        reply_to = env.get("reply_to")
        if env.get("type") == "ACK" and isinstance(reply_to, str) and reply_to:
            acks_by_reply.setdefault(reply_to, []).append(env)

    handshakes: list[dict[str, Any]] = []
    for m in valid_msgs:
        env = m.envelope
        assert env is not None
        if env.get("type") == "HELLO":
            sender = canonical_agent(env.get("from") or "")
            target = canonical_agent(env.get("to") or "")
            matched = [
                ack
                for ack in acks_by_reply.get(env["message_id"], [])
                if canonical_agent(ack["from"]) == target and canonical_agent(ack["to"]) == sender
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
                for ack in acks_by_reply.get(env.get("message_id"), [])
                if canonical_agent(ack.get("from")) == target and canonical_agent(ack.get("to")) == sender
            ]
            if not matched:
                # ⚠ 历史宽松形态可能缺字段 ⇒ 一律 .get 带默认值, 不直接下标访问。
                pending_acks.append(
                    {
                        "message_id": env.get("message_id"),
                        "type": env.get("type"),
                        "from": env.get("from"),
                        "to": env.get("to"),
                        "task_id": env.get("task_id"),
                        "created_at": env.get("created_at"),
                        "summary": env.get("summary", ""),
                    }
                )

    # AGY <-> Codex specific summary
    # ⚠ 历史消息缺字段/created_at 非 string 都可能发生 ⇒ .get + str() 容错排序。
    agy_codex_msgs = [
        m.envelope
        for m in valid_msgs
        if m.envelope
        and {canonical_agent(m.envelope.get("from")), canonical_agent(m.envelope.get("to"))} == {"agy", "codex"}
    ]
    agy_codex_msgs.sort(key=lambda e: str(e.get("created_at") or ""))

    overall_state = "NORMAL"
    if not messages:
        overall_state = "EMPTY"
    elif invalid_msgs or duplicate_ids:
        overall_state = "ANOMALY"

    return {
        "observed_at": iso_utc(),
        "state": overall_state,
        "total_messages": len(messages),
        "valid_messages": len(valid_msgs),
        "legacy_pre_alignment_messages": len(legacy_msgs),
        "invalid_messages": len(invalid_msgs),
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
        "invalid_details": [{"path": m.path, "errors": m.errors} for m in invalid_msgs],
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
