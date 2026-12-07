"""Creator Office Read-Only Decision Brief Generator (B2-05).

STRICTLY READ-ONLY: All write-capable thought/lab capture commands were physically moved
out of `world_observatory/` into the separate opt-in `creator_lab/` package (per Codex
integration-review LOW-1 and Round-2 read/write permission separation).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from world_observatory.provenance import iso_utc, read_json_envelope

PINNED_OFFICE_SHA256 = "6109017b75bcfa4862974bb3a3dd351b99c603539ae1f278e0f2ab78d322e530"


@dataclass
class DecisionItem:
    decision_id: str
    title: str
    urgency: str
    owner: str
    current_status: str
    problem: str
    recommendation: str
    evidence_summary: str
    options: list[str]
    risk: str
    budget: str
    rollback: str
    deadline_condition: str
    default_if_deferred: str
    evidence_refs: list[str]


def build_creator_decision_brief(genesis_root: Path) -> dict[str, Any]:
    """Generate a deterministic, evidence-backed, strictly read-only Creator Office Brief."""
    now_str = iso_utc()
    office = read_json_envelope(
        genesis_root / "round4/evidence/P04-OFFICE-001-brief.json",
        display_source="round4/evidence/P04-OFFICE-001-brief.json",
        sealed_historical=True,
        expected_sha256=PINNED_OFFICE_SHA256,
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
            problem="当前正式 D0 仍未签发，现有授权止于 2026-12-11，T00–T07 全部 UNKNOWN。",
            recommendation="待 Studio 72h 窗口（12-07 16:04 CST 结束）及独立复核完成后，再签发正式 D0 与具名责任清单。",
            evidence_summary=(
                f"候选窗口 {d0.get('candidate_start', '2026-12-08')} 至 {d0.get('candidate_end', '2027-01-07')}；"
                f"现授权止于 {d0.get('current_authority_end_exclusive', '2026-12-11')}。"
            ),
            options=[
                "按既定节奏于 12-07 窗末复核后签发 30 日正式 D0",
                "延后候选起点并补齐具名接班与独立验收人签认",
            ],
            risk="提前签发会令未收口的 WP03 观察窗口与权限边界污染正式 30 日验收分母。",
            budget="零新增现金预算；沿用现有本地算力与额度。",
            rollback="签发前随时可延后，不影响现有 72h 观察窗。",
            deadline_condition="2026-12-11 00:00 CST（现授权截止前）。",
            default_if_deferred="维持现授权边界不变，不启动正式 30 日 D0，不扩权。",
            evidence_refs=[
                "round4/evidence/P04-OFFICE-001-brief.json",
                "round3/observation/d0-signing-batch.md",
            ],
        ),
        DecisionItem(
            decision_id="DEC-WP09-OBSERVATORY-MANAGED-SERVICE",
            title="世界观察台 V0.2 候选采纳与受管 LaunchAgent 纳管",
            urgency="P0",
            owner="创造者 + Track-A Codex",
            current_status="V02_REMEDIATED_PENDING_COORDINATOR_REVIEW",
            problem="历史 18629 与 18631 均因临时会话退出而无监听；R1 候选 18633 独立审查发现 1 HIGH + 4 MEDIUM 需修复。",
            recommendation="先由 Codex 复核 V0.2 隔离工作树（已全量修复所有 6 项 findings 并分离 creator_lab），通过后再批准安装只读 LaunchAgent。",
            evidence_summary="R1 快照冻结保留；V0.2 已完成生命周期/崩溃自愈/回退演练并产出 plist 模板（未安装）。",
            options=[
                "复核 V0.2 通过后，授权安装只读 127.0.0.1 LaunchAgent 取代临时会话入口",
                "保持按需单命令启动只读预览，不常驻后台",
            ],
            risk="未经审查直接常驻可能导致端口冲突或将未裁剪读面长期暴露于本机其他进程。",
            budget="零现金成本；单 Python 3.13 进程约 <40MB RAM。",
            rollback="launchctl bootout + 删除隔离 plist + worktree remove，30 秒内完全回退。",
            deadline_condition="SDR-005 G03 达标前。",
            default_if_deferred="保留只读回环预览，不安装 LaunchAgent，不触碰 HawkUI 3000 生产配置。",
            evidence_refs=[
                "genesis-collaboration/reviews/agy-observatory-independent-integration-review-20261206.md",
                "genesis-collaboration/status/SDR-005-world-activation-board.md",
            ],
        ),
        DecisionItem(
            decision_id="DEC-WP08-COCKPIT-AGORA-REPAIR",
            title="批准 Track-A 修复 Cockpit 记忆桥路径与 Agora 5 条断链 BOS URI",
            urgency="P1",
            owner="Track-A Codex / OMOStation",
            current_status="ROOT_CAUSE_DIAGNOSED_AWAITING_BET",
            problem="Cockpit /api/memory/status 因调用不存在的 projects/kairon 报 HTTP 400 (ENOENT)；Agora 5 条内部 Kairon URI 与空可选依赖冲突。",
            recommendation="由 Track-A 发起受控 BET 修复 Cockpit 路径（projects/knowledge/kairon），并裁决 Agora 5 条 URI 切 MCP 或移除 internal 声明。",
            evidence_summary="19:38 CST Track-A 只读诊断已精确定位行号，并发布 KOS GET-only 读面合同。",
            options=[
                "优先修复 Cockpit api_memory.py 路径并由 AGY 执行消费者端到端回归（最快打通 B2-G05）",
                "同步重构 Agora 5 条 Kairon BOS URI 走 MCP transport",
            ],
            risk="直接加回内部 Python 依赖会破坏 Phase 1 MCP 解耦设计；必须由 Track-A 走正规 BET。",
            budget="零现金预算；工程改动 <30 行。",
            rollback="Git 回退对应 BET 提交并重启受管服务。",
            deadline_condition="SDR-005 G05 / B2-G05 验收前。",
            default_if_deferred="观察台继续只读直连健康 KOS 8766 并显式保留 Cockpit/Agora 异常标签。",
            evidence_refs=[
                "genesis-collaboration/evidence/wp08-memory-interface-readonly-diagnosis-20261206.json",
                "genesis-collaboration/contracts/agy-candidate-read-surface-20261206.md",
            ],
        ),
        DecisionItem(
            decision_id="DEC-MULTI-NODE-WORKER-ADMISSION",
            title="AGY 与非关键物理节点（mini-home-01 / unit-bot-02 / unit-bot-03）L1 正式准入",
            urgency="P1",
            owner="创造者 + Track-A Coordinator",
            current_status="DECLARED_NOT_ADMITTED",
            problem="workers.yaml 中 agy 仍为 declared/disabled；跨机验证已完成但缺正式 OMO Worker 准入与租约。",
            recommendation="优先批准 agy、mini-home-01 及非 PBS/非备份的 Debian 13 节点（unit-bot-02/03）在 L1 隔离沙盒内正式准入。",
            evidence_summary="mini-home-01（arm64）与 unit-bot-02/03（x86_64 Debian 13）已完成隔离并行工程实测与自动清理。",
            options=[
                "按 L1 task_declared_only 边界批准 agy + mini-home-01 + unit-bot-02/03 准入",
                "仅维持离线隔离测试，暂不提升正式 Worker 准入状态",
            ],
            risk="若不严格排除 bot-01（网关）、bot-05（PBS）和 bot-06..08（备份），可能影响关键基础设施。",
            budget="零新增费用（复用已有硬件与 AGY 剩余 95% 周额度）。",
            rollback="在 workers.yaml 设 enabled: false 立即撤回派工资格。",
            deadline_condition="SDR-005 G02 闭环前。",
            default_if_deferred="继续采用隔离沙盒 + 持久化邮箱 + Codex Review 方式推进。",
            evidence_refs=[
                "/Users/xiamingxing/Workspace/.omo/_truth/registry/workers.yaml",
                "genesis-collaboration/evidence/agy-02-second-node-mini-home-01-engineering-receipt-20261206T1838CST.json",
            ],
        ),
        DecisionItem(
            decision_id="DEC-C2-INDEPENDENT-VALUE-TOPIC",
            title="确认独立真实价值课题 C2 候选立项与验收人",
            urgency="P1",
            owner="创造者",
            current_status="CANDIDATE_PROPOSAL_READY",
            problem="现有 C-1（MBP Time Machine）仍待 12-19 复核；观察台与办公室属世界自建，不能计作独立 C 课题验收（T05）。",
            recommendation="从 AGY 提出的低风险候选（① 本地研究文献/思想线索去重与证据卡片工具；② 家庭设备年度维保与备份到期提醒器）中择一立项，或指定真实业务小需求。",
            evidence_summary="已准备需求、数据边界与验收标准草案；在创造者确认前不虚构用户或采用证据。",
            options=[
                "批准「个人研究思想与证据卡片工作台（Creator Lab 独立实用版）」作为 C2 并由创造者验收",
                "由创造者指定一项明确的非世界自建个人/家庭实用工具作为 C2",
            ],
            risk="若无真实使用场景与具名验收人，交付物会沦为自娱自乐的演示软件。",
            budget="AGY 本周剩余额度内完成，零外部付费 API。",
            rollback="纯本地独立目录交付，不采纳可直接归档删除。",
            deadline_condition="本周期结束前（2026-12-13 前）。",
            default_if_deferred="保持 C2 为 PROPOSED，将工程精力聚焦于已授权的 B2-01..05 公共能力。",
            evidence_refs=[
                "round3/value/time-machine-decision.md",
                "genesis-collaboration/reviews/agy-b2-06-independent-research-and-value-2026-12-06.md",
            ],
        ),
        DecisionItem(
            decision_id="DEC-C1-TIME-MACHINE",
            title="C-1 · MBP 旧 Time Machine 备份盘下次复核（2026-12-19）",
            urgency="P2",
            owner="设备属主（创造者）",
            current_status=backup.get("status", "DECISION_PENDING"),
            problem="当前仅有 1 个本地备份目标、0 个网络目标，替代备份与抽样恢复均未取证。",
            recommendation=f"保持 {backup.get('advice', 'KEEP_EXISTING_DISK')}，在 2026-12-19 前补齐替代目标备份与一次独立抽样恢复。",
            evidence_summary="2026-12-05 已记录保留决定；Studio 72h 窗口计划止于 " + str(studio.get("ends_at_utc", "2026-12-07T08:04:53Z")) + "。",
            options=[
                "2026-12-19 前完成替代目标挂载、一次完整备份及独立抽样恢复验真",
                "继续保留现有磁盘并顺延复核日",
            ],
            risk="在无替代恢复实证前退役旧盘存在不可逆数据丢失风险。",
            budget="零新增费用。",
            rollback="保留旧盘本身即最安全基线。",
            deadline_condition="2026-12-19。",
            default_if_deferred="继续保留现有备份盘，不做退役或格式化操作。",
            evidence_refs=[
                "round3/value/time-machine-decision.md",
                "round4/evidence/P04-OFFICE-001-brief.json",
            ],
        ),
    ]

    return {
        "schema": "agy-creator-office-brief-v2-readonly",
        "generated_at": now_str,
        "read_only": True,
        "office_source_pinned_sha256": office["digest_pinned"],
        "office_source_state": office["state"],
        "delivery_status": "IMPLEMENTED_VERIFIED_CANDIDATE",
        "adoption_status": "PENDING_CREATOR_ADOPTION",
        "note": "Read-only Creator Office briefing. Does not write state or count as formal T05 production acceptance.",
        "decision_count": len(decisions),
        "p0_count": sum(1 for d in decisions if d.urgency == "P0"),
        "decisions": [asdict(d) for d in decisions],
    }


def render_brief_markdown(brief: dict[str, Any]) -> str:
    lines = [
        "# 创造者办公室 · 集中决策简报（V0.2 只读）",
        "",
        f"- 生成时间：`{brief['generated_at']}`",
        f"- 只读保障：`read_only={brief['read_only']}` · 源摘要钉死：`{brief['office_source_pinned_sha256']}`",
        f"- 待决事项总数：**{brief['decision_count']}**（其中 P0：**{brief['p0_count']}**）",
        "",
    ]
    for d in brief["decisions"]:
        lines.extend(
            [
                f"## [{d['urgency']}] {d['decision_id']} · {d['title']}",
                f"- **责任主体**：{d['owner']} ｜ **状态**：`{d['current_status']}` ｜ **截止条件**：{d['deadline_condition']}",
                f"- **问题**：{d['problem']}",
                f"- **建议**：{d['recommendation']}",
                f"- **证据摘要**：{d['evidence_summary']}",
                f"- **风险**：{d['risk']} ｜ **预算**：{d['budget']}",
                f"- **回退**：{d['rollback']}",
                f"- **若暂缓默认处置**：{d['default_if_deferred']}",
                "- **可选方案**：",
            ]
        )
        for idx, opt in enumerate(d["options"], 1):
            lines.append(f"  {idx}. {opt}")
        lines.append(f"- **证据引用**：`{', '.join(d['evidence_refs'])}`")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Creator Office Read-Only Decision Brief CLI")
    parser.add_argument("--genesis-root", type=Path, required=True)
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args()
    brief = build_creator_decision_brief(args.genesis_root)
    if args.format == "json":
        print(json.dumps(brief, ensure_ascii=False, indent=2))
    else:
        print(render_brief_markdown(brief))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
