"""产品口径指标：ROIC、资金利用率、全账户收益、基准、超额 Alpha、跑赢满仓天数占比、网格净贡献。"""
from __future__ import annotations

from typing import Any, Optional

from backend.app.domain.types import AccountState


# 选参时「价格停留在网格区间内」的最低时间占比；低于它的候选只在没有任何达标候选时才兜底使用
IN_BAND_MIN_RATIO = 0.50


def in_band_ratio_of(prices: list[float], lower: float, upper: float) -> float:
    """窗口内收盘价落在 [lower, upper] 内的 K 线占比（0..1，4 位小数）。"""
    n = len(prices)
    if n == 0 or lower is None or upper is None:
        return 0.0
    hit = sum(1 for p in prices if lower <= float(p) <= upper)
    return round(hit / n, 4)


def _idle_of_single_path(state: AccountState) -> tuple[float, float]:
    """单条路径：日终持仓为 0 的 K 线占比、最长连续空仓 K 线占比。"""
    n = len(state.daily)
    if n == 0:
        return 0.0, 0.0
    idle = 0
    best = cur = 0
    for d in state.daily:
        if int(d.quantity) == 0:
            idle += 1
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return idle / n, best / n


def idle_stats(state: AccountState) -> tuple[float, float]:
    """(空仓占比, 最长连续空仓占比)。双路径平均的状态直接用各路径分别算好后取平均的结果，
    不用「平均持仓是否为 0」来判定（两条路径一条空仓一条持仓时，平均持仓不为 0）。"""
    if state.idle_cash_ratio is not None and state.max_idle_streak_ratio is not None:
        return float(state.idle_cash_ratio), float(state.max_idle_streak_ratio)
    return _idle_of_single_path(state)


def band_idle_metrics(
    state: AccountState, prices: list[float], lower: Optional[float], upper: Optional[float]
) -> dict[str, Any]:
    """网内时间占比 / 空仓时间占比 / 最长连续空仓占比，供选参、详情页与榜单共用。"""
    idle, streak = idle_stats(state)
    n = len(state.daily)
    out: dict[str, Any] = {
        "idle_cash_ratio": round(idle, 4),
        "max_idle_streak_ratio": round(streak, 4),
        "max_idle_streak_bars": int(round(streak * n)),
    }
    if lower is not None and upper is not None:
        out["in_band_ratio"] = in_band_ratio_of(prices, float(lower), float(upper))
    return out


IN_BAND_FALLBACK_TEXT = (
    "这个窗口走势偏单边，没有任何一组参数能让价格有一半以上的时间停在网格区间内，"
    "当前参数是兜底选择：窗口里大部分时间价格在网格之外，网格较少参与。"
)
IN_BAND_LOW_TEXT = "价格有超过一半的时间在网格区间之外，这段时间网格基本不成交，回测表现主要来自区间内的那部分时间。"


def in_band_warning(ratio: Optional[float], fallback: bool) -> Optional[dict[str, Any]]:
    """网内占比不足 50%（或选参走了兜底）时的提示；达标返回 None。"""
    if ratio is None:
        return None
    if fallback:
        return {"level": "warn", "code": "in_band_fallback", "text": IN_BAND_FALLBACK_TEXT}
    if float(ratio) < IN_BAND_MIN_RATIO:
        return {"level": "warn", "code": "in_band_low", "text": IN_BAND_LOW_TEXT}
    return None


def capital_used_series(state: AccountState) -> list[float]:
    """每日实际投入资金 ≈ 持仓市值 +（初始预算中已占用、相对「闲置现金」的部分）。

    闲置现金定义为：日终现金中超过「下方待买槽位所需名义金额粗估」之外的部分较难逐日还原，
    因此采用更可复算的定义：

      capital_used_t = quantity_t * mark_price_t + max(0, initial_equity - cash_t - quantity_t * mark_price_t)
                     = initial_equity - idle_cash_t

    其中 idle_cash_t = cash_t（全部日终现金视为未投入网格的闲置资金口径过于宽松）。

    产品口径（与手册数字关系一致：全账户 ≈ ROIC × 利用率）：
      capital_used_t = initial_equity - cash_t   若 cash 为「未占用现金」
    但初始化后 cash 已扣除底仓，后续买入再扣减。更稳妥：

      invested_t = quantity_t * mark_price_t
      peak_invested = max(invested_t)
      另加上方/下方网格预留：用 initial_equity - min(cash_t) 作为「峰值占用资金」

    最终采用：
      capital_used = max_t (initial_equity - cash_t)
      即峰值「已离开现金账户、进入持仓或其他占用」的资金。
      若全程无交易且底仓固定，约等于初始底仓成本。
    """
    out = []
    v0 = state.initial_equity
    for d in state.daily:
        used = max(0.0, v0 - d.cash)
        # 持仓市值也可能因上涨超过「成本占用」；取两者较大，避免 ROIC 分母过小失真
        invested_mkt = d.quantity * d.mark_price
        out.append(max(used, invested_mkt))
    return out


def product_return_metrics(state: AccountState, buy_hold_final: float) -> dict[str, Any]:
    """从账户状态计算产品页指标。"""
    v0 = state.initial_equity
    if not state.daily or v0 <= 0:
        return {
            "full_account_return": 0.0,
            "roic": 0.0,
            "capital_utilization": 0.0,
            "capital_used": 0.0,
            "grid_pnl": 0.0,
            "benchmark_return": 0.0,
            "alpha": 0.0,
            "win_rate": None,
            "win_days": 0,
            "total_days": 0,
            "definitions": _definitions(),
        }

    final = state.daily[-1].equity
    grid_pnl = final - v0
    full_account_return = grid_pnl / v0

    used_series = capital_used_series(state)
    capital_used = max(used_series) if used_series else 0.0
    # 下限：至少用初始底仓成本，避免除零
    if capital_used < 1e-6:
        capital_used = max(v0 - state.initial_cash_after_setup, 1.0)
    capital_utilization = min(1.0, capital_used / v0)
    roic = grid_pnl / capital_used if capital_used > 0 else 0.0

    bh_ret = buy_hold_final / v0 - 1.0 if v0 else 0.0
    alpha = full_account_return - bh_ret

    # 跑赢满仓天数占比（旧称胜率）需要价格路径，由 enrich_metrics_with_prices 计算
    win_days, total_days, win_rate = _win_rate_vs_buyhold(state, buy_hold_path_returns(state, buy_hold_final))

    return {
        "full_account_return": round(full_account_return, 6),
        "roic": round(roic, 6),
        "capital_utilization": round(capital_utilization, 6),
        "capital_used": round(capital_used, 2),
        "grid_pnl": round(grid_pnl, 2),
        "benchmark_return": round(bh_ret, 6),
        "benchmark_final": round(buy_hold_final, 2),
        "alpha": round(alpha, 6),
        "final_equity": round(final, 2),
        "win_rate": None if win_rate is None else round(win_rate, 6),
        "win_days": win_days,
        "total_days": total_days,
        "definitions": _definitions(),
    }


def buy_hold_path_returns(state: AccountState, buy_hold_final: float) -> list[float]:
    """用首末关系近似构造买持累计收益路径：按价格比例缩放。

    更精确做法需要原始价格序列；调用方若提供 price 路径应改用 compute_win_rate_with_prices。
    这里返回空列表作为占位，真正胜率在 compute_win_rate_with_prices 中算。
    """
    del buy_hold_final
    return []


def compute_win_rate_with_prices(
    state: AccountState,
    prices: list[float],
    budget: float,
    lot: int = 100,
    *,
    open0: Optional[float] = None,
    costs: Any = None,
) -> tuple[int, int, Optional[float]]:
    """跑赢满仓天数占比 = 回测期内「网格累计收益率 > 满仓持有累计收益率」的天数 / 总天数。

    满仓持有与基准同口径：首日开盘价（open0，缺省退回首日收盘）尽量满仓买入，扣同一套佣金与滑点。
    这不是单笔交易胜率。
    """
    from backend.app.backtest.benchmark import buy_hold_position

    if not state.daily or not prices or len(prices) != len(state.daily) or budget <= 0:
        return 0, 0, None
    p0 = float(open0) if open0 is not None and open0 > 0 else float(prices[0])
    q, cash, _px = buy_hold_position(p0, budget, lot, costs)
    if q <= 0:
        return 0, len(state.daily), None
    v0 = state.initial_equity
    win = 0
    for i, d in enumerate(state.daily):
        bh_eq = cash + q * prices[i]
        grid_ret = d.equity / v0 - 1.0
        bh_ret = bh_eq / budget - 1.0
        if grid_ret > bh_ret:
            win += 1
    n = len(state.daily)
    return win, n, win / n if n else None


def _win_rate_vs_buyhold(state: AccountState, _unused) -> tuple[int, int, Optional[float]]:
    # 无价格路径时无法精确算胜率
    del _unused
    return 0, len(state.daily), None


def _definitions() -> dict[str, str]:
    return {
        "roic": "ROIC = 网格收益金额 / 实际投入资金；实际投入资金取回测期内 max(初始权益−日终现金, 持仓市值) 的峰值。",
        "full_account_return": "全账户收益率 = (期末权益 − 初始权益) / 初始权益，含闲置现金。",
        "capital_utilization": "资金利用率 = 实际投入资金 / 初始权益。",
        "benchmark_return": "基准 = 回测首日按开盘价尽量满仓买入（扣同一套佣金与滑点）后持有不动的收益率。",
        "alpha": "超额 Alpha = 全账户收益率 − 基准收益率。",
        "win_rate": "跑赢满仓天数占比 = 回测期内网格累计收益率高于满仓持有累计收益率的天数占比；不是单笔交易胜率。",
        "static_base_return": "静态底仓收益率 = 用与网格相同的初始底仓（首日开盘按同口径费用与滑点买入）持有到期末、其余现金不动的全账户收益率。",
        "in_band_ratio": "网内时间占比 = 回测窗内收盘价落在网格区间 [最低格线, 最高格线] 内的 K 线占比。",
        "idle_cash_ratio": "空仓时间占比 = 回测窗内日终持仓为 0 的 K 线占比（双路径各自计算后取平均）。",
        "grid_net_contribution": "网格净贡献 = 网格全账户收益率 − 静态底仓收益率，即网格买卖操作本身多赚 / 少赚的部分。",
        "holding_effect": "仓位效应（少持仓抗跌 / 少持仓少涨）= 静态底仓收益率 − 满仓基准收益率。超额 Alpha = 仓位效应 + 网格净贡献。",
    }


def enrich_metrics_with_prices(
    base: dict[str, Any],
    state: AccountState,
    prices: list[float],
    budget: float,
    lot: int = 100,
    *,
    open0: Optional[float] = None,
    costs: Any = None,
    lower: Optional[float] = None,
    upper: Optional[float] = None,
) -> dict[str, Any]:
    """补充跑赢满仓天数占比，「静态底仓 / 网格净贡献 / 仓位效应」拆解，以及网内 / 空仓时间占比。

    lower / upper 为网格最低、最高格线；缺省时只给空仓占比。"""
    win_days, total_days, win_rate = compute_win_rate_with_prices(
        state, prices, budget, lot, open0=open0, costs=costs
    )
    out = dict(base)
    out["win_days"] = win_days
    out["total_days"] = total_days
    out["win_rate"] = None if win_rate is None else round(win_rate, 6)
    out["outperform_days_ratio"] = out["win_rate"]
    out.update(band_idle_metrics(state, prices, lower, upper))
    v0 = state.initial_equity or budget
    if prices and v0 > 0:
        init_qty = int(state.initial_inventory_qty or 0)
        static_final = float(state.initial_cash_after_setup) + init_qty * float(prices[-1])
        static_ret = static_final / v0 - 1.0
        far = float(out.get("full_account_return") or 0.0)
        bench = float(out.get("benchmark_return") or 0.0)
        out["static_base_final"] = round(static_final, 2)
        out["static_base_return"] = round(static_ret, 6)
        out["static_base_qty"] = init_qty
        out["grid_net_contribution"] = round(far - static_ret, 6)
        out["holding_effect"] = round(static_ret - bench, 6)
    return out
