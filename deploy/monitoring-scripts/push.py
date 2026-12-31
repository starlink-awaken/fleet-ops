"""alert_gateway 人通道推送（OBS_PUSH_URL / ntfy / Telegram）——R8/A1b-3 实现件。

设计（安全优先）：
- **默认关闭**：仅当 `OBS_PUSH_ENABLED=1` 且 `OBS_PUSH_URL` 非空才推送；两者缺一不动作。
- **ntfy 出口（Q3-A 修正）**：`NTFY_SERVER` + `NTFY_TOPIC` 均非空才启用，POST plain text
  到 {server}/{topic}（Title: [genesis-alert]）；未配置时静默跳过。
- **Telegram 出口（备援）**：`TG_BOT_TOKEN` + `TG_CHAT_ID` 均非空才启用，POST sendMessage；
  未配置时静默跳过。各出口互不干扰，均不影响主流程。
- **不外泄端点/凭证**：日志/回执永不打印 OBS_PUSH_URL、TG_BOT_TOKEN、NTFY_TOPIC 的值，
  失败日志只含异常类型与 HTTP 状态码（urllib HTTPError 的 str 含 URL，禁止打印）。
- **best-effort**：推送失败不影响网关收货（告警落盘/投影照常），符合"告警非授权"红线。
- **可离线测试**：推送函数接受可注入的 opener/api_base，测试用本地 mock HTTP server，
  不发真实外发请求。

宪法红线：alert 是事实+建议检查路径，收货不等于授权行动；推送消息同样带 disclaimer。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from collections.abc import Callable

DISCLAIMER = ("alert is fact + suggested check path only; receiving an alert "
              "is NOT authorization to act; response follows the decision chain")

TG_API_BASE = "https://api.telegram.org"
TG_TEXT_LIMIT = 4000  # Telegram sendMessage text 上限 4096，留余量
NTFY_TITLE = "[genesis-alert]"
NTFY_TEXT_LIMIT = 4000  # ntfy message 无硬上限，保持同构截断防滥用


def is_enabled(environ: dict[str, str] | None = None) -> bool:
    """是否启用推送：需显式 OBS_PUSH_ENABLED=1 且 OBS_PUSH_URL 非空。"""
    env = environ if environ is not None else dict(os.environ)
    return env.get("OBS_PUSH_ENABLED", "0") == "1" and bool(env.get("OBS_PUSH_URL", "").strip())


def endpoint_configured(environ: dict[str, str] | None = None) -> bool:
    """仅返回是否配置了端点（布尔），绝不返回端点值本身。"""
    env = environ if environ is not None else dict(os.environ)
    return bool(env.get("OBS_PUSH_URL", "").strip())


def format_push(alert: dict) -> dict:
    """把一条归一化告警格式化为通用推送 JSON（Bark/Telegram 兼容的字段集合）。"""
    sev = str(alert.get("severity", "warning")).upper()
    summary = str(alert.get("summary", alert.get("alert_id", "alert")))
    suggest = str(alert.get("suggest_check", ""))
    text = f"[{sev}] {summary}\ncheck: {suggest}\n{DISCLAIMER}"
    return {
        "title": f"Genesis alert: {sev}",
        "body": text,
        "text": text,           # Telegram sendMessage 兼容字段
        "authorization_disclaimer": DISCLAIMER,
        "alert_id": alert.get("alert_id"),
        "severity": alert.get("severity"),
    }


def push_alert(
    alert: dict,
    url: str,
    opener: Callable | None = None,
    timeout: float = 5.0,
) -> int | None:
    """best-effort 推送一条告警到 url；成功返回 HTTP 状态，失败返回 None（不抛出、不影响收货）。

    url 由调用方从环境注入；本函数不读取、不打印端点值以外的任何内容。
    opener 可注入用于离线测试（本地 mock server），默认 urllib.request.urlopen。
    """
    try:
        payload = json.dumps(format_push(alert), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = opener or urllib.request.urlopen
        with opener(req, timeout=timeout) as resp:
            return getattr(resp, "status", None)
    except Exception:  # noqa: BLE001 —— best-effort 降级是设计意图：外发失败绝不阻断收货
        return None


def push_many(alerts: list[dict], environ: dict[str, str] | None = None, opener=None) -> int:
    """对一批告警逐条推送（仅当启用）；返回成功推送条数。失败静默降级。"""
    env = environ if environ is not None else dict(os.environ)
    if not is_enabled(env):
        return 0
    url = env.get("OBS_PUSH_URL", "").strip()
    ok = 0
    for a in alerts:
        if push_alert(a, url, opener=opener) is not None:
            ok += 1
    return ok


# ---------------------------------------------------------------------------
# Telegram 出口（TG_BOT_TOKEN + TG_CHAT_ID）——守窗人通道
# ---------------------------------------------------------------------------

def telegram_enabled(environ: dict[str, str] | None = None) -> bool:
    """Telegram 转发是否启用：TG_BOT_TOKEN 与 TG_CHAT_ID 均非空。不返回值本身。"""
    env = environ if environ is not None else dict(os.environ)
    return bool(env.get("TG_BOT_TOKEN", "").strip()) and bool(env.get("TG_CHAT_ID", "").strip())


def format_telegram_text(alert: dict) -> str:
    """source + summary + authorization_disclaimer，截断到 Telegram 上限内。"""
    return format_notice_text(alert, TG_TEXT_LIMIT)


def format_notice_text(alert: dict, limit: int) -> str:
    """通用通知正文：severity + source + summary + disclaimer，截断到 limit。"""
    source = str(alert.get("source", "unknown"))
    sev = str(alert.get("severity", "warning"))
    summary = str(alert.get("summary", alert.get("alert_id", "alert")))
    text = f"[{sev}] source={source}: {summary}\n{DISCLAIMER}"
    return text[:limit]


def push_telegram(
    alert: dict,
    bot_token: str,
    chat_id: str,
    api_base: str = TG_API_BASE,
    opener: Callable | None = None,
    timeout: float = 5.0,
) -> int | None:
    """best-effort 转发一条告警到 Telegram sendMessage；成功返回 HTTP 状态，失败返回 None。

    失败只在 stderr 记一行（异常类型 + HTTP 状态码），绝不打印 URL/token——
    urllib HTTPError 的字符串形式含完整 URL（内嵌 token），禁止直接 str(e)。
    api_base 可注入用于离线测试（本地 mock server）。
    """
    try:
        payload = json.dumps({
            "chat_id": chat_id,
            "text": format_telegram_text(alert),
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{api_base}/bot{bot_token}/sendMessage",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = opener or urllib.request.urlopen
        with opener(req, timeout=timeout) as resp:
            return getattr(resp, "status", None)
    except Exception as e:  # noqa: BLE001 —— best-effort：任何失败都不阻断收货
        code = getattr(e, "code", None)
        print(f"[push] telegram forward failed: {type(e).__name__}"
              f"{f' http={code}' if code is not None else ''}",
              file=sys.stderr)
        return None


def telegram_many(
    alerts: list[dict],
    environ: dict[str, str] | None = None,
    api_base: str = TG_API_BASE,
    opener=None,
) -> int:
    """对一批告警逐条 Telegram 转发（仅当 TG_BOT_TOKEN/TG_CHAT_ID 配置齐）；返回成功条数。"""
    env = environ if environ is not None else dict(os.environ)
    if not telegram_enabled(env):
        return 0
    token = env.get("TG_BOT_TOKEN", "").strip()
    chat = env.get("TG_CHAT_ID", "").strip()
    ok = 0
    for a in alerts:
        if push_telegram(a, token, chat, api_base=api_base, opener=opener) is not None:
            ok += 1
    return ok


# ---------------------------------------------------------------------------
# ntfy 出口（NTFY_SERVER + NTFY_TOPIC）——Q3-A 修正后的守窗人通道
# ---------------------------------------------------------------------------

def ntfy_enabled(environ: dict[str, str] | None = None) -> bool:
    """ntfy 转发是否启用：NTFY_SERVER 与 NTFY_TOPIC 均非空。不返回值本身。"""
    env = environ if environ is not None else dict(os.environ)
    return bool(env.get("NTFY_SERVER", "").strip()) and bool(env.get("NTFY_TOPIC", "").strip())


def _ntfy_url(server: str, topic: str) -> str:
    base = server if "://" in server else f"https://{server}"
    return f"{base.rstrip('/')}/{topic.lstrip('/')}"


def push_ntfy(
    alert: dict,
    server: str,
    topic: str,
    opener: Callable | None = None,
    timeout: float = 5.0,
) -> int | None:
    """best-effort 推送一条告警到 ntfy {server}/{topic}；成功返回 HTTP 状态，失败返回 None。

    body 为 plain text（severity+source+summary+disclaimer 截断），Title 头 [genesis-alert]。
    失败只在 stderr 记一行（异常类型 + HTTP 状态码），绝不打印 server/topic 值。
    """
    try:
        body = format_notice_text(alert, NTFY_TEXT_LIMIT).encode("utf-8")
        req = urllib.request.Request(
            _ntfy_url(server, topic),
            data=body,
            headers={"Title": NTFY_TITLE, "Content-Type": "text/plain; charset=utf-8"},
            method="POST",
        )
        opener = opener or urllib.request.urlopen
        with opener(req, timeout=timeout) as resp:
            return getattr(resp, "status", None)
    except Exception as e:  # noqa: BLE001 —— best-effort：任何失败都不阻断收货
        code = getattr(e, "code", None)
        print(f"[push] ntfy forward failed: {type(e).__name__}"
              f"{f' http={code}' if code is not None else ''}",
              file=sys.stderr)
        return None


def ntfy_many(alerts: list[dict], environ: dict[str, str] | None = None, opener=None) -> int:
    """对一批告警逐条 ntfy 推送（仅当 NTFY_SERVER/NTFY_TOPIC 配置齐）；返回成功条数。"""
    env = environ if environ is not None else dict(os.environ)
    if not ntfy_enabled(env):
        return 0
    server = env.get("NTFY_SERVER", "").strip()
    topic = env.get("NTFY_TOPIC", "").strip()
    ok = 0
    for a in alerts:
        if push_ntfy(a, server, topic, opener=opener) is not None:
            ok += 1
    return ok
