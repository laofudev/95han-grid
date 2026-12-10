"""优选网格配置单：可一键复制到券商条件单的参数摘要。"""
from __future__ import annotations

from typing import Any, Optional

from backend.app.domain.config import GridCandidate
from backend.app.domain.types import round_tick
from backend.app.product.chip_center import estimate_chip_center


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
) -> dict[str, Any]:
    """由候选网格生成配置单。

    对称网格：买入/卖出步长均为 cand.delta。
    非对称：若提供 buy_delta/sell_delta，仅写入配置单展示；系统优选默认仍为对称
    （内核等比网格用单一 δ；真正非对称步长需另行建格，见 limitations）。
    """
    lines = list(cand.lines)
    n_down, n_up, q = cand.n_down, cand.n_up, cand.quantity_per_grid
    P0 = cand.P0
    tick = 0.001

    bd = buy_delta if buy_delta is not None else cand.delta
    sd = sell_delta if sell_delta is not None else cand.delta

    # 下一买/卖：相对「当前价」最近的下方格线 / 上方格线。
    # 全部格线（含基准价格线、基准价两侧的线）都参与比较，不按基准价划分买卖侧。
    # lines 结构：[-n_down ... 0 ... +n_up]，基准价在 index n_down
    anchor_idx = n_down
    next_buy = None
    for p in sorted(lines, reverse=True):
        if p < current_price - 1e-9:
            next_buy = p
            break
    next_sell = None
    for p in sorted(lines):
        if p > current_price + 1e-9:
            next_sell = p
            break

    lower = lines[0]
    upper = lines[-1]
    band_low = round_tick(lower * (1 - buffer_pct), tick)
    band_high = round_tick(upper * (1 + buffer_pct), tick)

    in_band = band_low <= current_price <= band_high
    # 建仓适宜性
    if not in_band:
        entry_status = "out_of_band"
        entry_label = "当前价已超出波动缓冲区间，不建议新建网格（防破网）"
    elif chip and chip.get("stance") == "偏上":
        entry_status = "light"
        entry_label = "价格相对中枢偏高，若建仓建议轻仓"
    elif chip and chip.get("stance") == "偏下":
        entry_status = "favorable"
        entry_label = "价格相对中枢偏低，可作为分批建仓观察点"
    else:
        entry_status = "normal"
        entry_label = "当前股价在正常范围内，可按建议仓位建仓/继续持有"

    # 资金切分笔数 ≈ 下方买入格 + 上方卖出格
    slices = max(n_down + n_up, 1)
    per_trade_qty = q

    # 建议初始底仓股数：按筹码建议仓位比例 × 上方底仓设计，与 cand.initial_inventory 取协调
    base_inv = cand.initial_inventory
    if chip and chip.get("position_ratio"):
        # 以「半仓≈设计底仓」为基准缩放
        scale = float(chip["position_ratio"]) / 0.5
        suggested_inv = int(round(base_inv * scale / 100.0) * 100)
        suggested_inv = max(100, suggested_inv) if base_inv >= 100 else base_inv
    else:
        suggested_inv = base_inv

    sheet = {
        "title": "优选网格配置单",
        "framing": "回测窗口内超额 Alpha 最高的参数组合",
        "price_type": "按百分比",
        "anchor_price": P0,
        "anchor_date": anchor_date,
        "anchor_field": "close_or_deploy_open",
        "anchor_window_start": anchor_date,
        "anchor_window_end": window_end,
        "anchor_label": _anchor_label(anchor_date, window_end),
        "anchor_note": (
            f"波段基准价 {P0} 是回测窗（{_anchor_label(anchor_date, window_end)}）内按成交额加权的收盘均价，"
            f"即整段窗口的价格波动中枢，不对应窗口起始日 {anchor_date} 当天的价格；比最新价更具策略延续性。"
            f"配置单仅使用截至 {current_price_date} 可见的数据。"
        ),
        "grid_step": {
            "buy_pct": round(bd * 100, 4),
            "sell_pct": round(sd * 100, 4),
            "asymmetric": asymmetric or abs(bd - sd) > 1e-12,
            "note": (
                "对称网格：买入/卖出步长相同。"
                if abs(bd - sd) <= 1e-12
                else "非对称网格已按相对中枢的趋势调整买卖步长，并用于建格与回测。"
            ),
        },
        "next_buy_price": next_buy,
        "next_sell_price": next_sell,
        "current_price": current_price,
        "current_price_date": current_price_date,
        "entry_status": entry_status,
        "entry_label": entry_label,
        "in_normal_range": in_band,
        "quantity_per_grid": per_trade_qty,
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
                "pct_vs_anchor": round(p / P0 - 1.0, 6) if P0 else None,
                "role": (
                    "anchor" if i == n_down else ("buy_level" if i < n_down else "sell_level")
                ),
            }
            for i, p in enumerate(lines)
        ],
        "stress": {
            "stress_price": cand.stress_price,
            "stress_loss": cand.stress_loss,
            "stress_loss_rate": cand.stress_loss_rate,
        },
        "budget": budget,
        "copy_text": _format_copy_text(
            etf_name=etf_name,
            etf_code=etf_code,
            P0=P0,
            anchor_date=anchor_date,
            window_end=window_end,
            bd=bd,
            sd=sd,
            next_buy=next_buy,
            next_sell=next_sell,
            current_price=current_price,
            entry_label=entry_label,
            qty=per_trade_qty,
            slices=slices,
            band_low=band_low,
            band_high=band_high,
            suggested_inv=suggested_inv,
        ),
        "limitations": [
            "配置单是研究输出，需在券商 APP 自行下单；本工具不自动交易。",
            "历史窗口内 Alpha 最高不代表未来仍优；单边行情下网格可能跑输持有。",
        ],
    }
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
    etf_name: Optional[str] = None,
    etf_code: Optional[str] = None,
    P0: float,
    anchor_date: str,
    window_end: Optional[str],
    bd: float,
    sd: float,
    next_buy: Optional[float],
    next_sell: Optional[float],
    current_price: float,
    entry_label: str,
    qty: int,
    slices: int,
    band_low: float,
    band_high: float,
    suggested_inv: int,
) -> str:
    lines = [
        "【ETF网格罗盘配置单】回测窗内超额 Alpha 较高的参数组合",
    ]
    ident = _etf_identity_line(etf_name, etf_code)
    if ident:
        lines.append(ident)
    lines.extend([
        f"涨跌类型：按百分比",
        f"波段基准价：{P0}（回测窗 {_anchor_label(anchor_date, window_end)} 的价格波动中枢）",
        f"网格步长：买入 {bd*100:.2f}% / 卖出 {sd*100:.2f}%",
        f"下一次买入价：< {next_buy if next_buy is not None else '—'}",
        f"下一次卖出价：> {next_sell if next_sell is not None else '—'}",
        f"当前股价：{current_price}；{entry_label}",
        f"每次买卖数量：{qty} 份；资金约切分为 {slices} 笔",
        f"建议初始底仓：{suggested_inv} 份",
        f"价格波动区间（含缓冲）：{band_low} ~ {band_high}",
        "说明：历史回测不代表未来表现；请独立核验费用与交易规则。",
    ])
    return "\n".join(lines)
