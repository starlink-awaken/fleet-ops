"""公共工具：API 错误、时间、容量格式化、查询参数解析。"""
from __future__ import annotations

from datetime import datetime, timezone


class ApiError(Exception):
    """带统一错误码的 API 异常。"""

    code = "INTERNAL_ERROR"
    status = 500

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class InvalidQuery(ApiError):
    code = "INVALID_QUERY"
    status = 400


class DataUnavailable(ApiError):
    code = "DATA_SOURCE_UNAVAILABLE"
    status = 503


class NotFound(ApiError):
    code = "NOT_FOUND"
    status = 404


class JobNotFound(ApiError):
    code = "JOB_NOT_FOUND"
    status = 404


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso() -> str:
    return iso(utc_now())


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def mtime_iso(path) -> str | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return iso(datetime.fromtimestamp(st.st_mtime, timezone.utc))


def human_size(n) -> str:
    if n is None:
        return "未知"
    try:
        value = float(n)
    except (TypeError, ValueError):
        return "未知"
    if value < 0:
        return "未知"
    units = (("TB", 1024 ** 4), ("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024))
    for label, size in units:
        if value >= size:
            return f"{value / size:.2f} {label}"
    return f"{int(value)} B"


def _first(params: dict, name: str) -> str | None:
    values = params.get(name)
    if not values:
        return None
    return values[0]


def parse_q(params: dict, max_len: int = 200) -> str:
    raw = _first(params, "q") or ""
    value = raw.strip()
    if len(value) > max_len:
        raise InvalidQuery(f"q 参数过长（最多 {max_len} 字符）")
    return value


def parse_int(params: dict, name: str, default: int, *, minimum: int | None = None,
              maximum: int | None = None) -> int:
    raw = _first(params, name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise InvalidQuery(f"{name} 必须是整数") from None
    if minimum is not None and value < minimum:
        raise InvalidQuery(f"{name} 不能小于 {minimum}")
    if maximum is not None and value > maximum:
        raise InvalidQuery(f"{name} 不能大于 {maximum}")
    return value


def parse_limit(params: dict, default: int = 50, maximum: int = 500) -> int:
    return parse_int(params, "limit", default, minimum=1, maximum=maximum)


def parse_offset(params: dict) -> int:
    return parse_int(params, "offset", 0, minimum=0)


def parse_page(params: dict, default: int = 1) -> int:
    return parse_int(params, "page", default, minimum=1)


def parse_paging(params: dict, default_limit: int = 50, maximum: int = 500) -> tuple[int, int, int]:
    """解析 limit/offset/page；offset 显式给出时优先，否则由 page 换算。"""
    limit = parse_limit(params, default_limit, maximum)
    has_offset = "offset" in params and (_first(params, "offset") or "") != ""
    has_page = "page" in params and (_first(params, "page") or "") != ""
    if has_page:
        page = parse_page(params)
        if not has_offset:
            return limit, (page - 1) * limit, page
    offset = parse_offset(params)
    return limit, offset, offset // limit + 1


def parse_sort(params: dict, allowed: tuple[str, ...], default: str,
               aliases: dict[str, str] | None = None) -> str:
    """白名单排序：支持 -field、field:asc|desc、order=asc|desc 与字段别名。"""
    raw = (_first(params, "sort") or "").strip()
    order = (_first(params, "order") or "").strip().lower()
    if order and order not in ("asc", "desc"):
        raise InvalidQuery(f"不支持的 order 方向：{order}")
    if not raw:
        if order:
            return ("-" if order == "desc" else "") + default.lstrip("+-")
        return default
    aliases = aliases or {}
    direction = None
    if ":" in raw:
        raw, _, dir_raw = raw.partition(":")
        dir_raw = dir_raw.strip().lower()
        if dir_raw not in ("asc", "desc"):
            raise InvalidQuery(f"不支持的 sort 方向：{dir_raw}")
        direction = dir_raw
    elif raw.startswith("-"):
        raw = raw[1:]
        direction = "desc"
    elif raw.startswith("+"):
        raw = raw[1:]
        direction = "asc"
    field = aliases.get(raw, raw)
    if field not in allowed:
        raise InvalidQuery(f"不支持的 sort 字段：{raw}")
    if order:
        direction = order
    if direction == "desc":
        return "-" + field
    return field
