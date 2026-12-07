"""Creator Lab Minimal Research Workflow Engine (B2-05).

Implements the 8-stage Creator Lab research pipeline in a local sandboxed JSONL/Markdown store:
  1. thought     (思想捕获)
  2. kos_link    (历史知识关联 — strictly read-only GET against local KOS)
  3. problem     (问题定义)
  4. hypothesis  (研究假说)
  5. topic       (研究课题)
  6. experiment  (实验记录)
  7. critique    (独立批判)
  8. decision    (创造者决策: incubate / archive / defer)

Safety invariants:
- Never exposed via World Observatory HTTP server.
- Enforces `assert_safe_write_destination` blocking `.omo`, `LIFEOS`, `omostation`, `*.sqlite*`.
- Never fabricates Creator input or adoption status.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from world_observatory.collab_engine import assert_safe_write_destination
from world_observatory.knowledge_layer import search_kos_readonly, validate_loopback_http_url
from world_observatory.provenance import iso_utc

VALID_STAGES = (
    "thought",
    "kos_link",
    "problem",
    "hypothesis",
    "topic",
    "experiment",
    "critique",
    "decision",
)


def validate_creator_lab_root(allowed_root: Path) -> Path:
    """Enforce a mandatory, bounded, non-root sandbox directory for Creator Lab writes (Codex HIGH-2)."""
    if not isinstance(allowed_root, Path):
        raise ValueError("LabStore requires an explicit bounded allowed_root Path")
    resolved = allowed_root.expanduser().resolve()
    home_resolved = Path.home().resolve()
    if resolved == resolved.parent or resolved == home_resolved:
        raise PermissionError(f"Creator Lab allowed_root is too broad: {resolved}")
    # Also enforce protected-path denylist on the root itself
    assert_safe_write_destination(resolved)
    return resolved


class LabStore:
    def __init__(self, store_path: Path, *, allowed_root: Path) -> None:
        self.allowed_root = validate_creator_lab_root(allowed_root)
        self.store_path = assert_safe_write_destination(store_path, allowed_root=self.allowed_root)

    def append_record(
        self,
        *,
        topic_id: str,
        stage: str,
        title: str,
        content: str,
        author: str,
        tags: list[str] | None = None,
        evidence_refs: list[str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if stage not in VALID_STAGES:
            raise ValueError(f"Invalid lab stage {stage!r}; expected one of {VALID_STAGES}")
        clean_title = (title or "").strip()
        clean_content = (content or "").strip()
        if not clean_title or not clean_content:
            raise ValueError("title and content must be non-empty")
        safe_path = assert_safe_write_destination(self.store_path, allowed_root=self.allowed_root)
        safe_path.parent.mkdir(parents=True, exist_ok=True)
        ts = iso_utc()
        rec = {
            "record_id": f"LAB-{topic_id}-{stage}-{ts.replace(':', '').replace('-', '')}-{os.getpid()}",
            "created_at": ts,
            "topic_id": topic_id,
            "stage": stage,
            "author": author,
            "title": clean_title,
            "content": clean_content,
            "tags": sorted({t.strip() for t in (tags or []) if t.strip()}),
            "evidence_refs": [r.strip() for r in (evidence_refs or []) if r.strip()],
            "extra": extra or {},
        }
        with safe_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def link_kos_readonly(
        self,
        *,
        topic_id: str,
        query: str,
        author: str = "agy-track-b",
        kos_base_url: str = "http://127.0.0.1:8766",
        limit: int = 3,
    ) -> dict[str, Any]:
        """Query local KOS strictly via read-only loopback GET and record sanitized doc_id/title links."""
        validated_url = validate_loopback_http_url(kos_base_url)
        env = search_kos_readonly(query, kos_base_url=validated_url, limit=limit)
        hits = ((env.get("data") or {}).get("results")) or []
        summary = (
            "; ".join(f"{h.get('title')} ({h.get('canonical_path')})" for h in hits)
            if hits
            else f"No permitted KOS hits returned (state={env['state']})"
        )
        return self.append_record(
            topic_id=topic_id,
            stage="kos_link",
            title=f"KOS 只读关联 ({len(hits)} 条命中)",
            content=summary,
            author=author,
            evidence_refs=[h.get("canonical_path", "") for h in hits if h.get("canonical_path")],
            extra={"kos_state": env["state"], "hit_count": len(hits)},
        )

    def read_topic(self, topic_id: str) -> list[dict[str, Any]]:
        if not self.store_path.exists():
            return []
        rows: list[dict[str, Any]] = []
        for line in self.store_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            if item.get("topic_id") == topic_id:
                rows.append(item)
        return rows

    def export_dossier_markdown(self, topic_id: str) -> str:
        rows = self.read_topic(topic_id)
        stages_present = sorted({r["stage"] for r in rows}, key=lambda s: VALID_STAGES.index(s))
        lines = [
            f"# Creator Lab 研究课题档案 · {topic_id}",
            "",
            f"- 导出时间：`{iso_utc()}`",
            f"- 记录条目数：**{len(rows)}** · 已覆盖阶段：`{' → '.join(stages_present) or 'NONE'}`",
            "- 权限说明：本档案由物理隔离的 `creator_lab` 工具生成，不写入 OMO/MOS/KOS 权威库。",
            "",
        ]
        for r in rows:
            lines.extend(
                [
                    f"## [{r['stage'].upper()}] {r['title']}",
                    f"- 时间：`{r['created_at']}` ｜ 作者：`{r['author']}` ｜ ID：`{r['record_id']}`",
                    f"- 内容：{r['content']}",
                ]
            )
            if r.get("evidence_refs"):
                lines.append(f"- 证据引用：`{', '.join(r['evidence_refs'])}`")
            lines.append("")
        return "\n".join(lines)


    def export_dossier_to_file(self, topic_id: str, out_path: Path) -> Path:
        """Write topic dossier Markdown strictly within self.allowed_root."""
        safe_out = assert_safe_write_destination(out_path, allowed_root=self.allowed_root)
        safe_out.parent.mkdir(parents=True, exist_ok=True)
        safe_out.write_text(self.export_dossier_markdown(topic_id), encoding="utf-8")
        return safe_out


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Creator Lab Opt-In Minimal Research Workflow CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="Append a research stage entry within an explicit bounded root")
    p_add.add_argument("--allowed-root", type=Path, required=True, help="Mandatory bounded root for Creator Lab writes")
    p_add.add_argument("--store", type=Path, required=True)
    p_add.add_argument("--topic", required=True)
    p_add.add_argument("--stage", choices=VALID_STAGES, required=True)
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--content", required=True)
    p_add.add_argument("--author", default="agy-track-b")
    p_add.add_argument("--evidence", default="")

    p_exp = sub.add_parser("export", help="Export a topic dossier as Markdown")
    p_exp.add_argument("--allowed-root", type=Path, required=True, help="Mandatory bounded root for Creator Lab paths")
    p_exp.add_argument("--store", type=Path, required=True)
    p_exp.add_argument("--topic", required=True)
    p_exp.add_argument("--out", type=Path, default=None, help="Optional output Markdown path (must reside within --allowed-root)")

    args = parser.parse_args()
    store = LabStore(args.store, allowed_root=args.allowed_root)
    if args.cmd == "add":
        rec = store.append_record(
            topic_id=args.topic,
            stage=args.stage,
            title=args.title,
            content=args.content,
            author=args.author,
            evidence_refs=[e for e in args.evidence.split(",") if e.strip()],
        )
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "export":
        if args.out is not None:
            written = store.export_dossier_to_file(args.topic, args.out)
            print(json.dumps({"exported_to": str(written), "topic": args.topic}, ensure_ascii=False))
        else:
            print(store.export_dossier_markdown(args.topic))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
