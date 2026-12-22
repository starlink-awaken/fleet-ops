"""doc-backup 文件管理控制台的只读页面渲染（内联 CSS/JS，无外部资源）。"""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from urllib.parse import urlencode

from . import archives, jobs, models, system
from .common import ApiError, DataUnavailable, InvalidQuery, human_size, parse_limit, parse_offset, parse_q, utc_now, iso
from .archives import CATEGORY_LABELS, freshness_label

NAV = [
    ("dashboard", "/", "总览", "◫"),
    ("jobs", "/jobs", "备份任务", "▤"),
    ("archives", "/archives", "归档库", "◱"),
    ("models", "/models", "模型库", "▦"),
    ("system", "/system", "系统", "⚙"),
]


def esc(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return html.escape(str(value), quote=True)


def json_attr(value) -> str:
    return html.escape(json.dumps(value, ensure_ascii=False), quote=True)


def _fmt_size(n) -> str:
    try:
        return human_size(int(n))
    except (TypeError, ValueError):
        return "未知"


def _fmt_time(ts) -> str:
    if not ts:
        return "未知"
    return str(ts).replace("T", " ").replace("Z", " UTC")


STATUS_LABELS = {
    "ok": ("正常", "ok"),
    "success": ("成功", "ok"),
    "healthy": ("健康", "ok"),
    "current": ("当前", "ok"),
    "recorded": ("已记录", "ok"),
    "degraded": ("降级", "warn"),
    "stale": ("已过期", "warn"),
    "warn": ("警告", "warn"),
    "unknown": ("未知", "muted"),
    "running": ("运行中", "info"),
    "interrupted": ("已中断", "warn"),
    "failed": ("失败", "danger"),
    "fail": ("失败", "danger"),
    "error": ("失败", "danger"),
}


def badge(status, label=None, title="") -> str:
    status = str(status or "unknown").lower()
    zh, cls = STATUS_LABELS.get(status, (str(status), "muted"))
    text = label if label is not None else zh
    title_attr = f' title="{esc(title)}"' if title else ""
    return f'<span class="badge badge-{cls}" data-status="{esc(status)}"{title_attr}>{esc(text)}</span>'


def _tier_label(tid: str) -> str:
    for t in models.TIER_DEFS:
        if t["id"] == tid:
            return t["label"]
    mapping = {"cold_nas": "冷备", "warm_backup": "温备", "warm_ready": "暖备", "hot_local": "热备"}
    return mapping.get(tid, tid)


def _category_label(cid: str) -> str:
    return CATEGORY_LABELS.get(cid, cid)


def _page_limits(params: dict, default_limit: int = 50) -> tuple[int, int]:
    limit = parse_limit(params)
    offset_raw = (params.get("offset") or [None])[0]
    if offset_raw is not None and str(offset_raw) != "":
        offset = parse_offset(params)
    else:
        page_raw = (params.get("page") or ["1"])[0]
        try:
            page = int(str(page_raw))
        except (TypeError, ValueError):
            page = 1
        offset = max(page - 1, 0) * limit
    return limit, offset


def _make_url(path: str, *pairs, **extra) -> str:
    items = []
    for pair in pairs:
        if isinstance(pair, (tuple, list)) and len(pair) == 2:
            k, v = pair
            if v not in (None, ""):
                items.append((k, str(v)))
    for k, v in extra.items():
        if v not in (None, ""):
            items.append((k, str(v)))
    query = urlencode(items)
    return f"{path}?{query}" if query else path


def _safe_page_limits(params: dict) -> tuple[int, int]:
    """页面查询参数非法时回退默认值，不让渲染失败。"""
    try:
        return _page_limits(params)
    except InvalidQuery:
        return 50, 0


def _first(params: dict, key: str) -> str:
    v = (params.get(key) or [""])[0]
    return str(v or "").strip()


CSS = r"""
:root {
  color-scheme: light;
  --bg: #F4F6FA; --surface: #FFFFFF; --surface-2: #EEF2F7; --border: #DDE3EE;
  --text: #182234; --text-muted: #5F6B80; --primary: #2563EB; --primary-weak: #E8F0FF;
  --success: #16794C; --success-weak: #E7F5EE; --warning: #B45309; --warning-weak: #FDF2E2;
  --danger: #B42318; --danger-weak: #FCECEC; --info: #1D4ED8; --info-weak: #E9EFFF;
  --focus-ring: #2563EB; --shadow-1: 0 1px 2px rgba(24,34,52,.06), 0 1px 3px rgba(24,34,52,.05);
  --shadow-2: 0 12px 32px rgba(24,34,52,.16); --shadow-drawer: -12px 0 32px rgba(24,34,52,.14);
  --sidebar-w: 240px; --topbar-h: 56px; --radius-sm: 6px; --radius-md: 10px; --radius-lg: 14px;
  --font: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  --mono: "SFMono-Regular", ui-monospace, Menlo, Consolas, "Liberation Mono", monospace;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --bg: #0B1020; --surface: #131B2E; --surface-2: #1B2540; --border: #2A3652;
    --text: #E8EDF7; --text-muted: #A2AEC4; --primary: #7AA2FF; --primary-weak: #1B2D52;
    --success: #4ADE80; --success-weak: #12291F; --warning: #FBBF24; --warning-weak: #2E2210;
    --danger: #F87171; --danger-weak: #32161A; --info: #93C5FD; --info-weak: #162447;
    --focus-ring: #93C5FD; --shadow-1: 0 1px 2px rgba(0,0,0,.35); --shadow-2: 0 18px 40px rgba(0,0,0,.5);
    --shadow-drawer: -12px 0 32px rgba(0,0,0,.5);
  }
}
[data-theme="dark"] {
  color-scheme: dark;
  --bg: #0B1020; --surface: #131B2E; --surface-2: #1B2540; --border: #2A3652;
  --text: #E8EDF7; --text-muted: #A2AEC4; --primary: #7AA2FF; --primary-weak: #1B2D52;
  --success: #4ADE80; --success-weak: #12291F; --warning: #FBBF24; --warning-weak: #2E2210;
  --danger: #F87171; --danger-weak: #32161A; --info: #93C5FD; --info-weak: #162447;
  --focus-ring: #93C5FD; --shadow-1: 0 1px 2px rgba(0,0,0,.35); --shadow-2: 0 18px 40px rgba(0,0,0,.5);
  --shadow-drawer: -12px 0 32px rgba(0,0,0,.5);
}
* { box-sizing: border-box; }
html { font-size: 16px; -webkit-text-size-adjust: 100%; }
body { margin: 0; background: var(--bg); color: var(--text); font-family: var(--font);
  font-size: 14px; line-height: 1.55; min-height: 100vh; }
a { color: var(--primary); text-decoration: none; }
a:hover { text-decoration: underline; }
code, .mono { font-family: var(--mono); font-size: .88em; }
.num { font-variant-numeric: tabular-nums; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0,0,0,0); white-space: nowrap; border: 0; }
.skip-link { position: fixed; left: 8px; top: -48px; z-index: 100; background: var(--primary); color: #fff; padding: 8px 12px; border-radius: var(--radius-sm); transition: top .15s; }
.skip-link:focus { top: 8px; }
:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; border-radius: 4px; }
.app { display: flex; min-height: 100vh; }
.sidebar { width: var(--sidebar-w); flex: 0 0 var(--sidebar-w); background: var(--surface); border-right: 1px solid var(--border);
  padding: 16px 12px; display: flex; flex-direction: column; gap: 20px; position: sticky; top: 0; height: 100vh; overflow-y: auto; z-index: 40; }
.brand { display: flex; align-items: center; gap: 10px; padding: 6px 10px; }
.brand-mark { width: 34px; height: 34px; border-radius: 9px; display: grid; place-items: center; color: #fff;
  background: linear-gradient(145deg, var(--primary), #6366F1); font-weight: 700; font-size: 15px; letter-spacing: -.02em; }
.brand-name { font-weight: 600; font-size: 14px; letter-spacing: .01em; }
.brand-sub { display: block; color: var(--text-muted); font-weight: 400; font-size: 11px; margin-top: 1px; }
.nav { display: flex; flex-direction: column; gap: 4px; }
.nav-label { font-size: 11px; font-weight: 600; color: var(--text-muted); letter-spacing: .08em; text-transform: uppercase; padding: 0 10px 4px; }
.nav a { display: flex; align-items: center; gap: 10px; padding: 9px 10px; border-radius: var(--radius-sm); color: var(--text); font-size: 13.5px; font-weight: 500; }
.nav a:hover { background: var(--surface-2); text-decoration: none; }
.nav a[aria-current="page"] { background: var(--primary-weak); color: var(--primary); font-weight: 600; }
.nav-icon { width: 18px; text-align: center; font-size: 15px; opacity: .85; }
.sidebar-foot { margin-top: auto; padding: 10px; font-size: 11px; color: var(--text-muted); line-height: 1.5; border-top: 1px solid var(--border); }
.main-wrap { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.topbar { height: var(--topbar-h); display: flex; align-items: center; gap: 12px; padding: 0 28px; background: color-mix(in srgb, var(--surface) 88%, transparent);
  backdrop-filter: saturate(1.4) blur(8px); border-bottom: 1px solid var(--border); position: sticky; top: 0; z-index: 30; }
.nav-toggle { display: none; border: 1px solid var(--border); background: var(--surface); color: var(--text); width: 36px; height: 36px; border-radius: var(--radius-sm); font-size: 18px; cursor: pointer; }
.topbar-title { font-size: 15px; font-weight: 600; margin: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.topbar-meta { margin-left: auto; display: flex; align-items: center; gap: 14px; font-size: 12px; color: var(--text-muted); }
.update-stamp { white-space: nowrap; }
.theme-toggle { display: inline-flex; align-items: center; gap: 6px; border: 1px solid var(--border); background: var(--surface); color: var(--text); border-radius: 999px; padding: 5px 11px; font-size: 12px; cursor: pointer; }
.theme-toggle:hover { background: var(--surface-2); }
.main { width: 100%; max-width: 1440px; margin: 0 auto; padding: 28px; min-width: 0; }
.page-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; margin-bottom: 20px; flex-wrap: wrap; }
.page-head h1 { margin: 0; font-size: 24px; line-height: 1.25; letter-spacing: -.02em; }
.page-sub { margin: 5px 0 0; color: var(--text-muted); font-size: 13px; }
.banner { display: flex; gap: 10px; align-items: flex-start; padding: 11px 14px; border-radius: var(--radius-md); border: 1px solid color-mix(in srgb, var(--warning) 35%, var(--border));
  background: var(--warning-weak); color: var(--text); margin-bottom: 20px; font-size: 13px; }
.banner strong { color: var(--warning); }
.grid { display: grid; gap: 16px; }
.grid-4 { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.grid-2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.stat-card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-lg); padding: 17px 18px; box-shadow: var(--shadow-1); min-width: 0; }
.stat-label { font-size: 12px; color: var(--text-muted); display: flex; align-items: center; gap: 6px; margin-bottom: 6px; }
.stat-value { font-size: 26px; font-weight: 650; letter-spacing: -.02em; line-height: 1.2; font-variant-numeric: tabular-nums; }
.stat-value.sm { font-size: 20px; }
.stat-sub { font-size: 12px; color: var(--text-muted); margin-top: 5px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.section { margin-top: 26px; }
.section-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 10px; flex-wrap: wrap; }
.section-head h2 { margin: 0; font-size: 16px; letter-spacing: -.01em; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-lg); box-shadow: var(--shadow-1); overflow: hidden; }
.card-pad { padding: 18px; }
.badge { display: inline-flex; align-items: center; gap: 5px; padding: 2px 8px; border-radius: 999px; font-size: 11.5px; font-weight: 600; white-space: nowrap; border: 1px solid transparent; }
.badge::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.badge-ok { background: var(--success-weak); color: var(--success); border-color: color-mix(in srgb, var(--success) 25%, transparent); }
.badge-warn { background: var(--warning-weak); color: var(--warning); border-color: color-mix(in srgb, var(--warning) 25%, transparent); }
.badge-danger { background: var(--danger-weak); color: var(--danger); border-color: color-mix(in srgb, var(--danger) 25%, transparent); }
.badge-info { background: var(--info-weak); color: var(--info); border-color: color-mix(in srgb, var(--info) 25%, transparent); }
.badge-muted { background: var(--surface-2); color: var(--text-muted); border-color: var(--border); }
.table-wrap { overflow-x: auto; }
table.data-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.data-table th { text-align: left; font-weight: 600; font-size: 11.5px; letter-spacing: .03em; color: var(--text-muted); background: var(--surface-2);
  padding: 10px 14px; border-bottom: 1px solid var(--border); white-space: nowrap; }
.data-table td { padding: 11px 14px; border-bottom: 1px solid var(--border); vertical-align: top; }
.data-table tr:last-child td { border-bottom: 0; }
.data-table tbody tr:hover { background: color-mix(in srgb, var(--primary-weak) 45%, transparent); }
.cell-main { font-weight: 500; }
.cell-sub { color: var(--text-muted); font-size: 12px; margin-top: 2px; word-break: break-word; }
.muted { color: var(--text-muted); }
.truncate { max-width: 340px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: inline-block; vertical-align: bottom; }
.actions-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; border: 1px solid var(--border); background: var(--surface); color: var(--text);
  border-radius: var(--radius-sm); padding: 7px 12px; font-size: 13px; font-weight: 500; cursor: pointer; font-family: inherit; }
.btn:hover { background: var(--surface-2); text-decoration: none; }
.btn-primary { background: var(--primary); border-color: var(--primary); color: #fff; }
.btn-primary:hover { filter: brightness(1.06); background: var(--primary); }
.btn-ghost { border-color: transparent; background: transparent; color: var(--primary); }
.btn-sm { padding: 4px 9px; font-size: 12px; }
.btn:disabled { opacity: .55; cursor: not-allowed; }
.filters { display: flex; align-items: flex-end; gap: 10px; flex-wrap: wrap; margin-bottom: 14px; padding: 14px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-lg); }
.field { display: flex; flex-direction: column; gap: 5px; min-width: 140px; flex: 1 1 180px; }
.field label { font-size: 11.5px; font-weight: 600; color: var(--text-muted); }
.input, .select { width: 100%; border: 1px solid var(--border); background: var(--surface); color: var(--text); border-radius: var(--radius-sm); padding: 8px 10px; font-size: 13px; font-family: inherit; height: 36px; }
.input:focus, .select:focus { border-color: var(--primary); outline: 2px solid color-mix(in srgb, var(--focus-ring) 35%, transparent); outline-offset: 0; }
.search-wrap { position: relative; flex: 1 1 260px; }
.search-wrap .input { padding-left: 32px; }
.search-icon { position: absolute; left: 10px; top: 50%; transform: translateY(-50%); color: var(--text-muted); font-size: 13px; pointer-events: none; }
.pagination { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 14px; border-top: 1px solid var(--border); flex-wrap: wrap; font-size: 12px; color: var(--text-muted); }
.pagination .actions-row .btn[aria-disabled="true"] { opacity: .45; pointer-events: none; }
.empty-state, .error-state { padding: 36px 20px; text-align: center; color: var(--text-muted); }
.empty-state .icon, .error-state .icon { font-size: 26px; margin-bottom: 8px; opacity: .7; }
.empty-state h3, .error-state h3 { margin: 0 0 5px; font-size: 15px; color: var(--text); font-weight: 600; }
.error-state .err-code { display: inline-block; margin-top: 8px; font-family: var(--mono); font-size: 11.5px; background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 2px 7px; }
.error-state .retry { margin-top: 12px; }
.skeleton { background: linear-gradient(90deg, var(--surface-2) 25%, color-mix(in srgb, var(--surface-2) 55%, var(--border)) 37%, var(--surface-2) 63%);
  background-size: 400% 100%; animation: skeleton 1.4s ease infinite; border-radius: var(--radius-sm); min-height: 14px; }
@keyframes skeleton { 0% { background-position: 100% 50%; } 100% { background-position: 0 50%; } }
.skeleton-line { height: 14px; margin: 8px 0; }
.skeleton-card { height: 86px; }
.tiers { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 18px; }
.tier-card { border: 1px solid var(--border); border-radius: var(--radius-md); padding: 13px 14px; background: var(--surface); }
.tier-name { font-size: 12px; color: var(--text-muted); margin-bottom: 4px; }
.tier-path { font-family: var(--mono); font-size: 11px; color: var(--text-muted); margin-top: 6px; word-break: break-all; }
.checks { display: grid; gap: 8px; }
.check-row { display: flex; gap: 10px; align-items: flex-start; padding: 11px 14px; border-bottom: 1px solid var(--border); }
.check-row:last-child { border-bottom: 0; }
.check-id { font-family: var(--mono); font-size: 11px; color: var(--text-muted); min-width: 150px; padding-top: 2px; }
.check-body { flex: 1; min-width: 0; }
.check-title { font-weight: 600; font-size: 13px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.check-msg { color: var(--text-muted); font-size: 12px; margin-top: 3px; word-break: break-word; }
.kv { display: grid; grid-template-columns: 120px minmax(0, 1fr); gap: 8px 14px; font-size: 13px; }
.kv dt { color: var(--text-muted); }
.kv dd { margin: 0; word-break: break-word; }
.drawer-backdrop { position: fixed; inset: 0; background: rgba(8,14,28,.45); z-index: 60; }
.drawer { position: fixed; top: 0; right: 0; bottom: 0; width: min(480px, 92vw); background: var(--surface); border-left: 1px solid var(--border);
  box-shadow: var(--shadow-drawer); z-index: 61; display: flex; flex-direction: column; }
.drawer[hidden] { display: none; }
.drawer-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 16px 18px; border-bottom: 1px solid var(--border); }
.drawer-head h2 { margin: 0; font-size: 16px; }
.drawer-body { padding: 18px; overflow-y: auto; }
.drawer .close { border: 0; background: var(--surface-2); color: var(--text); border-radius: var(--radius-sm); width: 32px; height: 32px; font-size: 18px; cursor: pointer; }
.copy-btn { border: 1px solid var(--border); background: var(--surface-2); color: var(--text-muted); border-radius: var(--radius-sm); padding: 1px 6px; font-size: 10.5px; cursor: pointer; }
.copy-btn:hover { color: var(--primary); }
#toast { position: fixed; bottom: 22px; left: 50%; transform: translate(-50%, 16px); background: var(--text); color: var(--bg); padding: 9px 16px;
  border-radius: 999px; font-size: 12.5px; opacity: 0; pointer-events: none; transition: opacity .2s, transform .2s; z-index: 80; max-width: 80vw; }
#toast.show { opacity: 1; transform: translate(-50%, 0); }
details.error-detail summary { cursor: pointer; color: var(--text-muted); font-size: 12px; }
details.error-detail pre { margin: 6px 0 0; padding: 10px; background: var(--surface-2); border: 1px solid var(--border); border-radius: var(--radius-sm); overflow-x: auto; font-size: 11px; max-height: 180px; }
.footnote { margin-top: 22px; color: var(--text-muted); font-size: 11.5px; }
.section .card .data-table th { background: var(--surface-2); }
@media (prefers-reduced-motion: reduce) { * { animation-duration: .001ms !important; transition-duration: .001ms !important; scroll-behavior: auto !important; } }
@media (max-width: 1100px) {
  .grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .tiers { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 900px) {
  .sidebar { position: fixed; left: 0; top: 0; transform: translateX(-100%); transition: transform .2s ease; box-shadow: var(--shadow-2); }
  body.nav-open .sidebar { transform: translateX(0); }
  body.nav-open::after { content: ""; position: fixed; inset: 0; background: rgba(8,14,28,.4); z-index: 35; }
  .nav-toggle { display: inline-grid; place-items: center; }
  .topbar { padding: 0 16px; }
  .main { padding: 20px 16px; }
  .topbar-meta .update-stamp { display: none; }
}
@media (max-width: 680px) {
  .grid-4, .grid-2, .tiers { grid-template-columns: minmax(0, 1fr); }
  .page-head h1 { font-size: 20px; }
  .filters { flex-direction: column; align-items: stretch; }
  .field { flex: 1 1 auto; }
  .kv { grid-template-columns: minmax(0, 1fr); gap: 2px 0; }
  .kv dt { margin-top: 7px; }
  .topbar-meta { gap: 8px; }
  .theme-toggle span.tx { display: none; }
  .data-table th, .data-table td { padding: 9px 10px; }
}
"""

JS = r"""
(function () {
  var root = document.documentElement;
  var KEY = "fms-theme";
  var btn = document.getElementById("themeToggle");
  function currentTheme() {
    return root.getAttribute("data-theme") || (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  }
  function applyTheme(theme) {
    root.setAttribute("data-theme", theme);
    if (btn) {
      btn.setAttribute("aria-label", theme === "dark" ? "切换到浅色主题" : "切换到深色主题");
      btn.setAttribute("aria-pressed", theme === "dark" ? "true" : "false");
      var ic = btn.querySelector(".theme-icon");
      var tx = btn.querySelector(".tx");
      if (ic) ic.textContent = theme === "dark" ? "☀" : "☾";
      if (tx) tx.textContent = theme === "dark" ? "浅色" : "深色";
    }
  }
  var saved = null;
  try { saved = window.localStorage.getItem(KEY); } catch (e) {}
  applyTheme(saved === "dark" || saved === "light" ? saved : currentTheme());
  if (btn) {
    btn.addEventListener("click", function () {
      var next = currentTheme() === "dark" ? "light" : "dark";
      try { window.localStorage.setItem(KEY, next); } catch (e) {}
      applyTheme(next);
    });
  }
  var navToggle = document.getElementById("navToggle");
  if (navToggle) {
    navToggle.addEventListener("click", function () {
      var open = document.body.classList.toggle("nav-open");
      navToggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && document.body.classList.contains("nav-open")) {
        document.body.classList.remove("nav-open");
        navToggle.setAttribute("aria-expanded", "false");
        navToggle.focus();
      }
    });
  }
  var toast = document.getElementById("toast");
  var toastTimer = null;
  function showToast(msg) {
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toast.classList.remove("show"); }, 1800);
  }
  document.querySelectorAll("[data-copy]").forEach(function (el) {
    el.addEventListener("click", function (e) {
      e.preventDefault();
      var text = el.getAttribute("data-copy") || "";
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () { showToast("已复制"); }, function () { showToast("复制失败，请手动选择"); });
      } else {
        showToast("复制不可用");
      }
    });
  });
  var autoForms = document.querySelectorAll("form[data-autosubmit='true']");
  autoForms.forEach(function (form) {
    var input = form.querySelector("input[type='search'], input[name='q']");
    if (!input) return;
    var t = null;
    input.addEventListener("input", function () {
      if (t) clearTimeout(t);
      t = setTimeout(function () {
        if (form.requestSubmit) form.requestSubmit(); else form.submit();
      }, 420);
    });
  });
  var drawer = document.getElementById("detailDrawer");
  var backdrop = document.getElementById("drawerBackdrop");
  var lastTrigger = null;
  function closeDrawer() {
    if (!drawer) return;
    drawer.hidden = true;
    if (backdrop) backdrop.hidden = true;
    if (lastTrigger) { try { lastTrigger.focus(); } catch (e) {} }
  }
  function openDrawer(trigger) {
    if (!drawer) return;
    lastTrigger = trigger;
    var raw = trigger.getAttribute("data-detail") || "{}";
    var d;
    try { d = JSON.parse(raw); } catch (e) { d = {}; }
    var title = document.getElementById("drawerTitle");
    if (title) title.textContent = d.name || "详情";
    var body = document.getElementById("drawerBody");
    if (body) {
      while (body.firstChild) body.removeChild(body.firstChild);
      var dl = document.createElement("dl");
      dl.className = "kv";
      var rows;
      if (d.kind === "model") {
        rows = [
          ["名称", d.name || "未知"],
          ["路径", d.path || "未知"],
          ["主层级", d.tier || "未知"],
          ["所在层级", d.tiers || "未知"],
          ["所在节点", d.nodes || "未知"],
          ["宿主机", d.hosts || "未知"],
          ["大小", d.size_display || (d.size_bytes != null ? String(d.size_bytes) + " B" : "未知")],
          ["文件数", d.files != null ? String(d.files) : "未知"],
          ["状态", d.status || "unknown"],
          ["清单时间", d.updated_at || "未知"],
          ["备注", d.notes || "未知（未记录）"]
        ];
      } else {
        rows = [
          ["名称", d.name || "未知"],
          ["相对路径", d.path || "未知"],
          ["分类", d.category || "未知"],
          ["大小", d.size_display || (d.size_bytes != null ? String(d.size_bytes) + " B" : "未知")],
          ["修改时间", d.mtime || "未知"],
          ["SHA-256", d.sha256 || "未知（未记录）"],
          ["哈希状态", d.hash_status || "unknown"],
          ["来源", d.source || "index.jsonl"]
        ];
      }
      rows.forEach(function (pair) {
        var dt = document.createElement("dt"); dt.textContent = pair[0];
        var dd = document.createElement("dd");
        if (pair[0] === "SHA-256" && d.sha256) {
          dd.appendChild(document.createTextNode(pair[1]));
          var b = document.createElement("button");
          b.className = "copy-btn"; b.type = "button"; b.textContent = "复制";
          b.setAttribute("data-copy", d.sha256);
          b.addEventListener("click", function () {
            if (navigator.clipboard && navigator.clipboard.writeText) {
              navigator.clipboard.writeText(d.sha256).then(function () { showToast("已复制 SHA-256"); });
            }
          });
          dd.appendChild(document.createTextNode(" "));
          dd.appendChild(b);
        } else {
          dd.textContent = pair[1];
        }
        dl.appendChild(dt); dl.appendChild(dd);
      });
      body.appendChild(dl);
    }
    drawer.hidden = false;
    if (backdrop) backdrop.hidden = false;
    var closeBtn = drawer.querySelector(".close");
    if (closeBtn) closeBtn.focus();
  }
  document.querySelectorAll("[data-drawer-open]").forEach(function (el) {
    el.addEventListener("click", function (e) { e.preventDefault(); openDrawer(el); });
  });
  if (drawer) {
    var closeBtn = drawer.querySelector(".close");
    if (closeBtn) closeBtn.addEventListener("click", closeDrawer);
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !drawer.hidden) closeDrawer();
    });
  }
  if (backdrop) backdrop.addEventListener("click", closeDrawer);
})();
"""


def _nav_html(active: str) -> str:
    links = []
    for key, href, label, icon in NAV:
        cur = ' aria-current="page"' if key == active else ""
        links.append(
            f'<a href="{href}"{cur}><span class="nav-icon" aria-hidden="true">{icon}</span><span>{label}</span></a>'
        )
    return "\n".join(links)


def _shell(active: str, title: str, content: str, updated_at: str, banner: str = "", subtitle: str = "") -> str:
    nav = _nav_html(active)
    upd = esc(updated_at or "未知")
    full_title = f"{title} · doc-backup"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(full_title)}</title>
<style>{CSS}</style>
</head>
<body>
<a class="skip-link" href="#main">跳到主要内容</a>
<div class="app">
  <aside class="sidebar" id="sidebar" aria-label="主导航">
    <div class="brand">
      <div class="brand-mark" aria-hidden="true">DB</div>
      <div><div class="brand-name">doc-backup<span class="brand-sub">文件管理控制台</span></div></div>
    </div>
    <nav class="nav" aria-label="页面导航">
      <span class="nav-label">导航</span>
      {nav}
    </nav>
    <div class="sidebar-foot">只读管理台 · 仅 tailnet 内访问<br>写操作仅限授权 API / CLI</div>
  </aside>
  <div class="main-wrap">
    <header class="topbar">
      <button class="nav-toggle" id="navToggle" type="button" aria-label="打开导航" aria-controls="sidebar" aria-expanded="false">☰</button>
      <h1 class="topbar-title">{esc(title)}</h1>
      <div class="topbar-meta">
        <span class="update-stamp">更新于 {upd}</span>
        <button class="theme-toggle" id="themeToggle" type="button" aria-label="切换主题" aria-pressed="false"><span class="theme-icon" aria-hidden="true">☾</span><span class="tx">深色</span></button>
      </div>
    </header>
    <main class="main" id="main">
      {banner}
      <div class="page-head">
        <div>
          <h1>{esc(title)}</h1>
          <p class="page-sub">{esc(subtitle) or "doc-backup · 只读视图 · 数据来自本机状态与已归档索引"}</p>
        </div>
      </div>
      {content}
      <p class="footnote">本页面只读展示，不提供删除 / 覆盖 / 恢复 / 迁移操作；所有数据均位于 tailnet 内部。</p>
    </main>
  </div>
</div>
<div class="drawer-backdrop" id="drawerBackdrop" hidden></div>
<aside class="drawer" id="detailDrawer" role="dialog" aria-modal="true" aria-labelledby="drawerTitle" hidden>
  <div class="drawer-head"><h2 id="drawerTitle">详情</h2><button class="close" type="button" aria-label="关闭详情">×</button></div>
  <div class="drawer-body" id="drawerBody"></div>
</aside>
<div id="toast" role="status" aria-live="polite"></div>
<script>{JS}</script>
</body>
</html>
"""


def _error_block(title: str, message: str, code: str = "", retry_url: str = "",
                 request_id: str = "") -> str:
    retry = f'<div class="retry"><a class="btn btn-sm" href="{esc(retry_url)}">重试</a></div>' if retry_url else ""
    meta_parts = []
    if code:
        meta_parts.append(esc(code))
    if request_id:
        meta_parts.append(f"request_id: {esc(str(request_id))}")
    code_html = f'<div class="err-code">{" · ".join(meta_parts)}</div>' if meta_parts else ""
    return f"""<div class="error-state">
  <div class="icon" aria-hidden="true">⚠</div>
  <h3>{esc(title)}</h3>
  <div>{esc(message)}</div>
  {code_html}
  {retry}
</div>"""


def _empty_block(title: str, message: str) -> str:
    return f"""<div class="empty-state">
  <div class="icon" aria-hidden="true">◌</div>
  <h3>{esc(title)}</h3>
  <div>{esc(message)}</div>
</div>"""


def _data_error_banner(errors: list[str]) -> str:
    if not errors:
        return ""
    body = "；".join(errors)
    return f'<div class="banner" role="status"><strong>降级提示</strong><span>{esc(body)}</span></div>'


def _stat_card(label: str, value: str, sub: str = "", cls: str = "") -> str:
    return f"""<div class="stat-card">
  <div class="stat-label">{esc(label)}</div>
  <div class="stat-value {esc(cls)}">{value}</div>
  <div class="stat-sub">{sub}</div>
</div>"""


def _jobs_rows(job_rows: list[dict]) -> str:
    if not job_rows:
        return ""
    trs = []
    for j in job_rows:
        lr = j.get("last_run") or {}
        status = lr.get("status") or "unknown"
        started = lr.get("started_at") or "未知"
        snap = lr.get("snapshot") or "未知"
        err = lr.get("error") or ""
        sources = "、".join(str(s) for s in (j.get("source_paths") or [])) or "未知"
        keep = j.get("keep")
        trs.append(
            f"""<tr>
  <td><div class="cell-main">{esc(j.get('name'))}</div><div class="cell-sub">{esc(sources)}</div></td>
  <td>{badge(status)}</td>
  <td><div class="mono">{esc(started)}</div></td>
  <td><span class="mono">{esc(snap)}</span></td>
  <td class="num">{esc(keep)}</td>
  <td><span class="mono">{esc(j.get('schedule') or '未知')}</span></td>
  <td><div class="cell-sub">{esc(err) if err else '<span class="muted">—</span>'}</div></td>
</tr>"""
        )
    return "\n".join(trs)


def render_dashboard(cfg: dict, state_dir, params: dict, request_id: str = "") -> str:
    updated = iso(utc_now())
    errors = []
    jobs_data = None
    try:
        jobs_data = jobs.api_jobs(cfg, state_dir, {})
    except ApiError as exc:
        errors.append(f"备份任务：{exc.message}")
    archives_data = None
    try:
        archives_data = archives.load_archive_index(cfg, state_dir)
    except ApiError as exc:
        errors.append(f"归档索引：{exc.message}")
    models_data = None
    try:
        models_data = models.load_models(cfg)
    except ApiError as exc:
        errors.append(f"模型清单：{exc.message}")
    try:
        sys_data = system.build_system(cfg, state_dir)
    except ApiError as exc:
        sys_data = {"checks": [], "status": "unknown"}
        errors.append(f"系统状态：{exc.message}")

    job_rows = (jobs_data or {}).get("jobs") or []
    healthy_jobs = sum(1 for j in job_rows if (j.get("last_run") or {}).get("status") in ("success", "ok"))
    fail_jobs = [j for j in job_rows if (j.get("last_run") or {}).get("status") not in ("success", "ok")]

    if archives_data:
        idx = archives_data["index"]
        archive_value = f"{idx['entry_count']}"
        archive_sub = f"{badge(idx['freshness'], freshness_label(idx['freshness']))} · {_fmt_size(idx['total_bytes'])}"
    else:
        archive_value = "—"
        archive_sub = badge("unknown", "不可用")
    if models_data:
        s = models_data["summary"]
        model_value = f"{s['model_count']}"
        model_sub = f"约 {esc(s['total_size_display'])} · 四层 · {badge('ok', 'SSOT')}"
    else:
        model_value = "—"
        model_sub = badge("unknown", "不可用")

    stats = f"""<div class="grid grid-4">
  {_stat_card("服务状态", badge(sys_data.get("status", "ok"), None), "doc-backup · 只读管理台")}
  {_stat_card("备份任务", f"{healthy_jobs} / {len(job_rows)}", f"{badge('ok' if healthy_jobs == len(job_rows) and job_rows else 'warn', '健康') if job_rows else badge('unknown')} · 每日 04:35")}
  {_stat_card("归档库", archive_value, archive_sub + ' · 文件')}
  {_stat_card("模型库", model_value, model_sub + ' · 模型')}
</div>"""

    job_table = ""
    if job_rows:
        job_table = f"""<div class="card table-wrap"><table class="data-table">
<thead><tr><th>作业</th><th>状态</th><th>最近运行（UTC）</th><th>最近快照</th><th>保留</th><th>计划</th><th>错误</th></tr></thead>
<tbody>{_jobs_rows(job_rows)}</tbody></table></div>"""
    else:
        job_table = f'<div class="card">{_error_block("无法读取备份任务", "状态源 state.json 不可读或为空", "DATA_SOURCE_UNAVAILABLE", "/", request_id=request_id)}</div>'

    archives_block = ""
    if archives_data:
        rows = []
        counts = archives_data.get("category_counts") or {}
        bytes_by_cat: dict[str, int] = {}
        for it in archives_data["items"]:
            bytes_by_cat[it["category"]] = bytes_by_cat.get(it["category"], 0) + it["size_bytes"]
        for cid, label in CATEGORY_LABELS.items():
            if counts.get(cid):
                rows.append(
                    f"<tr><td>{esc(label)} <span class='muted mono'>{esc(cid)}</span></td>"
                    f"<td class='num'>{counts[cid]}</td><td class='num'>{_fmt_size(bytes_by_cat.get(cid, 0))}</td>"
                    f"<td><a href='{_make_url('/archives', ('category', cid))}'>查看 →</a></td></tr>"
                )
        archives_block = f"""<div class="card table-wrap"><table class="data-table">
<thead><tr><th>归档分类</th><th>文件数</th><th>占用</th><th>入口</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan="4" class="muted">暂无分类</td></tr>'}</tbody></table></div>"""
    else:
        archives_block = f'<div class="card">{_error_block("归档索引不可用", "本地归档索引镜像缺失或不可读，请运行 archive-index-refresh", "DATA_SOURCE_UNAVAILABLE", "/archives", request_id=request_id)}</div>'

    models_block = ""
    if models_data:
        tier_rows = []
        for t in models_data["tiers"]:
            tier_rows.append(
                f"<tr><td><strong>{esc(_tier_label(t['id']))}</strong><div class='cell-sub mono'>{esc(t['id'])}</div></td>"
                f"<td>{esc(t['node'])}</td><td class='mono'>{esc(t['path'])}</td><td>{badge(t['status'])}</td></tr>"
            )
        nodes_rows = []
        for n in models_data["nodes"][:8]:
            nodes_rows.append(
                f"<tr><td class='mono'>{esc(n['id'])}</td><td>{esc(n.get('role') or '')}</td>"
                f"<td>{badge(n['status'])}</td><td class='muted'>{esc(n.get('checked_at') or '未知')}</td>"
                f"<td class='cell-sub'>{esc(n.get('summary') or '—')}</td></tr>"
            )
        models_block = f"""<div class="card table-wrap"><table class="data-table">
<thead><tr><th>存储层级</th><th>节点</th><th>路径</th><th>状态</th></tr></thead>
<tbody>{''.join(tier_rows)}</tbody></table></div>
<div class="section-head" style="margin-top:16px"><h2>节点健康</h2><a href="/models">查看模型库 →</a></div>
<div class="card table-wrap"><table class="data-table">
<thead><tr><th>节点</th><th>角色</th><th>状态</th><th>检查时间</th><th>摘要</th></tr></thead>
<tbody>{''.join(nodes_rows) or '<tr><td colspan="5" class="muted">暂无节点健康数据</td></tr>'}</tbody></table></div>"""
    else:
        models_block = f'<div class="card">{_error_block("模型清单不可用", "SSOT models-inventory.yaml 不可读或未配置路径", "DATA_SOURCE_UNAVAILABLE", "/models", request_id=request_id)}</div>'

    checks = []
    for c in sys_data.get("checks") or []:
        checks.append(
            f"""<div class="check-row">
  <div class="check-id">{esc(c.get('id'))}</div>
  <div class="check-body">
    <div class="check-title">{esc(c.get('name'))} {badge(c.get('status'))}</div>
    <div class="check-msg">{esc(c.get('message') or '')}</div>
    <div class="cell-sub">来源 {esc(c.get('source') or '未知')} · 检查于 {esc(c.get('checked_at') or '未知')}</div>
  </div>
</div>"""
        )
    checks_block = f'<div class="card"><div class="checks">{"".join(checks) or "<div class=\'empty-state\'>暂无检查项</div>"}</div></div>'

    content = f"""{stats}
<div class="section">
  <div class="section-head"><h2>备份任务</h2><a class="btn btn-sm" href="/jobs">备份任务详情 →</a></div>
  {job_table}
</div>
<div class="section">
  <div class="section-head"><h2>归档库</h2><a class="btn btn-sm" href="/archives">进入归档库 →</a></div>
  {archives_block}
</div>
<div class="section">
  <div class="section-head"><h2>模型库</h2><a class="btn btn-sm" href="/models">进入模型库 →</a></div>
  {models_block}
</div>
<div class="section">
  <div class="section-head"><h2>健康检查</h2><a class="btn btn-sm" href="/system">系统详情 →</a></div>
  {checks_block}
</div>"""
    return _shell("dashboard", "总览", content, updated,
                  banner=_data_error_banner(errors),
                  subtitle="单一入口文件管理控制台 · 备份 / 归档 / 模型只读总览")


def render_jobs(cfg: dict, state_dir, params: dict, request_id: str = "") -> str:
    updated = iso(utc_now())
    try:
        data = jobs.api_jobs(cfg, state_dir, {})
        rows = data["jobs"]
        table = f"""<div class="card table-wrap"><table class="data-table">
<thead><tr><th>作业</th><th>状态</th><th>最近运行（UTC）</th><th>最近快照</th><th>保留</th><th>计划</th><th>错误</th></tr></thead>
<tbody>{_jobs_rows(rows)}</tbody></table></div>"""
    except ApiError as exc:
        rows = []
        table = f'<div class="card">{_error_block("无法读取备份任务", exc.message, exc.code, "/jobs", request_id=request_id)}</div>'

    cards = f"""<div class="grid grid-4">
  {_stat_card("作业数", str(len(rows)), "配置驱动的备份集")}
  {_stat_card("计划", "每日 04:35", "由 LaunchAgent 触发")}
  {_stat_card("快照保留", str(rows[0].get('keep') if rows else 7), "每个作业保留最近快照")}
  {_stat_card("状态源", badge("ok" if rows else "unknown", "state.json"), "来自本地状态文件")}
</div>"""
    state = jobs.load_state(state_dir)
    snapshot_rows = []
    for job_cfg in cfg.get("jobs", []):
        hist = jobs._history_rows(job_cfg, state)
        if hist is None:
            continue
        for h in hist:
            snapshot_rows.append((job_cfg.get("name"), h))
    snapshot_rows.sort(key=lambda pair: str(pair[1].get("ts") or ""), reverse=True)
    if snapshot_rows:
        srows = "".join(
            f"<tr><td class='mono'>{esc(jname)}</td><td class='mono'>{esc(h.get('ts') or '未知')}</td>"
            f"<td>{badge(h.get('status'))}</td><td class='mono'>{esc(h.get('path') or '未知')}</td>"
            f"<td>{esc(h.get('retention') or '未知')}</td><td class='cell-sub'>{esc(h.get('error') or '—')}</td></tr>"
            for jname, h in snapshot_rows
        )
        snapshot_html = f"""<div class="card table-wrap"><table class="data-table">
<thead><tr><th>作业</th><th>快照时间</th><th>状态</th><th>快照路径</th><th>保留</th><th>错误</th></tr></thead>
<tbody>{srows}</tbody></table></div>"""
    else:
        snapshot_html = f'''<div class="card">{_empty_block("暂无快照历史", "备份成功或失败后会把快照元数据写入本地 state.json；此前不伪造历史记录。")}</div>'''
    content = f"""{cards}
<div class="section">
  <div class="section-head"><h2>备份任务列表</h2><span class="muted">只读视图 · 触发备份请使用受权 API 或 CLI</span></div>
  {table}
</div>
<div class="section">
  <div class="section-head"><h2>快照历史</h2><span class="muted">来自 state.json 元数据，不实时列举 NAS</span></div>
  {snapshot_html}
</div>"""
    return _shell("jobs", "备份任务", content, updated,
                  banner=_data_error_banner([]),
                  subtitle="documents 与 ai-history 的快照状态、计划与保留策略")


def _archives_table(items: list[dict]) -> str:
    if not items:
        return ""
    trs = []
    for it in items:
        detail = {
            "name": it.get("name"),
            "path": it.get("path"),
            "category": _category_label(it.get("category")),
            "size_display": _fmt_size(it.get("size_bytes")),
            "size_bytes": it.get("size_bytes"),
            "mtime": it.get("mtime"),
            "sha256": it.get("sha256"),
            "hash_status": it.get("hash_status"),
            "source": it.get("source"),
        }
        sha_short = (it.get("sha256") or "")[:12] + "…" if it.get("sha256") else "未知"
        copy_btn = ""
        if it.get("sha256"):
            copy_btn = f'<button class="copy-btn" type="button" data-copy="{esc(it["sha256"])}">复制</button>'
        trs.append(
            f"""<tr>
  <td><div class="cell-main truncate" title="{esc(it.get('path'))}">{esc(it.get('name'))}</div><div class="cell-sub mono">{esc(it.get('path'))}</div></td>
  <td>{esc(_category_label(it.get('category')))}</td>
  <td class="num">{esc(_fmt_size(it.get('size_bytes')))}</td>
  <td class="mono">{esc(it.get('mtime') or '未知')}</td>
  <td><span class="mono">{esc(sha_short)}</span> {copy_btn}</td>
  <td>{badge(it.get('hash_status'), '已记录' if it.get('hash_status') == 'recorded' else None)}</td>
  <td><button class="btn btn-sm" type="button" data-drawer-open data-detail="{json_attr(detail)}">查看详情</button></td>
</tr>"""
        )
    return "\n".join(trs)


def render_archives(cfg: dict, state_dir, params: dict, request_id: str = "") -> str:
    updated = iso(utc_now())
    q = _first(params, "q")
    category = _first(params, "category")
    sort = _first(params, "sort") or "-mtime"
    banner = ""
    cards = ""
    filters_html = ""
    try:
        limit, offset = _safe_page_limits(params)
        # 复用核心模块的查询逻辑：构造新的参数字典
        query_params = dict(params)
        query_params["limit"] = [str(limit)]
        query_params["offset"] = [str(offset)]
        try:
            page_data = archives.api_archives(cfg, state_dir, query_params)
        except InvalidQuery as exc:
            # 非法 limit 等参数在页面中降级为默认值
            query_params["limit"] = ["50"]
            query_params["offset"] = ["0"]
            query_params["sort"] = ["-mtime"]
            limit, offset = 50, 0
            sort = "-mtime"
            page_data = archives.api_archives(cfg, state_dir, query_params)
            banner = _data_error_banner([f"查询参数：{exc.message}"])
        full_data = archives.load_archive_index(cfg, state_dir)
        index = page_data["index"]
        total = page_data["total"]
        items = page_data["items"]
        facets = archives.category_counts(full_data)
        options = '<option value="">全部分类</option>'
        for f in facets:
            sel = " selected" if f["id"] == category else ""
            options += f'<option value="{esc(f["id"])}"{sel}>{esc(f["label"])}（{f["count"]}）</option>'
        sort_options = ""
        for val, label in (("-mtime", "修改时间（新→旧）"), ("mtime", "修改时间（旧→新）"), ("-size_bytes", "大小（大→小）"), ("size_bytes", "大小（小→大）"), ("name", "名称 A→Z"), ("-name", "名称 Z→A")):
            sel = " selected" if val == sort else ""
            sort_options += f'<option value="{esc(val)}"{sel}>{esc(label)}</option>'
        filters_html = f"""<form class="filters" method="get" action="/archives" data-autosubmit="true">
  <div class="field search-wrap" style="flex:2 1 260px">
    <label for="q">搜索文件名或路径</label>
    <span class="search-icon" aria-hidden="true">⌕</span>
    <input class="input" id="q" name="q" type="search" value="{esc(q)}" placeholder="例如 claude、kilo、workspace…" maxlength="200" autocomplete="off">
  </div>
  <div class="field" style="flex:1 1 150px">
    <label for="category">分类</label>
    <select class="select" id="category" name="category">{options}</select>
  </div>
  <div class="field" style="flex:1 1 170px">
    <label for="sort">排序</label>
    <select class="select" id="sort" name="sort">{sort_options}</select>
  </div>
  <button class="btn btn-primary" type="submit">搜索</button>
  <a class="btn" href="/archives">重置</a>
</form>"""
        cards = f"""<div class="grid grid-4">
  {_stat_card("归档文件", str(index['entry_count']), f"当前筛选 {total} 条")}
  {_stat_card("归档总量", _fmt_size(index['total_bytes']), "约 104 GiB · 来自 NAS 索引")}
  {_stat_card("索引新鲜度", badge(index['freshness'], freshness_label(index['freshness'])), f"{esc(index.get('updated_at') or '未知')} · age={esc(index.get('freshness_age_hours', 'unknown'))}h / max={esc(index.get('freshness_max_age_hours', 'unknown'))}h")}
  {_stat_card("索引来源", "index.jsonl", esc(index.get('source') or ''))}
</div>"""
        if items:
            total_pages = max(1, (total + limit - 1) // limit)
            cur_page = max(1, offset // limit + 1)
            prev_url = _make_url("/archives", ("q", q), ("category", category), ("sort", sort), ("page", max(cur_page - 1, 1)), ("limit", limit)) if offset > 0 else ""
            next_url = _make_url("/archives", ("q", q), ("category", category), ("sort", sort), ("page", cur_page + 1), ("limit", limit)) if offset + limit < total else ""
            prev_btn = f'<a class="btn btn-sm" href="{prev_url}">← 上一页</a>' if prev_url else '<span class="btn btn-sm" aria-disabled="true">← 上一页</span>'
            next_btn = f'<a class="btn btn-sm" href="{next_url}">下一页 →</a>' if next_url else '<span class="btn btn-sm" aria-disabled="true">下一页 →</span>'
            table = f"""<div class="card">
<div class="table-wrap"><table class="data-table">
<thead><tr><th>文件 / 路径</th><th>分类</th><th>大小</th><th>修改时间（UTC）</th><th>SHA-256</th><th>哈希状态</th><th>详情</th></tr></thead>
<tbody>{_archives_table(items)}</tbody></table></div>
<div class="pagination">
  <span>第 {cur_page} / {total_pages} 页 · 共 {total} 条 · 每页 {limit} 条</span>
  <div class="actions-row">{prev_btn}{next_btn}</div>
</div>
</div>"""
        else:
            table = f'<div class="card">{_empty_block("没有匹配的归档文件", "尝试调整搜索关键词或分类条件，或点击重置查看全部归档。")}</div>'
    except ApiError as exc:
        banner = banner or _data_error_banner([f"归档索引：{exc.message}"])
        filters_html = ""
        table = f'<div class="card">{_error_block("归档索引不可用", exc.message, exc.code, "/archives", request_id=request_id)}</div>'
        cards = f"""<div class="grid grid-4">
  {_stat_card("归档文件", "—", badge("unknown", "不可用"))}
  {_stat_card("归档总量", "—", "索引缺失")}
  {_stat_card("索引新鲜度", badge("unknown"), "未知）")}
  {_stat_card("索引来源", "index.jsonl", "本地镜像不可读")}
</div>"""
    content = f"""{cards}
<div class="section">
  <div class="section-head"><h2>归档文件</h2><a class="btn btn-sm" href="/archives/INDEX.md" target="_blank" rel="noopener">打开 INDEX.md 原文 ↗</a></div>
  {filters_html}
  {table}
</div>
<div class="section">
  <div class="card card-pad"><p class="muted" style="margin:0">归档库为只读索引视图：页面不会重新计算文件哈希，也不接受任意路径读取。SHA-256 来自 NAS 生成的索引与校验清单；未记录时显示「未知」。</p></div>
</div>"""
    return _shell("archives", "归档库", content, updated, banner=banner,
                  subtitle="NAS 归档索引：按分组、关键字与分页浏览，详情不重新计算哈希")


def _models_table(items: list[dict]) -> str:
    if not items:
        return ""
    trs = []
    for it in items:
        nodes = "、".join(str(n) for n in (it.get("nodes") or [])) or "未知"
        tiers = "、".join(_tier_label(t) for t in (it.get("tiers") or [])) or _tier_label(it.get("tier") or "hot_local")
        hosts = "、".join(str(h) for h in (it.get("hosts") or [])) or "未知"
        detail = {
            "kind": "model",
            "name": it.get("name"),
            "path": it.get("path"),
            "tier": _tier_label(it.get("tier") or "hot_local"),
            "tiers": tiers,
            "nodes": nodes,
            "hosts": hosts,
            "size_display": it.get("size_display") or _fmt_size(it.get("size_bytes")),
            "size_bytes": it.get("size_bytes"),
            "files": it.get("files"),
            "status": it.get("status"),
            "updated_at": it.get("updated_at"),
            "notes": it.get("notes") or "",
        }
        trs.append(
            f"""<tr>
  <td><div class="cell-main">{esc(it.get('name'))}</div><div class="cell-sub mono">{esc(it.get('path'))}</div></td>
  <td class="num">{esc(it.get('size_display') or _fmt_size(it.get('size_bytes')))}</td>
  <td>{badge('info', _tier_label(it.get('tier') or 'hot_local'))}</td>
  <td>{esc(nodes)}</td>
  <td>{esc(it.get('files') or '—')}</td>
  <td>{badge(it.get('status'))}</td>
  <td class="muted">{esc(it.get('updated_at') or '未知')}</td>
  <td><button class="btn btn-sm" type="button" data-drawer-open data-detail="{json_attr(detail)}">查看详情</button></td>
</tr>"""
        )
    return "\n".join(trs)


def render_models(cfg: dict, state_dir, params: dict, request_id: str = "") -> str:
    updated = iso(utc_now())
    q = _first(params, "q")
    tier = _first(params, "tier")
    node = _first(params, "node")
    status_filter = _first(params, "status")
    sort = _first(params, "sort") or "name"
    banner = ""
    warnings = []
    try:
        limit, offset = _safe_page_limits(params)
        try:
            data = models.api_models(cfg, state_dir, {**params, "limit": [str(limit)], "offset": [str(offset)]})
        except InvalidQuery as exc:
            limit, offset = 50, 0
            sort = "name"
            data = models.api_models(cfg, state_dir, {**params, "limit": ["50"], "offset": ["0"], "sort": ["name"]})
            warnings.append(f"查询参数：{exc.message}")
        summary = data["summary"]
        tiers = data["tiers"]
        nodes = data["nodes"]
        items = data["items"]
        total = data["total"]
        tier_options = '<option value="">全部层级</option>'
        for t in tiers:
            sel = " selected" if t["id"] == tier else ""
            tier_options += f'<option value="{esc(t["id"])}"{sel}>{esc(_tier_label(t["id"]))}</option>'
        node_options = '<option value="">全部节点</option>'
        for n in nodes:
            sel = " selected" if n["id"] == node else ""
            node_options += f'<option value="{esc(n["id"])}"{sel}>{esc(n["id"])}</option>'
        status_options = '<option value="">全部状态</option>'
        for st, label in (("healthy", "健康"), ("degraded", "降级"), ("unknown", "未知"), ("fail", "失败")):
            sel = " selected" if st == status_filter else ""
            status_options += f'<option value="{st}"{sel}>{label}</option>'
        sort_options = ""
        for val, label in (("name", "名称 A→Z"), ("-name", "名称 Z→A"), ("-size_bytes", "大小（大→小）"), ("size_bytes", "大小（小→大）"), ("-updated_at", "清单时间（新→旧）"), ("updated_at", "清单时间（旧→新）")):
            sel = " selected" if val == sort else ""
            sort_options += f'<option value="{esc(val)}"{sel}>{esc(label)}</option>'
        filters_html = f"""<form class="filters" method="get" action="/models" data-autosubmit="true">
  <div class="field search-wrap" style="flex:2 1 240px">
    <label for="q">搜索模型</label>
    <span class="search-icon" aria-hidden="true">⌕</span>
    <input class="input" id="q" name="q" type="search" value="{esc(q)}" placeholder="模型路径、名称或节点…" maxlength="200" autocomplete="off">
  </div>
  <div class="field"><label for="tier">层级</label><select class="select" id="tier" name="tier">{tier_options}</select></div>
  <div class="field"><label for="node">节点</label><select class="select" id="node" name="node">{node_options}</select></div>
  <div class="field"><label for="status">状态</label><select class="select" id="status" name="status">{status_options}</select></div>
  <div class="field"><label for="sort">排序</label><select class="select" id="sort" name="sort">{sort_options}</select></div>
  <button class="btn btn-primary" type="submit">筛选</button>
  <a class="btn" href="/models">重置</a>
</form>"""
        tier_cards = "".join(
            f"""<div class="tier-card">
  <div class="tier-name">{esc(_tier_label(t['id']))} · {esc(t['id'])}</div>
  <div class="actions-row">{badge(t['status'])}<span class="muted mono">{esc(t['node'])}</span></div>
  <div class="tier-path">{esc(t['path'])}</div>
  <div class="cell-sub">容量 {esc(t.get('size_display') or '未知')} · {esc(t.get('model_count', '未知'))} 个模型 · {esc(t.get('files', '未知'))} 个文件</div>
</div>""" for t in tiers
        )
        node_rows = "".join(
            f"<tr><td class='mono'>{esc(n['id'])}</td><td>{esc(_tier_label(n.get('role') or ''))}</td><td>{badge(n['status'])}</td>"
            f"<td class='muted'>{esc(n.get('checked_at') or '未知')}</td><td class='cell-sub'>{esc(n.get('summary') or '—')}</td></tr>"
            for n in nodes
        )
        cards = f"""<div class="grid grid-4">
  {_stat_card("模型数量", str(summary['model_count']), "SSOT 全量清单")}
  {_stat_card("模型总量", f"约 {esc(summary['total_size_display'])}", f"{summary['total_size_bytes']} 字节")}
  {_stat_card("存储层级", str(len(tiers)), "冷备 / 温备 / 暖备 / 热备")}
  {_stat_card("健康快照", badge(summary.get('health_freshness') or ('ok' if summary.get('health_generated_at') else 'unknown'), summary.get('health_generated_at') or "未知"), f"age={summary.get('health_age_hours', 'unknown')}h / max={summary.get('health_max_age_hours', 'unknown')}h")}
</div>"""
        if summary.get("health_freshness") == "stale":
            warnings.append(f"模型健康快照已过期：age={summary.get('health_age_hours')}h / max={summary.get('health_max_age_hours')}h")
        elif summary.get("health_freshness") == "unknown" and not summary.get("health_generated_at"):
            warnings.append(f"模型健康快照：unknown（age={summary.get('health_age_hours', 'unknown')}h / max={summary.get('health_max_age_hours', 'unknown')}h）")
        if warnings:
            banner = _data_error_banner(warnings)
        if items:
            total_pages = max(1, (total + limit - 1) // limit)
            cur_page = offset // limit + 1
            prev_url = _make_url("/models", ("q", q), ("tier", tier), ("node", node), ("status", status_filter), ("sort", sort), ("page", max(cur_page - 1, 1)), ("limit", limit)) if offset > 0 else ""
            next_url = _make_url("/models", ("q", q), ("tier", tier), ("node", node), ("status", status_filter), ("sort", sort), ("page", cur_page + 1), ("limit", limit)) if offset + limit < total else ""
            prev_btn = f'<a class="btn btn-sm" href="{prev_url}">← 上一页</a>' if prev_url else '<span class="btn btn-sm" aria-disabled="true">← 上一页</span>'
            next_btn = f'<a class="btn btn-sm" href="{next_url}">下一页 →</a>' if next_url else '<span class="btn btn-sm" aria-disabled="true">下一页 →</span>'
            model_table = f"""<div class="card">
<div class="table-wrap"><table class="data-table">
<thead><tr><th>模型 / 路径</th><th>大小</th><th>主层级</th><th>所在节点</th><th>文件数</th><th>状态</th><th>清单时间</th><th>详情</th></tr></thead>
<tbody>{_models_table(items)}</tbody></table></div>
<div class="pagination"><span>第 {cur_page} / {total_pages} 页 · 共 {total} 条 · 每页 {limit} 条</span><div class="actions-row">{prev_btn}{next_btn}</div></div>
</div>"""
        else:
            model_table = f'<div class="card">{_empty_block("没有匹配的模型", "调整搜索关键词、层级、节点或状态筛选后重试。")}</div>'
        content = f"""{cards}
<div class="section">
  <div class="section-head"><h2>四层存储说明</h2><span class="muted">状态来自最新健康快照；无快照标 unknown</span></div>
  <div class="tiers">{tier_cards}</div>
</div>
<div class="section">
  <div class="section-head"><h2>节点健康</h2></div>
  <div class="card table-wrap"><table class="data-table"><thead><tr><th>节点</th><th>角色</th><th>状态</th><th>检查时间</th><th>摘要</th></tr></thead><tbody>{node_rows}</tbody></table></div>
</div>
<div class="section">
  <div class="section-head"><h2>模型清单</h2><span class="muted">只读 SSOT · 不修改模型文件</span></div>
  {filters_html}
  {model_table}
</div>
<div class="section"><div class="card card-pad"><p class="muted" style="margin:0">模型管理保持独立服务边界：本页面仅展示 SSOT 与健康快照；不执行加载、删除、迁移或校验写操作。</p></div></div>"""
    except ApiError as exc:
        banner = banner or _data_error_banner([f"模型清单：{exc.message}"])
        content = f'<div class="card">{_error_block("模型清单不可用", exc.message, exc.code, "/models", request_id=request_id)}</div>'
    return _shell("models", "模型库", content, updated, banner=banner,
                  subtitle="模型库存 SSOT 与四层存储健康：只读总览，不修改任何模型文件")


def render_system(cfg: dict, state_dir, params: dict, request_id: str = "") -> str:
    updated = iso(utc_now())
    try:
        data = system.build_system(cfg, state_dir)
        svc = data["service"]
        banner = ""
        cards = f"""<div class="grid grid-4">
  {_stat_card("服务状态", badge(data.get("status", "unknown")), esc(svc.get("name") or "doc-backup"))}
  {_stat_card("监听地址", f"{esc(svc.get('bind'))}", "内网 / tailnet")}
  {_stat_card("VIP 入口", esc(svc.get("vip") or "未知"), "tailscale serve")}
  {_stat_card("版本", esc(svc.get("version") or "未知"), "服务自报")}
</div>"""
        agents_rows = "".join(
            f"<tr><td class='mono'>{esc(a.get('name'))}</td><td>{esc(a.get('scope'))}</td><td>{badge(a.get('status'))}</td><td class='muted'>{esc(a.get('source') or '未知')}</td></tr>"
            for a in data.get("agents", [])
        )
        ds_rows = "".join(
            f"<tr><td>{esc(d.get('name'))}</td><td class='mono'>{esc(d.get('path'))}</td><td>{badge(d.get('status'))}</td><td class='muted'>{esc(d.get('updated_at') or '未知')}</td></tr>"
            for d in data.get("data_sources", [])
        )
        checks_rows = "".join(
            f"<div class='check-row'><div class='check-id'>{esc(c.get('id'))}</div><div class='check-body'>"
            f"<div class='check-title'>{esc(c.get('name'))} {badge(c.get('status'))}</div>"
            f"<div class='check-msg'>{esc(c.get('message') or '')}</div>"
            f"<div class='cell-sub'>来源 {esc(c.get('source') or '未知')} · 检查于 {esc(c.get('checked_at') or '未知')}</div>"
            f"</div></div>"
            for c in data.get("checks", [])
        )
        verify = data.get("archive_verify") or {}
        verify_check = next((c for c in data.get("checks", [])
                             if c.get("id") == "archive-integrity"), {})
        verify_status = verify_check.get("status") or "unknown"
        verify_time = verify_check.get("checked_at") or verify.get("finished_at") or verify.get("started_at") or "未知"
        if verify.get("available"):
            verify_kv = (
                f"<dt>状态</dt><dd>{badge(verify_status)}<span class='muted'> {esc(verify.get('status') or '未知')}</span></dd>"
                f"<dt>最近校验时间</dt><dd class='mono'>{esc(verify_time)}</dd>"
                f"<dt>文件统计</dt><dd>total={esc(verify.get('total', 0))} · ok={esc(verify.get('ok_count', 0))} · failed={esc(verify.get('failed', 0))} · missing={esc(verify.get('missing', 0))}</dd>"
                f"<dt>耗时</dt><dd>{esc(verify.get('duration_s'))}s</dd>"
                f"<dt>sha256sums.txt SHA-256</dt><dd class='mono break'>{esc(verify.get('sha256sums_sha256') or 'unknown')}</dd>"
                f"<dt>来源</dt><dd class='mono'>{esc(verify.get('source') or 'unknown')}</dd>"
                + (f"<dt>失败样本</dt><dd class='mono'>{esc(verify.get('failures'))}</dd>" if verify.get('failures') else "")
                + (f"<dt>错误</dt><dd>{esc(verify.get('error'))}</dd>" if verify.get('error') else "")
            )
        else:
            verify_kv = (
                f"<dt>状态</dt><dd>{badge('unknown')} <span class='muted'>{esc(verify.get('message') or verify.get('error') or '尚无归档一致性校验记录')}</span></dd>"
                f"<dt>最近校验时间</dt><dd>未知（无记录）</dd>"
            )
        sec = data.get("security", {})
        cap = data.get("capacity") or {}
        nas = cap.get("nas") or {}
        nas_rows = "".join(
            f"<tr><td>{esc(r.get('name'))}</td><td class='mono'>{esc(r.get('path'))}</td>"
            f"<td>{badge(r.get('status'))}</td><td class='num'>{esc(r.get('size_bytes') if r.get('size_bytes') is not None else '未知')}</td>"
            f"<td>{esc(r.get('size_display') or '未知')}</td></tr>"
            for r in nas.get("roots", [])
        ) or "<tr><td colspan='5' class='muted'>暂无缓存数据（unknown）</td></tr>"
        model_cap_rows = "".join(
            f"<tr><td>{esc(m.get('label') or m.get('id'))}</td><td class='mono'>{esc(m.get('node') or '未知')}</td>"
            f"<td>{badge(m.get('status'))}</td><td>{esc(m.get('model_count') if m.get('model_count') is not None else '未知')}</td>"
            f"<td class='num'>{esc(m.get('size_bytes') if m.get('size_bytes') is not None else '未知')}</td>"
            f"<td>{esc(m.get('size_display') or '未知')}</td></tr>"
            for m in cap.get("models", [])
        ) or "<tr><td colspan='6' class='muted'>暂无模型容量数据（unknown）</td></tr>"
        audit = data.get("audit") or {}
        audit_rows = "".join(
            f"<tr><td class='mono'>{esc(a.get('time') or '未知')}</td><td>{esc(a.get('job') or 'all')}</td>"
            f"<td>{badge(a.get('result'))}</td><td class='mono'>{esc(a.get('request_id') or '未知')}</td></tr>"
            for a in audit.get("items", [])
        ) or "<tr><td colspan='4' class='muted'>暂无审计记录</td></tr>"
        audit_state = badge('ok', '可用') if audit.get('available') else badge('unknown', '暂无缓存/记录')
        content = f"""{cards}
<div class="section">
  <div class="section-head"><h2>组件（LaunchAgents / 隧道）</h2></div>
  <div class="card table-wrap"><table class="data-table"><thead><tr><th>名称</th><th>作用域</th><th>状态</th><th>来源</th></tr></thead><tbody>{agents_rows}</tbody></table></div>
</div>
<div class="section">
  <div class="section-head"><h2>数据源</h2></div>
  <div class="card table-wrap"><table class="data-table"><thead><tr><th>数据源</th><th>路径</th><th>状态</th><th>更新时间</th></tr></thead><tbody>{ds_rows}</tbody></table></div>
</div>
<div class="section">
  <div class="section-head"><h2>健康检查项</h2></div>
  <div class="card"><div class="checks">{checks_rows or '<div class=\'empty-state\'>暂无检查项</div>'}</div></div>
</div>
<div class="section">
  <div class="section-head"><h2>归档一致性校验</h2><span class="muted">archive-verify.json · 只读最近一次结果 · 不重算索引</span></div>
  <div class="card card-pad"><dl class="kv">{verify_kv}</dl></div>
</div>
<div class="section">
  <div class="section-head"><h2>安全与容量</h2></div>
  <div class="card card-pad">
    <dl class="kv">
      <dt>token 配置</dt><dd>{badge('ok' if sec.get('token_configured') else 'unknown', '已配置' if sec.get('token_configured') else '未知')}<span class="muted">（仅布尔值）</span></dd>
      <dt>公网暴露</dt><dd>{badge('unknown', '未知')} <span class="muted">无外部证据，不推断</span></dd>
      <dt>资源自包含</dt><dd>{badge('ok' if sec.get('assets_self_contained') else 'unknown', '是' if sec.get('assets_self_contained') else '未知')} <span class="muted">无外部 CDN</span></dd>
      <dt>归档容量</dt><dd class="muted">来自归档索引摘要</dd>
      <dt>模型容量</dt><dd class="muted">来自模型 SSOT 摘要（见 /models）</dd>
      <dt>NAS 容量缓存</dt><dd>{badge('ok' if nas.get('available') else 'unknown')} <span class="muted">{esc(nas.get('generated_at') or '未生成')} · 缓存文件 {esc(nas.get('source') or 'unknown')}</span></dd>
    </dl>
  </div>
</div>
<div class="section">
  <div class="section-head"><h2>NAS 容量（缓存）</h2><span class="muted">轻量缓存，不在请求路径扫描；缺失标 unknown</span></div>
  <div class="card table-wrap"><table class="data-table"><thead><tr><th>根目录</th><th>路径</th><th>状态</th><th>字节</th><th>大小</th></tr></thead><tbody>{nas_rows}</tbody></table></div>
</div>
<div class="section">
  <div class="section-head"><h2>四层模型容量</h2></div>
  <div class="card table-wrap"><table class="data-table"><thead><tr><th>层级</th><th>节点</th><th>状态</th><th>模型数</th><th>字节</th><th>大小</th></tr></thead><tbody>{model_cap_rows}</tbody></table></div>
</div>
<div class="section">
  <div class="section-head"><h2>最近审计</h2><span class="muted">POST /api/v1/run · {audit_state} · 不含 token</span></div>
  <div class="card table-wrap"><table class="data-table"><thead><tr><th>时间</th><th>作业</th><th>结果</th><th>请求 ID</th></tr></thead><tbody>{audit_rows}</tbody></table></div>
</div>"""
    except ApiError as exc:
        banner = _data_error_banner([f"系统状态：{exc.message}"])
        content = f'<div class="card">{_error_block("系统状态不可用", exc.message, exc.code, "/system", request_id=request_id)}</div>'
    return _shell("system", "系统", content, updated, banner=banner,
                  subtitle="服务信息、组件、数据源与健康检查汇总；无证据项明确标为未知")
