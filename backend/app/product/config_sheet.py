"""网格配置单：按最新收盘价重建格线，供今天参考；回测格线只作历史验证对照。

历史回测的锚点是回测窗首日开盘价（无前视，用来检验参数的历史表现）；
但 90 天后价格可能早已离开那套格线。配置单因此用「回测选出的步长与份数」，
以最新收盘价为基准居中重建格线、区间、下一买卖触发价、每格股数与建议底仓。
"""
from __future__ import annotations

from typing import Any, Optional

from backend.app.domain.config import AccountConfig, CostConfig, GridCandidate
from backend.app.domain.types import round_tick
from backend.app.research.candidates import anchored_ratio_lines, pair_net, trade_fee

# 小资金提醒阈值：两边佣金（含滑点）吃掉超过一半毛利，或单格净利不足 20 元
SMALL_CAP_FEE_SHARE = 0.5
SMALL_CAP_MIN_NET = 20.0

BROKER_NOTE = (
    "主流券商网格条件单多采用移动基准（成交后以成交价为新基准），且需手动建底仓，"
    "与本看板固定格线回测存在差异。"
)
BROKER_ALIASES = (
    "不同券商叫法对照：基准价 = 初始基准价 / 触发基准价 / 参考价；"
    "涨跌幅 = 每上涨·每下跌 / 上涨卖出·下跌买入 / 网格间距；"
    "每笔委托数量 = 委托数量 / 单笔数量 / 每格股数；按金额 = 委托金额 / 单笔金额；"
    "价格区间 = 最高价·最低价 / 价格上限·下限 / 网格区间；"
    "回落卖出·反弹买入 = 拐点交易 / 回落确认·反弹确认；倍数委托 = 跨格倍数 / 多倍委托。"
)
BROKER_FORM_TITLE = "券商条件单逐项对照（以国元证券 / 主流券商为例）"
BROKER_SOURCES = [
    {"label": "国元证券条件单功能使用说明（国元点金为全自动条件单）", "url": "http://www.gyzq.com/a/20220401/65136172.html"},
    {"label": "东方财富财富号《一文读懂网格交易条件单》", "url": "https://caifuhao.eastmoney.com/news/20251113143923895751910"},
    {"label": "雪球《网格交易设置详解》（基础项与高级项）", "url": "https://xueqiu.com/3066721722/300599610"},
    {"label": "银河证券网格条件单（到价触发型 / 成交驱动型）", "url": "https://licai.cofool.com/user/guide_view_3503836.html"},
]

ANCHOR_SPLIT_NOTE = (
    "回测锚点是回测窗首日开盘价（仅用于历史验证）；下方配置单已按最新收盘价重算格线，供当前参考。"
)


def _fixed_lines(P0: float, bd: float, sd: float, n_down: int, n_up: int, tick: float) -> list[float]:
    if abs(bd - sd) < 1e-15:
        return anchored_ratio_lines(P0, bd, n_down, n_up, tick)
    lines = [round_tick(P0 / ((1 + bd) ** i), tick) for i in range(n_down, 0, -1)]
    lines.append(round_tick(P0, tick))
    lines += [round_tick(P0 * ((1 + sd) ** i), tick) for i in range(1, n_up + 1)]
    return lines


def _backtest_grid_reference(cand: GridCandidate, current_price: float, anchor_date: str) -> dict[str, Any]:
    lines = sorted(cand.lines)
    nb = next((p for p in sorted(lines, reverse=True) if p < current_price - 1e-9), None)
    ns = next((p for p in lines if p > current_price + 1e-9), None)
    lower, upper = lines[0], lines[-1]
    if current_price < lower - 1e-9:
        pos = "below"
        note = (
            f"当前价 {current_price} 已低于回测格线下轨 {lower}（{current_price / lower - 1:+.1%}），"
            "回测格线今天已没有下一个买点，所以配置单不再沿用回测格线。"
        )
    elif current_price > upper + 1e-9:
        pos = "above"
        note = (
            f"当前价 {current_price} 已高于回测格线上轨 {upper}（{current_price / upper - 1:+.1%}），"
            "回测格线今天已没有下一个卖点，所以配置单不再沿用回测格线。"
        )
    else:
        pos = "inside"
        note = "当前价仍在回测格线区间内；配置单仍按最新收盘价居中重算，便于今天挂单。"
    return {
        "anchor_price": cand.P0,
        "anchor_date": anchor_date,
        "lower": lower,
        "upper": upper,
        "lines": lines,
        "quantity_per_grid": cand.quantity_per_grid,
        "next_buy_price": nb,
        "next_sell_price": ns,
        "position": pos,
        "deviation_vs_anchor": round(current_price / cand.P0 - 1.0, 6) if cand.P0 else None,
        "note": note,
    }


def build_live_candidate(
    cand: GridCandidate,
    current_price: float,
    *,
    buy_delta: Optional[float],
    sell_delta: Optional[float],
    account: Optional[AccountConfig],
    costs: Optional[CostConfig],
) -> tuple[GridCandidate, Optional[str]]:
    """以最新收盘价为基准，用回测选出的步长与切分笔数重建网格（配置单 / 每格利润 / 极端测算共用）。

    返回 (live_cand, live_reason)。重算不可行时 live_reason 为大白话原因，live_cand 退回为
    「最新收盘价格线 + 回测每格份数」，保证页面各卡片仍是同一套份数。
    """
    from backend.app.product.manual_step import build_manual_candidate, humanize_reason

    n_down, n_up = cand.n_down, cand.n_up
    slices = max(n_down + n_up, 1)
    tick = account.tick_size if account is not None else 0.001
    bd = buy_delta if buy_delta is not None else cand.delta
    sd = sell_delta if sell_delta is not None else cand.delta
    P_live = round_tick(float(current_price), tick)
    if account is not None and costs is not None:
        live = build_manual_candidate(P_live, bd, sd, slices, account, costs, atr=cand.atr20)
        if live.feasible:
            return live, None
        reason = humanize_reason(live.rejection_reason, account)
    else:
        reason = None
    lines = _fixed_lines(P_live, bd, sd, n_down, n_up, tick)
    q = cand.quantity_per_grid
    fb = cand.model_copy(
        update={
            "P0": P_live,
            "lines": lines,
            "quantity_per_grid": q,
            "initial_inventory": int(n_up * q),
            "lower_buy_notional": sum(p * q for p in lines[:n_down]),
        }
    )
    return fb, reason


def small_capital_warning(lines: list[float], n_down: int, q: int, costs: Optional[CostConfig]) -> Optional[dict[str, Any]]:
    """基准价附近一格（基准价买入 → 上一格卖出）的毛利与佣金；佣金占比过高或净利过低时给出提醒。"""
    if costs is None or q <= 0 or len(lines) < n_down + 2:
        return None
    info = pair_net(lines[n_down], lines[n_down + 1], q, costs)
    gross = float(info["gross"])
    fees = float(info["fee_buy"] + info["fee_sell"] + info["slip_buy"] + info["slip_sell"])
    net = float(info["net"])
    share = fees / gross if gross > 0 else 1.0
    if share <= SMALL_CAP_FEE_SHARE and net >= SMALL_CAP_MIN_NET:
        return None
    return {
        "gross": round(gross, 2),
        "fees": round(fees, 2),
        "net": round(net, 2),
        "fee_share": round(share, 4),
        "text": (
            f"小资金提醒：每格成交金额较小（每笔约 {q * lines[n_down]:,.0f} 元），"
            f"最低 {costs.min_commission:g} 元佣金会吃掉大部分价差利润——基准价附近一格毛利约 {gross:.2f} 元，"
            f"两边佣金与滑点约 {fees:.2f} 元（占 {share:.0%}），净利约 {net:.2f} 元。"
            "可提高可用资金、减少切分笔数，或确认券商是否免 5 元最低佣金。"
        ),
    }


def build_config_sheet(
    cand: GridCandidate,
    *,
    anchor_date: str,
    current_price: float,
    current_price_date: str,
    window_end: Optional[str] = None,
    chip: Optional[dict[str, Any]] = None,
    buffer_pct: float = 0.03,
    buy_delta: Optional[float] = None,
    sell_delta: Optional[float] = None,
    asymmetric: bool = False,
    budget: float = 100_000,
    trend_label: str | None = None,
    etf_name: Optional[str] = None,
    etf_code: Optional[str] = None,
    account: Optional[AccountConfig] = None,
    costs: Optional[CostConfig] = None,
    user_holdings: Optional[int] = None,
    available_cash: Optional[float] = None,
    mode_label: Optional[str] = None,
    live_candidate: Optional[tuple[GridCandidate, Optional[str]]] = None,
) -> dict[str, Any]:
    """cand 是回测选出的候选（锚点 = 回测窗首日开盘）；配置单按 current_price 重建格线。"""
    n_down, n_up = cand.n_down, cand.n_up
    slices = max(n_down + n_up, 1)
    tick = account.tick_size if account is not None else 0.001
    bd = buy_delta if buy_delta is not None else cand.delta
    sd = sell_delta if sell_delta is not None else cand.delta
    cur = float(current_price)
    P_live = round_tick(cur, tick)

    if live_candidate is None:
        live_candidate = build_live_candidate(
            cand, cur, buy_delta=bd, sell_delta=sd, account=account, costs=costs
        )
    live, live_reason = live_candidate
    lines = list(live.lines)
    q = int(live.quantity_per_grid)
    stress = {
        "stress_price": live.stress_price,
        "stress_loss": live.stress_loss,
        "stress_loss_rate": live.stress_loss_rate,
    }
    live_feasible = live_reason is None

    next_buy = lines[n_down - 1] if n_down >= 1 else None
    next_sell = lines[n_down + 1] if len(lines) > n_down + 1 else None
    lower, upper = lines[0], lines[-1]
    band_low = round_tick(lower * (1 - buffer_pct), tick)
    band_high = round_tick(upper * (1 + buffer_pct), tick)
    suggested_inv = int(n_up * q)

    # 状态文案：如实描述，不写「可按建议仓位建仓」之类的指令
    if not live_feasible:
        entry_status = "check"
        entry_label = f"按最新收盘价重算时未通过可行性检查（{live_reason}），请调整预算或步长后再参考"
    elif next_buy is None or next_sell is None:
        entry_status = "check"
        entry_label = "重算后缺少下一买入或卖出价，请核对参数"
    else:
        base = f"已按最新收盘价 {P_live} 居中重算格线：下一买入 {next_buy} / 下一卖出 {next_sell}，下方 {n_down} 格、上方 {n_up} 格"
        if chip and chip.get("stance") == "偏上":
            entry_status = "light"
            entry_label = base + "；价格相对筹码中枢偏高，若参考建议轻仓、分批"
        elif chip and chip.get("stance") == "偏下":
            entry_status = "favorable"
            entry_label = base + "；价格相对筹码中枢偏低，可作为分批建仓的观察点"
        else:
            entry_status = "normal"
            entry_label = base

    backtest_grid = _backtest_grid_reference(cand, cur, anchor_date)

    # 用户已有持仓 / 可用资金：保留建议底仓，另列差额，如实核算
    holdings_info: Optional[dict[str, Any]] = None
    held_qty = int(user_holdings) if user_holdings is not None and user_holdings > 0 else 0
    # 最大持仓：默认 = 建议底仓 + 下方各格；已有持仓超过建议底仓时按「保留全部现有持仓 + 下方各格」给，避免低于现有持仓被券商拒单
    max_pos = max(suggested_inv, held_qty) + n_down * q
    if user_holdings is not None and user_holdings >= 0:
        gap = int(user_holdings) - suggested_inv
        if gap < 0:
            gap_label = f"需补建 {-gap} 份底仓"
        elif gap > 0:
            gap_label = (
                f"比建议底仓多 {gap} 份。若保留全部现有持仓并继续向下挂 {n_down} 格，最大持仓需设为 {max_pos} 份；"
                f"若不打算继续加仓，可先减仓到建议底仓 {suggested_inv} 份，或把最大持仓设为当前持仓 {int(user_holdings)} 份"
            )
        else:
            gap_label = "与建议底仓一致"
        holdings_info = {
            "user_holdings": int(user_holdings),
            "suggested": suggested_inv,
            "gap": gap,
            "label": gap_label,
            "max_position": max_pos,
        }

    cash_plan: Optional[dict[str, Any]] = None
    cash_basis = available_cash if available_cash is not None and available_cash > 0 else None
    if cash_basis is not None and costs is not None and q > 0:
        held = int(user_holdings) if user_holdings is not None and user_holdings > 0 else 0
        need_base_qty = max(0, suggested_inv - held)
        need_base = need_base_qty * P_live + (trade_fee(need_base_qty * P_live, costs, "buy") if need_base_qty else 0.0)
        remaining = float(cash_basis) - need_base
        affordable = 0
        spent = 0.0
        for p in sorted(lines[:n_down], reverse=True):
            c = q * p + trade_fee(q * p, costs, "buy")
            if spent + c <= remaining + 1e-9:
                spent += c
                affordable += 1
            else:
                break
        if held > suggested_inv:
            head = (
                f"你已有 {held} 份，多于建议底仓 {suggested_inv} 份，不用补底仓；"
                f"若保留全部现有持仓并继续向下挂 {n_down} 格，最大持仓需设为 {max_pos} 份，"
            )
            if affordable < n_down:
                note = head + f"可用资金只够下方 {affordable}/{n_down} 格买入，更低的格将无钱可买。"
            else:
                note = head + f"可用资金可覆盖下方全部 {n_down} 格买入。"
            note += f"若不打算继续加仓，可先减仓，或把最大持仓设为当前持仓 {held} 份（此时下跌不再买入）。"
        elif remaining < 0:
            note = f"可用资金 {cash_basis:,.0f} 元不够补建底仓（约需 {need_base:,.0f} 元），建议减少每格份数或先不补底仓。"
        elif affordable < n_down:
            note = f"补建底仓约需 {need_base:,.0f} 元，剩余资金只够下方 {affordable}/{n_down} 格买入，更低的格将无钱可买。"
        else:
            note = f"补建底仓约需 {need_base:,.0f} 元，剩余资金可覆盖下方全部 {n_down} 格买入。"
        cash_plan = {
            "available_cash": float(cash_basis),
            "base_buy_qty": need_base_qty,
            "base_buy_cost": round(need_base, 2),
            "remaining_after_base": round(remaining, 2),
            "affordable_buy_grids": affordable,
            "buy_grids": n_down,
            "lower_grids_cost": round(sum(q * p + trade_fee(q * p, costs, "buy") for p in lines[:n_down]), 2),
            "max_position": max_pos,
            "note": note,
        }

    sym = abs(bd - sd) <= 1e-12
    broker_form = build_broker_form(
        etf_name=etf_name,
        etf_code=etf_code,
        P_live=P_live,
        price_date=current_price_date,
        bt_anchor=cand.P0,
        anchor_date=anchor_date,
        bd=bd,
        sd=sd,
        band_low=band_low,
        band_high=band_high,
        q=q,
        next_buy=next_buy,
        next_sell=next_sell,
        suggested_inv=suggested_inv,
        n_down=n_down,
        holdings_info=holdings_info,
        settlement=(account.settlement.value if account is not None else None),
        max_pos=max_pos,
    )
    small_cap = small_capital_warning(lines, n_down, q, costs) if live_feasible else None
    settlement_value = account.settlement.value if account is not None else None
    sheet = {
        "title": "网格配置单",
        "framing": (
            "步长与份数来自回测窗内按首日开盘锚点、中性双路径平均选出的超额 Alpha 较高组合"
            "（步长按窗前 ATR×最多 2 倍定尺度）；格线已按最新收盘价重建"
        ),
        "price_type": "按百分比",
        "basis": "latest_close",
        "anchor_price": P_live,
        "anchor_date": current_price_date,
        "anchor_field": "latest_close",
        "anchor_window_start": anchor_date,
        "anchor_window_end": window_end,
        "anchor_label": _anchor_label(anchor_date, window_end),
        "anchor_split_note": ANCHOR_SPLIT_NOTE,
        "anchor_note": (
            f"配置单基准价 {P_live} = 最新收盘价（{current_price_date}）。"
            f"回测锚点 {cand.P0} 是回测窗首根 K 线（{anchor_date}）开盘价，仅用于历史验证"
            f"（回测窗 {_anchor_label(anchor_date, window_end)}）。"
        ),
        "broker_note": BROKER_NOTE,
        "grid_step": {
            "buy_pct": round(bd * 100, 4),
            "sell_pct": round(sd * 100, 4),
            "asymmetric": asymmetric or not sym,
            "note": (
                "对称网格：买入/卖出步长相同。"
                if sym
                else "非对称网格：按回测窗开始前的趋势（窗前收盘相对窗前 20 日均线）调整买卖步长。"
            ),
        },
        "next_buy_price": next_buy,
        "next_sell_price": next_sell,
        "current_price": cur,
        "current_price_date": current_price_date,
        "entry_status": entry_status,
        "entry_label": entry_label,
        "in_normal_range": bool(live_feasible and next_buy is not None and next_sell is not None),
        "live_feasible": live_feasible,
        "live_reason": live_reason,
        "quantity_per_grid": q,
        "backtest_quantity_per_grid": cand.quantity_per_grid,
        "max_position": max_pos,
        "small_capital_warning": small_cap,
        "mode_label": mode_label,
        "settlement": settlement_value,
        "suggested_initial_inventory": suggested_inv,
        "fund_slices": slices,
        "price_band": {
            "lower": lower,
            "upper": upper,
            "buffer_pct": buffer_pct,
            "band_low": band_low,
            "band_high": band_high,
            "note": "股价超出缓冲后的波动区间时，需停止网格交易，防破网。",
        },
        "lines": [
            {
                "index": i - n_down,
                "price": p,
                "pct_vs_anchor": round(p / P_live - 1.0, 6) if P_live else None,
                "role": ("anchor" if i == n_down else ("buy_level" if i < n_down else "sell_level")),
            }
            for i, p in enumerate(lines)
        ],
        "backtest_grid": backtest_grid,
        "broker_form": broker_form,
        "holdings": holdings_info,
        "cash_plan": cash_plan,
        "stress": stress,
        "budget": budget,
        "limitations": [
            "配置单是研究输出，需在券商 APP 自行下单；本工具不自动交易。",
            "历史窗口内 Alpha 较高不代表未来仍然有效；单边行情下网格可能跑输持有。",
            BROKER_NOTE,
        ],
    }
    if holdings_info is not None:
        sheet["user_current_holdings"] = holdings_info["user_holdings"]
    sheet["copy_text"] = _format_copy_text(
        etf_name=etf_name,
        etf_code=etf_code,
        P_live=P_live,
        price_date=current_price_date,
        bt_anchor=cand.P0,
        anchor_date=anchor_date,
        bd=bd,
        sd=sd,
        next_buy=next_buy,
        next_sell=next_sell,
        entry_label=entry_label,
        qty=q,
        slices=slices,
        band_low=band_low,
        band_high=band_high,
        suggested_inv=suggested_inv,
        holdings_info=holdings_info,
        broker_form=broker_form,
        mode_label=mode_label,
        settlement=settlement_value,
        small_cap_text=(small_cap or {}).get("text"),
    )
    if chip:
        sheet["chip_center"] = chip
    if trend_label:
        sheet["trend_label"] = trend_label
    return sheet


def _anchor_label(start: str, end: Optional[str]) -> str:
    s = (start or "")[:10]
    e = (end or "")[:10]
    return f"{s} ~ {e}" if e and e != s else s


def _etf_identity_line(etf_name: Optional[str], etf_code: Optional[str]) -> str:
    name = (etf_name or "").strip()
    code = (etf_code or "").strip()
    if name and code and name != code:
        return f"标的：{name}（{code}）"
    if name:
        return f"标的：{name}"
    if code:
        return f"标的：{code}"
    return ""


def _format_copy_text(
    *,
    etf_name: Optional[str],
    etf_code: Optional[str],
    P_live: float,
    price_date: str,
    bt_anchor: float,
    anchor_date: str,
    bd: float,
    sd: float,
    next_buy: Optional[float],
    next_sell: Optional[float],
    entry_label: str,
    qty: int,
    slices: int,
    band_low: float,
    band_high: float,
    suggested_inv: int,
    holdings_info: Optional[dict[str, Any]] = None,
    broker_form: Optional[dict[str, Any]] = None,
    mode_label: Optional[str] = None,
    settlement: Optional[str] = None,
    small_cap_text: Optional[str] = None,
) -> str:
    out = ["【ETF网格罗盘配置单】按最新收盘价重建格线（步长与份数来自历史回测）"]
    ident = _etf_identity_line(etf_name, etf_code)
    if ident:
        out.append(ident)
    meta = []
    if mode_label:
        meta.append(f"模式：{mode_label}")
    if settlement in ("T+0", "T+1"):
        meta.append(
            f"交收规则：{settlement}（" + ("当天买入可当天卖" if settlement == "T+0" else "当天买入的份额次日才能卖") + "）"
        )
    if meta:
        out.append("；".join(meta))
    out.extend([
        "涨跌类型：按百分比",
        f"波段基准价：{P_live}（最新收盘价，{str(price_date)[:10]}）",
        f"网格步长：买入 {bd*100:.2f}% / 卖出 {sd*100:.2f}%",
        f"下一次买入价：< {next_buy if next_buy is not None else '—'}",
        f"下一次卖出价：> {next_sell if next_sell is not None else '—'}",
        f"状态：{entry_label}",
        f"每次买卖数量：{qty} 份；资金约切分为 {slices} 笔",
        f"建议初始底仓：{suggested_inv} 份",
    ])
    if holdings_info is not None:
        out.append(f"你当前持仓：{holdings_info['user_holdings']} 份；{holdings_info['label']}")
    if small_cap_text:
        out.append(small_cap_text)
    out.extend([
        f"价格波动区间（含缓冲）：{band_low} ~ {band_high}",
        f"回测锚点：{bt_anchor}（回测窗首日 {str(anchor_date)[:10]} 开盘价，仅用于历史验证）",
        "提示：" + BROKER_NOTE,
    ])
    if broker_form:
        out.append("")
        out.append("【" + broker_form["title"] + "】")
        for i, f in enumerate(broker_form["fields"], 1):
            line = f"{i}. {f['field']}：{f['value']}"
            if f.get("copy_note"):
                line += f"（{f['copy_note']}）"
            out.append(line)
        out.append(broker_form["aliases"])
    out.append("说明：历史回测不代表未来表现；请独立核验费用与交易规则。")
    return "\n".join(out)


def _money(x: float) -> str:
    return f"{x:,.0f}"


def build_broker_form(
    *,
    etf_name: Optional[str],
    etf_code: Optional[str],
    P_live: float,
    price_date: str,
    bt_anchor: float,
    anchor_date: str,
    bd: float,
    sd: float,
    band_low: float,
    band_high: float,
    q: int,
    next_buy: Optional[float],
    next_sell: Optional[float],
    suggested_inv: int,
    n_down: int,
    holdings_info: Optional[dict[str, Any]] = None,
    settlement: Optional[str] = None,
    max_pos: Optional[int] = None,
) -> dict[str, Any]:
    """把配置单参数逐项对应到券商 App 网格条件单表单（字段名参考国元证券与东财 / 银河 / 华泰 / 同花顺等公开说明）。

    每项：field = 表单输入框（常见叫法），value = 照填的值，note = 为什么这么填 / 与回测的差异。
    """
    name = (etf_name or "").strip()
    code = (etf_code or "").strip()
    bare = code.split(".")[0] if code else ""
    symbol = f"{name}（{bare or code}）" if name and (bare or code) and name != code else (name or code or "—")
    amt_mid = q * P_live
    amt_buy = q * next_buy if next_buy else None
    amt_sell = q * next_sell if next_sell else None
    inv_amt = suggested_inv * P_live
    held = int(holdings_info["user_holdings"]) if holdings_info is not None else 0
    if max_pos is None:
        max_pos = max(suggested_inv, held) + n_down * q
    if held > suggested_inv:
        pos_value = f"最大持仓 {max_pos} 份（= 你现有 {held} + 下方 {n_down} 格 × {q}）；最小底仓留空或 0"
        pos_note = (
            f"你现有持仓 {held} 份已超过建议底仓 {suggested_inv} 份：若保留全部现有持仓并继续向下挂 {n_down} 格，"
            f"最大持仓需设为 {max_pos} 份，否则券商会因持仓已达上限拒绝买入。"
            f"若不打算继续加仓，可先减仓到 {suggested_inv} 份，或把最大持仓设为当前持仓 {held} 份（下跌时不再买入）。"
        )
    else:
        pos_value = f"最大持仓 {max_pos} 份；最小底仓留空或 0"
        pos_note = f"最大持仓 = 建议底仓 {suggested_inv} + 下方 {n_down} 格 × {q}，单边下跌时防止越买越多。"
    if holdings_info is not None:
        gap = int(holdings_info["gap"])
        if gap < 0:
            inv_value = f"建议 {suggested_inv} 份（约 {_money(inv_amt)} 元）；你已有 {holdings_info['user_holdings']} 份，还差 {-gap} 份（约 {_money(-gap * P_live)} 元），需先手动买入"
        elif gap > 0:
            inv_value = f"建议 {suggested_inv} 份；你已有 {holdings_info['user_holdings']} 份，多出 {gap} 份，不用再买（多出部分不在网格计划内）"
        else:
            inv_value = f"建议 {suggested_inv} 份；你已有 {holdings_info['user_holdings']} 份，正好够，不用再买"
    else:
        inv_value = f"{suggested_inv} 份（按最新收盘价约 {_money(inv_amt)} 元），先手动买入"
    sym = abs(bd - sd) <= 1e-12
    t1_note = "T+1 品种当天买入的份额次日才能卖。" if settlement == "T+1" else ("T+0 品种当天买入可当天卖。" if settlement == "T+0" else "")
    fields = [
        {
            "key": "symbol", "group": "基础设置", "field": "交易标的 / 证券代码",
            "value": symbol, "copy_note": None,
            "note": "搜索代码选中这只 ETF；条件单类型选「网格交易」（到价触发型即可，有成交驱动型也可）。",
        },
        {
            "key": "base_price", "group": "基础设置", "field": "初始基准价（触发基准价）",
            "value": f"{P_live}（手动输入）",
            "copy_note": f"= {str(price_date)[:10]} 最新收盘价，不是回测锚点 {bt_anchor}",
            "note": (
                f"选「手动输入 / 指定价格」填 {P_live}。回测锚点 {bt_anchor} 是回测窗首日（{str(anchor_date)[:10]}）开盘价，"
                "只用于检验历史表现，今天不要填它。若券商默认取「最新价」，开盘后会与收盘价略有不同，以手动输入为准。"
            ),
        },
        {
            "key": "price_range", "group": "基础设置", "field": "价格区间（最低价 ~ 最高价）",
            "value": f"{band_low} ~ {band_high}", "copy_note": "超出后选暂停/休眠",
            "note": "部分券商在高级设置里叫「价格上限 / 价格下限」；超出区间后建议选「暂停（休眠）」，不要选自动清仓。",
        },
        {
            "key": "rise_fall", "group": "基础设置", "field": "涨跌类型与幅度（每下跌买入 / 每上涨卖出）",
            "value": f"按百分比：每下跌 {bd*100:.2f}% 买入，每上涨 {sd*100:.2f}% 卖出",
            "copy_note": None if sym else "非对称：买卖幅度不同，分别填写",
            "note": (
                "选「按比例（%）」而不是「按金额（元）」。"
                + ("买卖幅度相同。" if sym else "本配置为非对称网格：下跌买入与上涨卖出填不同的百分比。")
                + f"首个触发价约为：跌到 {next_buy} 买、涨到 {next_sell} 卖。"
            ),
        },
        {
            "key": "qty", "group": "基础设置", "field": "每笔委托数量（按数量填）",
            "value": f"{q} 股（份）", "copy_note": f"买卖相同，{q} 是 100 的整数倍",
            "note": "买入、卖出都填同一个数量；若券商分开填「买入数量 / 卖出数量」，两个都填这个数。",
        },
        {
            "key": "amount", "group": "基础设置", "field": "每笔委托金额（按金额填的券商）",
            "value": f"约 {_money(amt_mid)} 元" + (f"（买入格约 {_money(amt_buy)} 元 / 卖出格约 {_money(amt_sell)} 元）" if amt_buy and amt_sell else ""),
            "copy_note": "只支持按金额时才用",
            "note": "券商按「金额 ÷ 委托价」换算股数，换算出的股数不是 100 的整数倍可能会委托失败或被取整；能按数量填就按数量填。",
        },
        {
            "key": "init_position", "group": "建仓", "field": "初始底仓（创建条件单前手动买入）",
            "value": inv_value, "copy_note": None,
            "note": "网格条件单一般不会自动帮你一次性建好底仓，需要先用普通委托买入；没有底仓时上涨卖出会因持仓不足而失败。" + t1_note,
        },
        {
            "key": "position_limits", "group": "高级设置", "field": "最大持仓 / 最小底仓（选填）",
            "value": pos_value,
            "copy_note": None,
            "note": pos_note,
        },
        {
            "key": "order_price", "group": "高级设置", "field": "委托价格",
            "value": "限价：买入用「卖一」、卖出用「买一」（对手价），或「最新价」",
            "copy_note": "不要用市价",
            "note": "回测按每笔 1 跳滑点估算，对手价最接近这个假设；市价买入可能按涨停价冻结资金。",
        },
        {
            "key": "rebound", "group": "高级设置", "field": "回落卖出 / 反弹买入（拐点交易）",
            "value": "关闭", "copy_note": "保持与回测一致",
            "note": "回测按触到格线即成交；开启拐点后要等回落/反弹才委托，成交价与次数会和回测不同。",
        },
        {
            "key": "multiple", "group": "高级设置", "field": "倍数委托（跨多格时按格数倍数委托）",
            "value": "有此选项就开启，没有保持默认", "copy_note": None,
            "note": "跳空一次跨过多格时，回测按跨过的格数一次成交多份；开启倍数委托最接近这个处理。",
        },
        {
            "key": "base_update", "group": "高级设置", "field": "成交后基准价更新",
            "value": "按券商默认（成交价或触发价更新）", "copy_note": None,
            "note": BROKER_NOTE,
        },
        {
            "key": "validity", "group": "高级设置", "field": "有效期",
            "value": "选长期有效或券商允许的最长期限", "copy_note": "到期需重新创建",
            "note": "多数券商条件单有最长期限，到期后要按当天最新收盘价重新生成配置单再建。",
        },
    ]
    return {
        "title": BROKER_FORM_TITLE,
        "fields": fields,
        "aliases": BROKER_ALIASES,
        "sources": BROKER_SOURCES,
        "disclaimer": "各券商表单字段名与选项以 App 实际界面为准；本对照按公开说明整理，不代表任何券商。",
    }
