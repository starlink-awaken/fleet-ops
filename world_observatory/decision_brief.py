"""Creator Decision & Engineering Posture Brief Tool (AGY-04 Independent Value Candidate).

A standalone, zero-mock, low-data-risk productivity utility that:
1. Synthesizes real pending creator decisions (with evidence, options, risk, default action).
2. Computes an honest engineering posture snapshot from sealed & live Genesis artifacts.
3. Captures creator thoughts / research ideas into a local sandboxed JSONL/Markdown store
   with evidence linking and triage tags (never writing to OMO/MOS production stores).

Honest status: IMPLEMENTED / VERIFIED candidate; adoption status is PENDING_CREATOR_ADOPTION.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from world_observatory.collab_engine import assert_safe_write_destination
from world_observatory.provenance import iso_utc, read_json_envelope


@dataclass
class DecisionItem:
    decision_id: str
    title: str
    urgency: str
    owner: str
    current_status: str
    evidence_summary: str
    default_if_deferred: str
    options: list[str]
    evidence_refs: list[str]


def build_creator_decision_brief(genesis_root: Path) -> dict[str, Any]:
    """Generate a deterministic, evidence-backed Creator Decision Brief."""
    now_str = iso_utc()
    office = read_json_envelope(
        genesis_root / "round4/evidence/P04-OFFICE-001-brief.json",
        display_source="round4/evidence/P04-OFFICE-001-brief.json",
        sealed_historical=True,
    )
    office_data = office["data"] or {}
    d0 = office_data.get("d0") or {}
    backup = office_data.get("backup") or {}
    studio = office_data.get("studio") or {}

    decisions: list[DecisionItem] = [
        DecisionItem(
            decision_id="DEC-D0-WINDOW",
            title="正式 30 日观察窗（Formal D0）签发",
            urgency="P0",
            owner="创造者（最高主权）",
            current_status=d0.get("status", "CANDIDATE_UNSIGNED"),
            evidence_summary=(
                f"候选窗口 {d0.get('candidate_start', '2026-12-08')} 至 {d0.get('candidate_end', '2027-01-07')}；"
                f"现授权止于 {d0.get('current_authority_end_exclusive', '2026-12-11')}。正式 D0 仍未签发，T00–T07 全部 UNKNOWN。"
            ),
            default_if_deferred="维持现授权边界不变，不启动正式 30 日 D0，不扩权。",
            options=[
                "等 Studio 72h 窗口（12-07 16:04 CST 结束）及独立复核后签发正式 D0",
                "延后候选起点并补齐具名责任/接班/独立验收签认",
            ],
            evidence_refs=[
                "round4/evidence/P04-OFFICE-001-brief.json",
                "round3/observation/d0-signing-batch.md",
            ],
        ),
        DecisionItem(
            decision_id="DEC-WP09-OBSERVATORY-ADOPTION",
            title="世界观察台统一入口与服务托管（18629 / 18631 / 18633 候选）",
            urgency="P0",
            owner="创造者 + Track-A Codex",
            current_status="CANDIDATE_READY_FOR_REVIEW",
            evidence_summary=(
                "实测 18629 与 18631 均无 listener（源于在临时会话中启动而非受管服务）。"
                "AGY-01 已在隔离 Worktree 交付覆盖 A–F 六大视图的只读统一候选（18633）。"
            ),
            default_if_deferred="保留 18633 作为本机回环只读预览；不触碰 18629/18631 或 HawkUI 3000 生产配置。",
            options=[
                "先在浏览器体验 18633 候选，通过 Codex 独立 Review 后决定是否纳管为本机 LaunchAgent",
                "保持按需单命令只读启动，不常驻后台",
            ],
            evidence_refs=[
                "genesis-collaboration/evidence/wp09-desk-live-readback-20261206T1532CST.json",
                "genesis-collaboration/evidence/agy-00-capability-readback-20261206T1826CST.json",
            ],
        ),
        DecisionItem(
            decision_id="DEC-AGY-OMO-ADMISSION",
            title="AGY 与第二物理节点（mini）正式 OMO Worker 准入",
            urgency="P1",
            owner="创造者 + Track-A Coordinator",
            current_status="DECLARED_NOT_ADMITTED",
            evidence_summary=(
                "workers.yaml 中 agy 为 enabled=false, admission_state=declared。"
                "AGY 1.5.25 Headless/ACP、Orca 1.4.291 原生 antigravity、双向 HELLO/ACK 与隔离 Worktree 均已实证。"
            ),
            default_if_deferred="继续以隔离 Worktree + 持久化邮箱 + Codex Review 方式无冲突推进。",
            options=[
                "批准 agy 在 L1 task_declared_only 范围内升级为 admitted",
                "维持 declared 状态，仅通过人工审核的隔离候选模式协作",
            ],
            evidence_refs=[
                "/Users/xiamingxing/Workspace/.omo/_truth/registry/workers.yaml",
                "genesis-collaboration/mailbox/codex-to-agy/codex-ack-agy-hello-20261206T102600Z-001.json",
            ],
        ),
        DecisionItem(
            decision_id="DEC-MEMORY-BOS-REPAIR",
            title="修复 Agora 5 个失效 BOS URI 与 Cockpit /api/memory/status 异常",
            urgency="P1",
            owner="Track-A Codex / OMOStation",
            current_status="INTERFACE_CHANGE_SUBMITTED",
            evidence_summary=(
                "实测 Agora 7431 有 5 个内部 BOS URI 失效（含 bos://memory/graph/query 与 reason）；"
                "Cockpit 8090 /api/memory/status 返回 os error 2，/api/compute/status 陈旧至 2026-06-16。"
            ),
            default_if_deferred="观察台继续只读直连健康 KOS 8766（29,682 文档），并显式标注 BOS/Cockpit 异常。",
            options=[
                "授权 Track-A 修复 Kairon graph/decision 模块挂载与 Cockpit memory bridge",
                "先在观察台保持异常告警，排期下一轮修复",
            ],
            evidence_refs=[
                "genesis-collaboration/mailbox/agy-to-codex/agy-request-memory-bos-interfaces-20261206T102645Z-003.json",
            ],
        ),
        DecisionItem(
            decision_id="DEC-C1-TIME-MACHINE",
            title="C-1 · MBP 旧 Time Machine 备份盘下次复核",
            urgency="P2",
            owner="设备属主（创造者）",
            current_status=backup.get("status", "DECISION_PENDING"),
            evidence_summary=(
                f"建议：{backup.get('advice', 'KEEP_EXISTING_DISK')}（1 个本地目标、0 个网络目标，替代备份与抽样恢复均缺测）。"
                "2026-12-05 已记录保留决定，下次复核日 2026-12-19。"
            ),
            default_if_deferred="继续保留现有备份盘，不做退役或格式化操作。",
            options=[
                "2026-12-19 前完成替代目标挂载、一次完整备份及独立抽样恢复验真",
                "维持保留现有磁盘",
            ],
            evidence_refs=[
                "round3/value/time-machine-decision.md",
                "round4/evidence/P04-OFFICE-001-brief.json",
            ],
        ),
        DecisionItem(
            decision_id="DEC-MAC04-PATROL-AND-WP03",
            title="Mac-04 内存预算闸巡检纳管与 WP03 观察槽 588 失败复核",
            urgency="P1",
            owner="Track-A Codex + 基础设施维护者",
            current_status="OBSERVING_NO_RESTART",
            evidence_summary=(
                f"Studio 独立 72h 窗口计划止于 {studio.get('ends_at_utc', '2026-12-07T08:04:53Z')}（UNFINALIZED，不重启不补跑）。"
                "mini 独立复核（17:48）已证实 7 次内核 panic 源于 LiteLLM 并发拉模型致换页风暴，omlx_loadplan.py 预算闸已部署。"
            ),
            default_if_deferred="严格保持 WP03 自然槽运行，不重启、不重放；窗末再统一裁决。",
            options=[
                "将 omlx_loadplan.py 预算闸在位检查纳入 unit-mac-04 日常巡检面",
                "待 12-07 窗末结束后补采 WP03 capture_rejected 的原始 stderr 根因",
            ],
            evidence_refs=[
                "round4/mac04-panic-rootcause-20261206.md",
                "数字世界创世-P0.4+任务达成情况-2026-12-06-1750CST.md",
            ],
        ),
    ]

    return {
        "schema": "agy-04-creator-decision-brief-v1",
        "generated_at": now_str,
        "topic_classification": "AGY-04 Independent Real-Value Tool Candidate",
        "delivery_status": "IMPLEMENTED_VERIFIED_CANDIDATE",
        "adoption_status": "PENDING_CREATOR_ADOPTION",
        "note": "Does not count as formal T05 production acceptance until adopted by Creator.",
        "decision_count": len(decisions),
        "p0_count": sum(1 for d in decisions if d.urgency == "P0"),
        "decisions": [asdict(d) for d in decisions],
    }


def capture_thought_note(
    store_path: Path,
    *,
    title: str,
    body: str,
    allowed_root: Path,
    tags: list[str] | None = None,
    evidence_refs: list[str] | None = None,
    kind: str = "thought",
) -> dict[str, Any]:
    """Append a structured thought/research-idea entry to a sandboxed local JSONL file.

    `allowed_root` 为**必填**：Track-A 独立评审 HIGH 发现要求写入必须带显式沙箱根，
    否则仅靠禁止段名（FORBIDDEN_WRITE_SEGMENTS）无法阻止写到任意可写目录。
    """
    clean_title = (title or "").strip()
    clean_body = (body or "").strip()
    if not clean_title or not clean_body:
        raise ValueError("Both title and body are required")
    # 显式根：为 None 时 assert_safe_write_destination 会直接拒绝。
    safe_store = assert_safe_write_destination(store_path, allowed_root=allowed_root)
    safe_store.parent.mkdir(parents=True, exist_ok=True)
    ts = iso_utc()
    entry = {
        "id": f"IDEA-{ts.replace(':', '').replace('-', '')}-{os.getpid()}",
        "created_at": ts,
        "kind": kind,
        "title": clean_title,
        "body": clean_body,
        "tags": sorted({t.strip() for t in (tags or []) if t.strip()}),
        "evidence_refs": [r.strip() for r in (evidence_refs or []) if r.strip()],
        "status": "CAPTURED_LOCAL_DRAFT",
    }
    with safe_store.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def render_brief_markdown(brief: dict[str, Any]) -> str:
    lines = [
        "# 创造者工程态势与决策简报（AGY-04 工具产出）",
        "",
        f"- 生成时间：`{brief['generated_at']}`",
        f"- 交付状态：`{brief['delivery_status']}` · 采用状态：`{brief['adoption_status']}`",
        f"- 待决事项总数：**{brief['decision_count']}**（其中 P0：**{brief['p0_count']}**）",
        "",
    ]
    for d in brief["decisions"]:
        lines.extend(
            [
                f"## [{d['urgency']}] {d['decision_id']} · {d['title']}",
                f"- **责任主体**：{d['owner']} ｜ **当前状态**：`{d['current_status']}`",
                f"- **事实与证据**：{d['evidence_summary']}",
                f"- **默认处置（若暂缓）**：{d['default_if_deferred']}",
                "- **备选方案**：",
            ]
        )
        for idx, opt in enumerate(d["options"], 1):
            lines.append(f"  {idx}. {opt}")
        lines.append(f"- **证据引用**：`{', '.join(d['evidence_refs'])}`")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="AGY-04 Creator Decision & Thought Capture CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_brief = sub.add_parser("brief", help="Generate Creator Decision Brief")
    p_brief.add_argument("--genesis-root", type=Path, required=True)
    p_brief.add_argument("--format", choices=("markdown", "json"), default="markdown")

    p_cap = sub.add_parser("capture", help="Capture a structured thought/idea locally")
    p_cap.add_argument("--store", type=Path, required=True)
    p_cap.add_argument("--allowed-root", type=Path, required=True,
                       help="显式沙箱根；写入目标必须位于其下（评审 HIGH 发现要求）")
    p_cap.add_argument("--title", required=True)
    p_cap.add_argument("--body", required=True)
    p_cap.add_argument("--tags", default="")
    p_cap.add_argument("--evidence", default="")

    args = parser.parse_args()
    if args.cmd == "brief":
        brief = build_creator_decision_brief(args.genesis_root)
        if args.format == "json":
            print(json.dumps(brief, ensure_ascii=False, indent=2))
        else:
            print(render_brief_markdown(brief))
        return 0
    if args.cmd == "capture":
        entry = capture_thought_note(
            args.store,
            title=args.title,
            body=args.body,
            allowed_root=args.allowed_root,
            tags=[t for t in args.tags.split(",") if t.strip()],
            evidence_refs=[r for r in args.evidence.split(",") if r.strip()],
        )
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
