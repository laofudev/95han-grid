"""扶摇 API 适配器（同花顺金融数据 API，https://fuyao.aicubes.cn）。

- 鉴权：请求头 ``X-api-key``，Key 仅从环境变量 ``FUYAO_API_KEY`` 读取。
- 历史日线：GET /api/fund/market/historical，参数 thscode / interval=1d / start / end（毫秒时间戳，北京时间）。
- 价格为前复权口径。实际可获取范围约为近 5 年；请求起点早于可用范围时整个请求返回空 item。
- 业务 ``code`` 与 HTTP 状态同时检查（研究报告 2.3）。
- 真实数据模式下任何失败都抛出 :class:`FuyaoDataError`，**绝不**回退到示例数据冒充真实数据。
  只有用户显式勾选「使用内置示例数据」时才返回合成数据。
"""
from __future__ import annotations

import logging
import os
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

import httpx
import pandas as pd

from backend.app.data.cache import load_cached_with_meta, save_cached_with_meta
from backend.app.data.synthetic import dataframe_sha256, make_synthetic_ohlc

logger = logging.getLogger("etf_grid.fuyao")

CST = timezone(timedelta(hours=8), name="Asia/Shanghai")
DEFAULT_BASE_URL = "https://fuyao.aicubes.cn"
HISTORICAL_PATH = "/api/fund/market/historical"
SNAPSHOT_PATH = "/api/fund/market/snapshot"
HISTORICAL_BATCH_PATH = "/api/fund/market/historical-batch"
TICKER_LIST_PATH = "/api/meta/tickers/list"
DEFAULT_RESEARCH_START = "2022-01-04"

# 业务错误码分类（依据扶摇文档与实测）
AUTH_CODES = {2001, 2002, 2003}
PARAM_CODES = {1001, 1002, 1004}
RANGE_CODES = {1003}
SYMBOL_CODES = {3001, 3004}
RATE_LIMIT_CODES = {4001}

Transport = Callable[[str, dict[str, Any], dict[str, str]], tuple[int, Any]]


class FuyaoDataError(Exception):
    """真实数据获取失败。category 用于前端区分原因。"""

    def __init__(
        self,
        category: str,
        message: str,
        *,
        http_status: Optional[int] = None,
        biz_code: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.message = message
        self.http_status = http_status
        self.biz_code = biz_code


def get_api_key() -> Optional[str]:
    key = os.getenv("FUYAO_API_KEY", "").strip()
    return key or None


def base_url() -> str:
    base = os.getenv("FUYAO_BASE_URL", "").strip() or DEFAULT_BASE_URL
    # 兼容旧配置：早期示例里写的是错误的 chinacloudapis 地址
    if "chinacloudapis" in base:
        base = DEFAULT_BASE_URL
    return base.rstrip("/")


def redact(s: str) -> str:
    key = get_api_key()
    if key and key in s:
        return s.replace(key, "***REDACTED***")
    return s


def beijing_today() -> date:
    return datetime.now(CST).date()


def minus_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year - years)
    except ValueError:  # 2 月 29 日
        return d.replace(year=d.year - years, day=28)


def date_to_ms(d: date) -> int:
    """北京时间当日 00:00 的毫秒时间戳（扶摇 date_ms 即为此值）。"""
    return int(datetime(d.year, d.month, d.day, tzinfo=CST).timestamp() * 1000)


def ms_to_date(ms: int | float) -> date:
    return datetime.fromtimestamp(float(ms) / 1000, CST).date()


def available_floor(today: Optional[date] = None) -> date:
    """扶摇历史日线实测可用起点 ≈ 今天往前 5 年（滚动）。"""
    return minus_years(today or beijing_today(), 5)


def _http_get(url: str, params: dict[str, Any], headers: dict[str, str]) -> tuple[int, Any]:
    last_exc: Optional[Exception] = None
    for attempt in range(3):
        try:
            with httpx.Client(timeout=30.0) as client:
                resp = client.get(url, params=params, headers=headers)
            try:
                body = resp.json()
            except Exception:
                body = None
            if resp.status_code >= 500 and attempt < 2:
                time.sleep(0.8 * (attempt + 1))
                continue
            return resp.status_code, body
        except httpx.HTTPError as e:  # 网络错误
            last_exc = e
            if attempt < 2:
                time.sleep(0.8 * (attempt + 1))
    raise FuyaoDataError(
        "network",
        f"无法连接扶摇服务（{type(last_exc).__name__}），请检查网络后重试。未使用示例数据替代。",
    )


def _classify(http_status: int, biz_code: Any, biz_msg: str) -> FuyaoDataError:
    msg = redact(str(biz_msg or ""))[:200]
    code = biz_code if isinstance(biz_code, int) else None
    if http_status in (401, 403) or code in AUTH_CODES:
        return FuyaoDataError(
            "invalid_key",
            f"扶摇 Key 无效或已失效（HTTP {http_status}，业务 code {biz_code}：{msg}）。"
            "请检查环境变量 FUYAO_API_KEY 后重启服务。未使用示例数据替代。",
            http_status=http_status,
            biz_code=code,
        )
    if code in RANGE_CODES:
        return FuyaoDataError(
            "out_of_range",
            f"扶摇参数超出范围（业务 code {biz_code}：{msg}）。单次查询窗口最长 5 年。未使用示例数据替代。",
            http_status=http_status,
            biz_code=code,
        )
    if code in PARAM_CODES:
        return FuyaoDataError(
            "invalid_parameter",
            f"扶摇参数错误（业务 code {biz_code}：{msg}）。请检查 ETF 代码格式（如 510300.SH）和日期。未使用示例数据替代。",
            http_status=http_status,
            biz_code=code,
        )
    if code in SYMBOL_CODES:
        return FuyaoDataError(
            "symbol_not_supported",
            f"扶摇不支持该标的或找不到该基金（业务 code {biz_code}：{msg}）。历史日线仅支持 ETF，代码需带市场后缀。未使用示例数据替代。",
            http_status=http_status,
            biz_code=code,
        )
    if code in RATE_LIMIT_CODES or http_status == 429:
        return FuyaoDataError(
            "rate_limited",
            f"扶摇请求过于频繁（HTTP {http_status}，业务 code {biz_code}），请稍后重试。未使用示例数据替代。",
            http_status=http_status,
            biz_code=code,
        )
    return FuyaoDataError(
        "upstream_error",
        f"扶摇返回错误（HTTP {http_status}，业务 code {biz_code}：{msg}）。未使用示例数据替代。",
        http_status=http_status,
        biz_code=code,
    )


def _request_history(
    thscode: str,
    start: date,
    end: date,
    key: str,
    transport: Transport,
) -> tuple[str, list[dict[str, Any]], Any, str]:
    """单次请求。返回 (status, items, biz_code, biz_msg)。
    status: ok | empty | range_error
    认证/参数/服务错误直接抛 FuyaoDataError。"""
    url = base_url() + HISTORICAL_PATH
    params = {
        "thscode": thscode,
        "interval": "1d",
        "start": date_to_ms(start),
        "end": date_to_ms(end),
    }
    headers = {"X-api-key": key}
    http_status, body = transport(url, params, headers)
    if not isinstance(body, dict):
        raise FuyaoDataError(
            "upstream_error",
            f"扶摇返回了无法解析的响应（HTTP {http_status}）。未使用示例数据替代。",
            http_status=http_status,
        )
    biz_code = body.get("code")
    biz_msg = str(body.get("message") or "")
    # 研究报告 2.3：业务 code 与 HTTP 状态同时检查
    if http_status != 200 or biz_code != 0:
        err = _classify(http_status, biz_code, biz_msg)
        if err.category == "out_of_range" and "5 year" in biz_msg.lower():
            return "range_error", [], biz_code, biz_msg
        if err.category == "out_of_range" and "after end" in biz_msg.lower():
            raise FuyaoDataError(
                "invalid_parameter",
                "起始日期晚于结束日期，请调整研究区间。",
                http_status=http_status,
                biz_code=biz_code if isinstance(biz_code, int) else None,
            )
        raise err
    data = body.get("data") or {}
    items = data.get("item") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        return "empty", [], biz_code, biz_msg
    return "ok", items, biz_code, biz_msg


def parse_items(items: list[dict[str, Any]]) -> pd.DataFrame:
    rows = []
    for it in items:
        if not isinstance(it, dict) or it.get("date_ms") is None:
            continue
        rows.append(
            {
                "date": pd.Timestamp(ms_to_date(it["date_ms"])),
                "open": it.get("open_price"),
                "high": it.get("high_price"),
                "low": it.get("low_price"),
                "close": it.get("close_price"),
                "volume": it.get("volume"),
                "amount": it.get("turnover"),
            }
        )
    df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume", "amount"])
    if df.empty:
        return df
    for c in ("open", "high", "low", "close", "volume", "amount"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"]).drop_duplicates(subset=["date"])
    return df.sort_values("date").reset_index(drop=True)


def _synthetic(thscode: str, start: str, end: str, warnings: list[str]) -> tuple[pd.DataFrame, str, list[str]]:
    df = make_synthetic_ohlc(thscode=thscode or "SYN.ETF")
    df["date"] = pd.to_datetime(df["date"])
    mask = (df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))
    clipped = df.loc[mask].copy()
    if clipped.empty:
        clipped = df.copy()
        warnings.append("示例数据日期与请求区间无交集，已返回完整示例序列")
    clipped.attrs["raw_sha256"] = dataframe_sha256(clipped)
    return clipped, "synthetic", warnings


def _fmt(d: date | pd.Timestamp) -> str:
    return pd.Timestamp(d).strftime("%Y-%m-%d")


def fetch_daily_bars(
    thscode: str,
    start: str,
    end: str,
    price_basis: str = "forward_adjusted",
    use_synthetic: bool = False,
    *,
    transport: Optional[Transport] = None,
    today: Optional[date] = None,
    use_cache: bool = True,
) -> tuple[pd.DataFrame, str, list[str]]:
    """返回 (df, source, warnings)。source 为 fuyao 或 synthetic。

    真实数据模式失败时抛出 FuyaoDataError（不会回退示例数据）。
    """
    warnings: list[str] = []
    thscode = (thscode or "").strip().upper()

    if use_synthetic:
        warnings.append("已按配置使用内置示例数据（非真实行情）")
        return _synthetic(thscode, start, end, warnings)

    key = get_api_key()
    if not key:
        raise FuyaoDataError(
            "missing_key",
            "未配置 FUYAO_API_KEY，无法获取扶摇真实数据。请在本地环境变量中配置 Key 后重启服务，"
            "或勾选「使用内置示例数据」。未使用示例数据替代。",
        )

    try:
        req_start = date.fromisoformat(start)
        req_end = date.fromisoformat(end)
    except ValueError:
        raise FuyaoDataError("invalid_parameter", "日期格式应为 YYYY-MM-DD。")
    if req_start > req_end:
        raise FuyaoDataError("invalid_parameter", "起始日期晚于结束日期，请调整研究区间。")

    if use_cache:
        cached, meta = load_cached_with_meta(thscode, start, end, price_basis)
        if cached is not None and not cached.empty:
            cached["date"] = pd.to_datetime(cached["date"])
            warnings.append("使用本地缓存的扶摇行情")
            warnings.extend(meta.get("warnings", []))
            cached.attrs["raw_sha256"] = dataframe_sha256(cached)
            return cached, "fuyao", warnings
        if meta.get("stale_reason") == "intraday_partial_bar":
            warnings.append("本地日线缓存写于盘中（可能含未收盘的当日 K 线），已过收盘时间，重新拉取完整日线。")

    transport = transport or _http_get
    today = today or beijing_today()
    floor = available_floor(today)

    # 预先收窄：起点早于滚动 5 年可用范围，或窗口超过 5 年
    eff_start = req_start
    pre_notes: list[str] = []
    if eff_start < floor:
        eff_start = floor
    window_floor = minus_years(req_end, 5)
    if eff_start < window_floor:
        eff_start = window_floor
    if eff_start > req_end:
        raise FuyaoDataError(
            "out_of_range",
            f"请求区间 {start} 至 {end} 早于扶摇可获取范围（约近 5 年，当前可用起点约 {floor.isoformat()}），"
            "没有可用数据。请把起始日期调整到可用范围之后。未使用示例数据替代。",
        )
    if eff_start != req_start:
        pre_notes.append(
            f"请求起点 {start} 早于扶摇可获取范围（约近 5 年，当前可用起点约 {floor.isoformat()}）"
            f"或查询窗口超过 5 年，已自动把起点收窄到 {eff_start.isoformat()} 后重新请求。"
        )

    status, items, _, _ = _request_history(thscode, eff_start, req_end, key, transport)

    # 起点仍早于可用范围 → 整个请求空：向后探测可用起点（最多约 45 天，每次 5 天）
    if status in ("empty", "range_error"):
        probe = eff_start
        found = False
        for _ in range(9):
            probe = probe + timedelta(days=5)
            if probe > req_end:
                break
            st, its, _, _ = _request_history(thscode, probe, req_end, key, transport)
            if st == "ok":
                eff_start, items, status, found = probe, its, st, True
                break
        if found:
            pre_notes.append(
                f"起点 {req_start.isoformat()} 早于扶摇可用范围，扶摇对整个请求返回空数据；"
                f"已自动收窄起点到 {eff_start.isoformat()} 重新请求。"
            )
        elif status == "range_error":
            raise FuyaoDataError(
                "out_of_range",
                "扶摇提示查询窗口超出 5 年上限，收窄后仍无数据。请缩短研究区间。未使用示例数据替代。",
            )

    df = parse_items(items) if status == "ok" else pd.DataFrame()
    if not df.empty:
        # 扶摇在请求区间晚于最新数据时可能返回区间外的最近一根 K 线，这里严格裁剪
        df = df[(df["date"] >= pd.Timestamp(req_start)) & (df["date"] <= pd.Timestamp(req_end))]
        df = df.reset_index(drop=True)

    if df.empty:
        if req_end < floor:
            detail = f"请求区间整体早于扶摇可用范围（当前可用起点约 {floor.isoformat()}）"
        elif (req_end - req_start).days < 15:
            detail = "该区间内可能没有交易日，或数据尚未就绪"
        else:
            detail = "该区间没有返回任何日线"
        raise FuyaoDataError(
            "out_of_range" if req_end < floor else "empty_data",
            f"扶摇未返回 {thscode} 在 {start} 至 {end} 的日线数据：{detail}。未使用示例数据替代。",
        )

    actual_first = df["date"].iloc[0]
    actual_last = df["date"].iloc[-1]
    warnings.extend(dict.fromkeys(pre_notes))
    if pd.Timestamp(actual_first) > pd.Timestamp(req_start) + pd.Timedelta(days=10) and not pre_notes:
        warnings.append(
            f"扶摇实际返回的数据起点为 {_fmt(actual_first)}，晚于请求起点 {start}（可能是上市时间或可用范围所致）。"
        )
    if pd.Timestamp(actual_last) < pd.Timestamp(req_end) - pd.Timedelta(days=10):
        warnings.append(
            f"扶摇实际返回的数据终点为 {_fmt(actual_last)}，早于请求终点 {end}。"
        )
    warnings.append(
        f"数据来源：扶摇真实日线（前复权研究口径），实际范围 {_fmt(actual_first)} 至 {_fmt(actual_last)}，共 {len(df)} 条。"
    )

    if use_cache:
        save_cached_with_meta(
            df,
            thscode,
            start,
            end,
            price_basis,
            {"warnings": [w for w in warnings if not w.startswith("使用本地缓存")]},
        )
    df.attrs["raw_sha256"] = dataframe_sha256(df)
    return df, "fuyao", warnings


def fetch_etf_ticker_map(
    *,
    transport: Optional[Transport] = None,
    limit: int = 10000,
) -> dict[str, dict[str, Any]]:
    """拉取 fund-etf 代码表，返回 thscode -> 元信息。

    使用 GET /api/meta/tickers/list?asset_type=fund-etf。
    """
    key = get_api_key()
    if not key:
        raise FuyaoDataError("invalid_key", "未配置 FUYAO_API_KEY，无法拉取 ETF 列表。")
    transport = transport or _http_get
    out: dict[str, dict[str, Any]] = {}
    offset = 0
    while True:
        url = base_url() + TICKER_LIST_PATH
        params = {"asset_type": "fund-etf", "limit": limit, "offset": offset}
        headers = {"X-api-key": key}
        http_status, body = transport(url, params, headers)
        if not isinstance(body, dict):
            raise FuyaoDataError(
                "upstream_error",
                f"扶摇标的列表返回无法解析（HTTP {http_status}）。",
                http_status=http_status,
            )
        biz_code = body.get("code")
        if http_status != 200 or biz_code != 0:
            raise _classify(http_status, biz_code, str(body.get("message") or ""))
        data = body.get("data") or {}
        items = data.get("item") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            break
        for it in items:
            if not isinstance(it, dict):
                continue
            code = str(it.get("thscode") or "").strip().upper()
            if not code:
                continue
            out[code] = {
                "thscode": code,
                "ticker": it.get("ticker"),
                "name": it.get("name") or code,
                "exchange": it.get("exchange"),
                "asset_type": it.get("asset_type"),
                "list_date": it.get("list_date"),
            }
        if len(items) < limit:
            break
        offset += limit
        time.sleep(0.35)
    return out


def fetch_daily_bars_batch(
    thscodes: list[str],
    start: str,
    end: str,
    price_basis: str = "forward_adjusted",
    *,
    transport: Optional[Transport] = None,
    today: Optional[date] = None,
    use_cache: bool = True,
    sleep_s: float = 0.35,
) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """批量拉取 ETF 日线（最多 10 只/次）。返回 {thscode: df} 与警告。

    单只仍走本地缓存；未命中的再批量请求。失败不回退示例数据。
    """
    if len(thscodes) > 10:
        raise ValueError("historical-batch 单次最多 10 个代码，请在上层切片")
    warnings: list[str] = []
    today = today or beijing_today()
    key = get_api_key()
    if not key:
        raise FuyaoDataError("invalid_key", "未配置 FUYAO_API_KEY，无法批量拉取日线。")

    transport = transport or _http_get
    result: dict[str, pd.DataFrame] = {}
    missing: list[str] = []

    for code in thscodes:
        code_u = code.strip().upper()
        if use_cache:
            cached, meta = load_cached_with_meta(code_u, start, end, price_basis)
            if cached is not None and not cached.empty:
                cached = cached.copy()
                cached.attrs["raw_sha256"] = dataframe_sha256(cached)
                result[code_u] = cached
                if meta.get("warnings"):
                    warnings.extend(meta["warnings"])
                warnings.append(f"使用本地缓存：{code_u}")
                continue
            if meta.get("stale_reason") == "intraday_partial_bar":
                warnings.append(f"{code_u} 盘中写入的日线缓存已过收盘时间，重新拉取。")
        missing.append(code_u)

    if not missing:
        return result, warnings

    # 扶摇可用范围裁剪与单只逻辑一致：若请求起点早于 floor，抬到 floor
    floor = available_floor(today)
    req_start = date.fromisoformat(start)
    req_end = date.fromisoformat(end)
    pre_notes: list[str] = []
    if req_start < floor:
        pre_notes.append(
            f"请求起点 {start} 早于扶摇约 5 年可用起点 {floor.isoformat()}，已抬到可用起点。"
        )
        req_start = floor
    if req_end > today:
        req_end = today

    url = base_url() + HISTORICAL_BATCH_PATH
    params = {
        "thscodes": ",".join(missing),
        "interval": "1d",
        "start": date_to_ms(req_start),
        "end": date_to_ms(req_end),
    }
    headers = {"X-api-key": key}

    # 简单限流重试
    body = None
    http_status = 0
    for attempt in range(4):
        http_status, body = transport(url, params, headers)
        if not isinstance(body, dict):
            if attempt < 3:
                time.sleep(0.8 * (attempt + 1) + sleep_s)
                continue
            raise FuyaoDataError(
                "upstream_error",
                f"扶摇批量日线返回无法解析（HTTP {http_status}）。",
                http_status=http_status,
            )
        biz_code = body.get("code")
        if biz_code in RATE_LIMIT_CODES or http_status == 429:
            time.sleep(0.8 * (attempt + 1) + sleep_s)
            continue
        if http_status != 200 or biz_code != 0:
            raise _classify(http_status, biz_code, str(body.get("message") or ""))
        break
    else:
        raise FuyaoDataError("rate_limited", "扶摇批量日线多次触发限流。")

    data = body.get("data") or {}
    groups = data.get("item") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        groups = []

    got_codes = set()
    for g in groups:
        if not isinstance(g, dict):
            continue
        code = str(g.get("thscode") or "").strip().upper()
        items = g.get("item") or []
        if not code:
            continue
        got_codes.add(code)
        df = parse_items(items if isinstance(items, list) else [])
        if df.empty:
            warnings.append(f"{code} 批量接口返回空日线")
            continue
        w = list(pre_notes)
        w.append(
            f"数据来源：扶摇真实日线（前复权研究口径），实际范围 {_fmt(df['date'].iloc[0])} 至 {_fmt(df['date'].iloc[-1])}，共 {len(df)} 条。"
        )
        if use_cache:
            save_cached_with_meta(df, code, start, end, price_basis, {"warnings": w})
        df.attrs["raw_sha256"] = dataframe_sha256(df)
        result[code] = df
        warnings.extend(w)

    for code in missing:
        if code not in got_codes and code not in result:
            warnings.append(f"{code} 未出现在批量响应中（可能不支持或无数据）")

    if sleep_s > 0:
        time.sleep(sleep_s)
    return result, warnings
