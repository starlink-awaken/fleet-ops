"""容量预测 —— 触顶时间外推(纯函数, 只读)。

为什么要有它:
  "按现在的增长, 这块盘什么时候满?" 是运维里最常问、也最容易被随口答错的问题。
  随口答错的典型方式是说一个没有口径的数字。本模块把口径钉死:

  · 预测对象: 已用百分比类容量指标(主机根盘 / 外置卷), 不预测别的;
  · 触顶线: **取自 config/thresholds.toml 既有 warn 值**(不是新造的数)
    ⇒ 预测口径与告警口径同源(告警在 80% 响, 预测就说"还有多久到 80%");
  · 方法: 对最近 N 个样本做最小二乘线性拟合(值 ~ 时间), 外推到触顶线;
  · 置信度闸门: 样本数 < 6 或时间跨度 < 6h ⇒ **不预测**, 只报"样本不足";
    宁可不给数, 也不给假数(一个刚上线的指标只有 3 个样本时谈触顶时间是编造);
  · 趋势转折: 前后半段斜率变号 ⇒ 标"趋势已转折"且**不给触顶时间**
    (整段窗口的拟合会把刚清理掉的盘算成"还在涨");
  · 输出必须带"外推"字样: 清理/迁移/换代会失真, 这是趋势外推, 不是承诺。

纪律: 本模块不碰文件与网络, 全部是纯函数 —— 便于离线合同测试。
"""
from __future__ import annotations

import math

# 置信度闸门(设计定稿, 见 docs/OBSERVATION-DOMAINS.md §6)
MIN_SAMPLES = 6
MIN_SPAN_SECONDS = 6 * 3600
# 斜率小于这个值(%/天)视作"基本持平" —— 谈触顶没有意义
FLAT_SLOPE_PER_DAY = 0.01
# 前后半段斜率各自小于这个值时不算转折(噪声不算转折)
REVERSAL_EPS = 0.01

DAY_SECONDS = 86400.0

STATUS_OK = "ok"
STATUS_INSUFFICIENT = "insufficient"
STATUS_FALLING = "falling"
STATUS_FLAT = "flat"
STATUS_OVER = "over"
STATUS_NO_THRESHOLD = "no_threshold"


def clean_samples(samples) -> list[tuple[float, float]]:
    """原始样本 → 干净的 (ts, value) 列表(按时间排序, 同 ts 只留最后一个)。

    接受 [(ts, value)] 或 [value]（无时间戳时不可用于拟合, 一律丢弃）。
    """
    out: dict[float, float] = {}
    for item in samples or ():
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            continue
        ts, value = item
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        out[float(ts)] = float(value)
    return sorted(out.items())


def least_squares(samples) -> dict | None:
    """最小二乘线性拟合(值 ~ 时间)。样本不足或时间跨度为 0 ⇒ None。

    返回 {slope_per_day, intercept, r2, n, span_seconds}。
    """
    pts = clean_samples(samples)
    n = len(pts)
    if n < 2:
        return None
    xs = [(ts - pts[0][0]) / DAY_SECONDS for ts, _ in pts]
    ys = [v for _, v in pts]
    x_bar = sum(xs) / n
    y_bar = sum(ys) / n
    sxx = sum((x - x_bar) ** 2 for x in xs)
    if sxx <= 0:
        return None
    sxy = sum((x - x_bar) * (y - y_bar) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = y_bar - slope * x_bar
    # r²: 解释了多少方差(1 = 完全线性)。样本少时 r² 天然虚高, 只作参考不作闸门。
    syy = sum((y - y_bar) ** 2 for y in ys)
    r2 = 0.0 if syy <= 0 else max(0.0, min(1.0, (sxy ** 2) / (sxx * syy)))
    return {
        "slope_per_day": slope,
        "intercept": intercept,
        "r2": r2,
        "n": n,
        "span_seconds": pts[-1][0] - pts[0][0],
    }


def _trend_reversed(pts: list[tuple[float, float]]) -> bool:
    """前后半段斜率变号 ⇒ 趋势转折。"""
    if len(pts) < 4:
        return False
    mid = len(pts) // 2
    first = least_squares(pts[:mid])
    second = least_squares(pts[mid:])
    if not first or not second:
        return False
    s1, s2 = first["slope_per_day"], second["slope_per_day"]
    if abs(s1) < REVERSAL_EPS or abs(s2) < REVERSAL_EPS:
        return False
    return (s1 > 0) != (s2 > 0)


def forecast(samples, threshold, **kwargs) -> dict:
    """对一条容量序列做触顶时间外推(公开入口)。

    samples: [(ts, value)]（ts 为 epoch 秒）
    threshold: 触顶线(已用百分比); None ⇒ 没有口径, 不预测
    返回一个自描述的 dict, status 见 STATUS_* 常量; text 字段是给人看的一句话。
    """
    result = _forecast(samples, threshold, **kwargs)
    result["text"] = format_eta(result)
    return result


def _forecast(samples, threshold, *, now: float | None = None,
              min_samples: int = MIN_SAMPLES,
              min_span_s: int = MIN_SPAN_SECONDS) -> dict:
    """对一条容量序列做触顶时间外推。

    samples: [(ts, value)]（ts 为 epoch 秒）
    threshold: 触顶线(已用百分比); None ⇒ 没有口径, 不预测
    返回一个自描述的 dict, status 见 STATUS_* 常量。
    """
    import time as _time
    now = now if now is not None else _time.time()
    pts = clean_samples(samples)
    result = {
        "status": STATUS_INSUFFICIENT,
        "samples": len(pts),
        "span_hours": round((pts[-1][0] - pts[0][0]) / 3600.0, 2) if len(pts) >= 2 else 0.0,
        "current": pts[-1][1] if pts else None,
        "threshold": threshold if isinstance(threshold, (int, float)) and not isinstance(threshold, bool) else None,
        "slope_per_day": None,
        "eta_days": None,
        "eta_at": None,
        "trend": "unknown",
        "reversed": False,
        "r2": None,
        "note": "",
        "method": "最小二乘线性外推（趋势外推，非承诺）",
    }
    if result["threshold"] is None:
        result["status"] = STATUS_NO_THRESHOLD
        result["note"] = "无触顶线口径（thresholds 未定义该指标）"
        return result
    if len(pts) < min_samples:
        result["note"] = f"样本不足（{len(pts)}/{min_samples}）"
        return result
    span = pts[-1][0] - pts[0][0]
    if span < min_span_s:
        result["note"] = f"跨度不足（{span / 3600.0:.1f}h / {min_span_s / 3600.0:.0f}h）"
        return result
    fit = least_squares(pts)
    if not fit:
        result["note"] = "样本时间戳重合，无法拟合"
        return result
    slope = fit["slope_per_day"]
    current = pts[-1][1]
    result["slope_per_day"] = round(slope, 4)
    result["r2"] = round(fit["r2"], 3)
    result["span_hours"] = round(span / 3600.0, 2)

    if abs(slope) < FLAT_SLOPE_PER_DAY:
        result["status"] = STATUS_FLAT
        result["trend"] = "flat"
        result["note"] = "基本持平，未见增长趋势"
        return result

    if current >= result["threshold"]:
        result["status"] = STATUS_OVER
        result["trend"] = "rising" if slope > 0 else "falling"
        result["note"] = f"已越过触顶线 {result['threshold']}%"
        return result

    if slope < 0:
        result["status"] = STATUS_FALLING
        result["trend"] = "falling"
        result["note"] = "呈下降趋势，暂不会触顶"
        return result

    result["trend"] = "rising"
    reversed_trend = _trend_reversed(pts)
    result["reversed"] = reversed_trend
    if reversed_trend:
        # 整段窗口的斜率会把"刚清理过"的盘算成还在涨 ⇒ 转折点不给触顶时间。
        result["status"] = STATUS_OK
        result["note"] = "趋势已转折（前后半段方向相反），不给触顶时间"
        return result

    eta_days = (result["threshold"] - current) / slope
    result["status"] = STATUS_OK
    result["eta_days"] = round(eta_days, 1)
    result["eta_at"] = now + eta_days * DAY_SECONDS
    result["note"] = f"按当前斜率外推触顶（{result['threshold']}%）"
    return result


def format_eta(result: dict) -> str:
    """预测结果 → 一行人话（面板直接显示, 不再二次解释）。"""
    if not isinstance(result, dict):
        return "—"
    status = result.get("status")
    if status == STATUS_OK and result.get("eta_days") is not None:
        days = result["eta_days"]
        if days < 1:
            hours = max(1, int(round(days * 24)))
            return f"外推约 {hours} 小时后触顶"
        return f"外推约 {days:.1f} 天后触顶"
    if status == STATUS_OVER:
        return f"已越过触顶线 {result.get('threshold')}%"
    if status == STATUS_FALLING:
        return "呈下降趋势，暂不会触顶"
    if status == STATUS_FLAT:
        return "基本持平，未见增长趋势"
    if status == STATUS_NO_THRESHOLD:
        return "无触顶线口径"
    note = result.get("note") or ""
    return note or "样本不足"
