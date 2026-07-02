"""回测服务层：反事实推演（counterfactual analysis）。

对某笔交易 / 策略信号 / 手动条件执行回测，回答"如果不做这笔交易，现在如何"。
支持两种反事实口径：
  - hold_cash：没做 = 持有现金不动，反事实收益 = 0
  - hold_stock：没做 = 继续持有到当前，反事实收益 = 浮动盈亏

复用 backtest.engine.Backtester 做事件式回测，backtest.cost_model.CostModel 做成本计算。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from src.core.backtest.cost_model import CostModel
from src.core.backtest.data_adapter import PriceBar, from_klines, load_price_history
from src.core.backtest.engine import Backtester, Signal
from src.core.backtest import metrics as M
from src.models.market import MarketCode
from src.web.database import SessionLocal
from src.web.models import (
    BacktestRun,
    PaperTradingTrade,
    Position,
    PositionTrade,
    StrategySignalRun,
)

logger = logging.getLogger(__name__)

COST_MODEL = CostModel()


def _to_market(market: str) -> MarketCode:
    try:
        return MarketCode(market)
    except Exception:
        return MarketCode.CN


def _parse_day(s) -> str:
    """从 datetime 或 string 提取 YYYY-MM-DD。"""
    if not s:
        return ""
    if isinstance(s, datetime):
        if s.tzinfo is None:
            s = s.replace(tzinfo=timezone.utc)
        return s.strftime("%Y-%m-%d")
    return str(s)[:10]


def _safe_float(v: Any) -> float | None:
    try:
        if v is None:
            return None
        return float(v)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 反事实对比核心
# ---------------------------------------------------------------------------

def counterfactual_compare(
    *,
    entry_price: float,
    exit_price: float,
    quantity: int,
    fees: float,
    current_price: float | None,
    holding_days_actual: int,
    security_type: str = "stock",
    mode: str = "hold_cash",
) -> dict:
    """对比"做了交易"vs"没做交易"。

    Args:
        entry_price: 入场价
        exit_price: 出场价
        quantity: 股数
        fees: 已付交易成本(双边)
        current_price: 当前价(或回测截止日价); hold_stock 口径必需
        holding_days_actual: 实际持有天数
        security_type: stock/etf/index
        mode: "hold_cash" 或 "hold_stock"

    Returns:
        dict with cf_pnl, cf_return_pct, cf_holding_days, delta_pnl, decision
    """
    bt_pnl = (exit_price - entry_price) * quantity - fees

    if mode == "hold_stock" and current_price and current_price > 0:
        # 没做 = 继续持有到当前，估算卖出费
        sell_fill = COST_MODEL.fill("sell", current_price, quantity, security_type=security_type)
        buy_fill = COST_MODEL.fill("buy", entry_price, quantity, security_type=security_type)
        invested = -buy_fill.cash_delta
        cf_pnl = sell_fill.cash_delta - invested
        cf_return_pct = (cf_pnl / invested * 100.0) if invested > 0 else 0.0
        cf_holding_days = holding_days_actual
    else:
        # 没做 = 持有现金，收益 = 0
        cf_pnl = 0.0
        cf_return_pct = 0.0
        cf_holding_days = 0

    delta_pnl = bt_pnl - cf_pnl
    if delta_pnl > 0:
        decision = "correct"
    elif delta_pnl < 0:
        decision = "wrong"
    else:
        decision = "neutral"

    return {
        "cf_pnl": round(cf_pnl, 4),
        "cf_return_pct": round(cf_return_pct, 4),
        "cf_holding_days": cf_holding_days,
        "cf_current_price": current_price,
        "delta_pnl": round(delta_pnl, 4),
        "decision": decision,
        "bt_pnl": round(bt_pnl, 4),
    }


# ---------------------------------------------------------------------------
# 获取当前价
# ---------------------------------------------------------------------------

def _fetch_current_price(symbol: str, market: str) -> float | None:
    """获取当前价（通过 QuoteOrchestrator）。"""
    try:
        from src.core.providers import ProviderRequest, get_quote_orchestrator
        mc = _to_market(market)
        orch = get_quote_orchestrator()
        resp = orch.fetch_sync(ProviderRequest(symbols=(symbol,), market=mc.value))
        if resp.success and resp.data:
            return _safe_float(resp.data[0].get("current_price"))
    except Exception as e:
        logger.warning(f"[回测] 获取 {symbol} 当前价失败: {e}")
    return None


# ---------------------------------------------------------------------------
# 从模拟盘交易回测
# ---------------------------------------------------------------------------

def backtest_trade(trade_id: int, *, cf_mode: str = "hold_cash") -> dict:
    """对 PaperTradingTrade 做反事实回测。

    1. 从 DB 取交易信息
    2. 拉历史 K 线
    3. 用 Backtester 模拟"做了这笔交易"
    4. 计算反事实
    5. 持久化 BacktestRun 并返回
    """
    db = SessionLocal()
    try:
        trade = db.query(PaperTradingTrade).filter(PaperTradingTrade.id == trade_id).first()
        if not trade:
            return {"ok": False, "error": "交易不存在"}

        symbol = trade.stock_symbol
        market = trade.stock_market or "CN"
        sec_type = trade.security_type or "stock"
        entry_price = float(trade.entry_price) if trade.entry_price else None
        exit_price = float(trade.exit_price) if trade.exit_price else None
        quantity = int(trade.quantity or 100)
        opened_at = trade.opened_at
        closed_at = trade.closed_at

        if not entry_price or entry_price <= 0:
            return {"ok": False, "error": "入场价无效"}
        if not exit_price or exit_price <= 0:
            return {"ok": False, "error": "出场价无效"}

        signal_date = _parse_day(opened_at)
        if not signal_date:
            return {"ok": False, "error": "无法确定信号日期"}

        # 拉历史 K 线（覆盖入场到今天）
        bars = load_price_history(symbol, market, days=600)

        # 用 Backtester 模拟"做了这笔交易"
        sig = Signal(
            symbol=symbol,
            market=market,
            signal_date=signal_date,
            entry_price=entry_price,
            stop_loss=None,  # 交易已平仓，止损止盈信息不重算
            target_price=None,
            holding_days=999,  # 不限制持有天数，让实际平仓决定
        )
        bt = Backtester(cost_model=COST_MODEL)
        bt_trade = bt.run_single(sig, bars)

        # 计算实际交易的成本
        rt = COST_MODEL.round_trip_pnl(entry_price, exit_price, quantity, security_type=sec_type)
        actual_fees = rt["total_cost"]
        holding_days_actual = int(trade.holding_days or 0)

        # 获取当前价
        current_price = _fetch_current_price(symbol, market)
        # 如果拉不到当前价，用 K 线最后一根收盘价
        if current_price is None and bars:
            current_price = bars[-1].close

        # 反事实对比
        cf = counterfactual_compare(
            entry_price=entry_price,
            exit_price=exit_price,
            quantity=quantity,
            fees=actual_fees,
            current_price=current_price,
            holding_days_actual=holding_days_actual,
            security_type=sec_type,
            mode=cf_mode,
        )

        # 持久化
        run = BacktestRun(
            source_type="trade",
            source_id=trade_id,
            stock_symbol=symbol,
            stock_market=market,
            stock_name=trade.stock_name or "",
            security_type=sec_type,
            signal_date=signal_date,
            entry_price=entry_price,
            stop_loss=None,
            target_price=None,
            holding_days=999,
            cf_mode=cf_mode,
            bt_entry_date=bt_trade.entry_date if bt_trade else signal_date,
            bt_entry_price=entry_price,
            bt_exit_date=_parse_day(closed_at),
            bt_exit_price=exit_price,
            bt_quantity=quantity,
            bt_pnl=cf["bt_pnl"],
            bt_pnl_pct=round(rt["pnl_pct"], 4),
            bt_fees=round(actual_fees, 4),
            bt_exit_reason=trade.exit_reason or "unknown",
            bt_holding_bars=holding_days_actual,
            cf_holding_days=cf["cf_holding_days"],
            cf_current_price=cf["cf_current_price"],
            cf_return_pct=cf["cf_return_pct"],
            cf_pnl=cf["cf_pnl"],
            delta_pnl=cf["delta_pnl"],
            decision=cf["decision"],
            status="completed",
            params={
                "trade_id": trade_id,
                "cf_mode": cf_mode,
                "security_type": sec_type,
            },
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        return {
            "ok": True,
            "run_id": run.id,
            "stock_symbol": symbol,
            "stock_market": market,
            "stock_name": trade.stock_name or "",
            "security_type": sec_type,
            "signal_date": signal_date,
            "entry_price": entry_price,
            "exit_price": exit_price,
            "quantity": quantity,
            "bt_pnl": cf["bt_pnl"],
            "bt_pnl_pct": round(rt["pnl_pct"], 4),
            "bt_fees": round(actual_fees, 4),
            "bt_exit_reason": trade.exit_reason or "unknown",
            "holding_days": holding_days_actual,
            "cf_mode": cf_mode,
            "cf_pnl": cf["cf_pnl"],
            "cf_return_pct": cf["cf_return_pct"],
            "cf_current_price": cf["cf_current_price"],
            "delta_pnl": cf["delta_pnl"],
            "decision": cf["decision"],
        }
    except Exception as e:
        logger.exception(f"[回测] 交易回测失败 trade_id={trade_id}: {e}")
        return {"ok": False, "error": str(e)}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 从真实持仓流水回测
# ---------------------------------------------------------------------------

def backtest_position_trade(position_trade_id: int, *, cf_mode: str = "hold_cash") -> dict:
    """对 PositionTrade 做反事实回测。

    真实持仓流水有 side/price/quantity，回测取该笔流水的入场信息。
    """
    db = SessionLocal()
    try:
        pt = db.query(PositionTrade).filter(PositionTrade.id == position_trade_id).first()
        if not pt:
            return {"ok": False, "error": "持仓流水不存在"}

        # 取关联的 Position 和 Stock 信息
        position = pt.position
        if not position:
            return {"ok": False, "error": "关联持仓不存在"}

        stock = position.stock
        symbol = stock.symbol if stock else ""
        market = stock.market if stock else "CN"
        stock_name = stock.name if stock else ""
        sec_type = stock.security_type if stock else "stock"

        if not symbol:
            return {"ok": False, "error": "股票代码缺失"}

        entry_price = float(pt.price) if pt.price else None
        quantity = int(pt.quantity or 0)
        side = (pt.side or "buy").strip().lower()

        if not entry_price or entry_price <= 0:
            return {"ok": False, "error": "价格无效"}
        if quantity <= 0:
            return {"ok": False, "error": "数量无效"}
        if side != "buy":
            return {"ok": False, "error": "仅支持对买入流水做回测"}

        signal_date = _parse_day(pt.traded_at)
        if not signal_date:
            return {"ok": False, "error": "无法确定交易日期"}

        # 拉历史 K 线
        bars = load_price_history(symbol, market, days=600)

        # 获取当前价
        current_price = _fetch_current_price(symbol, market)
        if current_price is None and bars:
            current_price = bars[-1].close

        # 对买入流水：做了 = 买入后可能已卖出（用 position 的 realized_pnl 或当前浮盈）
        # 简化：用当前价计算浮动盈亏作为"做了"的结果
        if current_price and current_price > 0:
            rt = COST_MODEL.round_trip_pnl(entry_price, current_price, quantity, security_type=sec_type)
            bt_pnl = rt["pnl"]
            bt_pnl_pct = rt["pnl_pct"]
            actual_fees = rt["total_cost"]
        else:
            bt_pnl = 0.0
            bt_pnl_pct = 0.0
            actual_fees = 0.0

        # 反事实对比
        cf = counterfactual_compare(
            entry_price=entry_price,
            exit_price=current_price or entry_price,
            quantity=quantity,
            fees=actual_fees,
            current_price=current_price,
            holding_days_actual=0,  # 真实流水无持有天数
            security_type=sec_type,
            mode=cf_mode,
        )

        # 持久化
        run = BacktestRun(
            source_type="position_trade",
            source_id=position_trade_id,
            stock_symbol=symbol,
            stock_market=market,
            stock_name=stock_name,
            security_type=sec_type,
            signal_date=signal_date,
            entry_price=entry_price,
            cf_mode=cf_mode,
            bt_entry_date=signal_date,
            bt_entry_price=entry_price,
            bt_quantity=quantity,
            bt_pnl=bt_pnl,
            bt_pnl_pct=round(bt_pnl_pct, 4),
            bt_fees=round(actual_fees, 4),
            bt_exit_reason="current",
            cf_holding_days=cf["cf_holding_days"],
            cf_current_price=cf["cf_current_price"],
            cf_return_pct=cf["cf_return_pct"],
            cf_pnl=cf["cf_pnl"],
            delta_pnl=cf["delta_pnl"],
            decision=cf["decision"],
            status="completed",
            params={
                "position_trade_id": position_trade_id,
                "cf_mode": cf_mode,
                "security_type": sec_type,
            },
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        return {
            "ok": True,
            "run_id": run.id,
            "stock_symbol": symbol,
            "stock_market": market,
            "stock_name": stock_name,
            "security_type": sec_type,
            "signal_date": signal_date,
            "entry_price": entry_price,
            "quantity": quantity,
            "bt_pnl": bt_pnl,
            "bt_pnl_pct": round(bt_pnl_pct, 4),
            "bt_fees": round(actual_fees, 4),
            "cf_mode": cf_mode,
            "cf_pnl": cf["cf_pnl"],
            "cf_return_pct": cf["cf_return_pct"],
            "cf_current_price": cf["cf_current_price"],
            "delta_pnl": cf["delta_pnl"],
            "decision": cf["decision"],
        }
    except Exception as e:
        logger.exception(f"[回测] 持仓流水回测失败 position_trade_id={position_trade_id}: {e}")
        return {"ok": False, "error": str(e)}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 从策略信号回测
# ---------------------------------------------------------------------------

def backtest_signal(
    signal_run_id: int,
    *,
    stop_loss: float | None = None,
    target_price: float | None = None,
    holding_days: int | None = None,
    cf_mode: str = "hold_cash",
) -> dict:
    """对 StrategySignalRun 做回测。"""
    db = SessionLocal()
    try:
        sig_row = db.query(StrategySignalRun).filter(StrategySignalRun.id == signal_run_id).first()
        if not sig_row:
            return {"ok": False, "error": "信号不存在"}

        symbol = sig_row.stock_symbol
        market = sig_row.stock_market or "CN"
        stock_name = sig_row.stock_name or ""
        signal_date = sig_row.snapshot_date or ""

        if not symbol or not signal_date:
            return {"ok": False, "error": "信号缺少股票代码或日期"}

        # 优先用传入参数，否则用信号自身的
        sl = stop_loss if stop_loss is not None else _safe_float(sig_row.stop_loss)
        tp = target_price if target_price is not None else _safe_float(sig_row.target_price)
        hd = holding_days if holding_days is not None else int(sig_row.holding_days or 10)

        # 入场价：用 entry_low/entry_high 中值
        entry_low = _safe_float(sig_row.entry_low)
        entry_high = _safe_float(sig_row.entry_high)
        if entry_low and entry_high:
            entry_price = (entry_low + entry_high) / 2
        elif entry_high:
            entry_price = entry_high
        elif entry_low:
            entry_price = entry_low
        else:
            entry_price = None  # 用下一交易日开盘价

        # 拉历史 K 线
        bars = load_price_history(symbol, market, days=600)

        # 用 Backtester 做事件式回测
        sig = Signal(
            symbol=symbol,
            market=market,
            signal_date=signal_date,
            entry_price=entry_price,
            stop_loss=sl,
            target_price=tp,
            holding_days=hd,
        )
        bt = Backtester(cost_model=COST_MODEL)
        bt_trade = bt.run_single(sig, bars)

        if bt_trade is None:
            return {"ok": False, "error": "回测无结果（可能 K 线不足或入场价无效）"}

        # 获取当前价
        current_price = _fetch_current_price(symbol, market)
        if current_price is None and bars:
            current_price = bars[-1].close

        # 反事实对比
        cf = counterfactual_compare(
            entry_price=bt_trade.entry_price,
            exit_price=bt_trade.exit_price,
            quantity=bt_trade.quantity,
            fees=bt_trade.fees,
            current_price=current_price,
            holding_days_actual=bt_trade.holding_bars,
            mode=cf_mode,
        )

        # 持久化
        run = BacktestRun(
            source_type="signal",
            source_id=signal_run_id,
            stock_symbol=symbol,
            stock_market=market,
            stock_name=stock_name,
            security_type="stock",
            signal_date=signal_date,
            entry_price=entry_price,
            stop_loss=sl,
            target_price=tp,
            holding_days=hd,
            cf_mode=cf_mode,
            bt_entry_date=bt_trade.entry_date,
            bt_entry_price=bt_trade.entry_price,
            bt_exit_date=bt_trade.exit_date,
            bt_exit_price=bt_trade.exit_price,
            bt_quantity=bt_trade.quantity,
            bt_pnl=bt_trade.pnl,
            bt_pnl_pct=bt_trade.pnl_pct,
            bt_fees=bt_trade.fees,
            bt_exit_reason=bt_trade.exit_reason,
            bt_holding_bars=bt_trade.holding_bars,
            cf_holding_days=cf["cf_holding_days"],
            cf_current_price=cf["cf_current_price"],
            cf_return_pct=cf["cf_return_pct"],
            cf_pnl=cf["cf_pnl"],
            delta_pnl=cf["delta_pnl"],
            decision=cf["decision"],
            status="completed",
            params={
                "signal_run_id": signal_run_id,
                "cf_mode": cf_mode,
                "strategy_code": sig_row.strategy_code or "",
            },
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        return {
            "ok": True,
            "run_id": run.id,
            "stock_symbol": symbol,
            "stock_market": market,
            "stock_name": stock_name,
            "signal_date": signal_date,
            "entry_price": bt_trade.entry_price,
            "exit_price": bt_trade.exit_price,
            "quantity": bt_trade.quantity,
            "bt_pnl": bt_trade.pnl,
            "bt_pnl_pct": bt_trade.pnl_pct,
            "bt_fees": bt_trade.fees,
            "bt_exit_reason": bt_trade.exit_reason,
            "holding_bars": bt_trade.holding_bars,
            "cf_mode": cf_mode,
            "cf_pnl": cf["cf_pnl"],
            "cf_return_pct": cf["cf_return_pct"],
            "cf_current_price": cf["cf_current_price"],
            "delta_pnl": cf["delta_pnl"],
            "decision": cf["decision"],
        }
    except Exception as e:
        logger.exception(f"[回测] 信号回测失败 signal_run_id={signal_run_id}: {e}")
        return {"ok": False, "error": str(e)}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 手动回测
# ---------------------------------------------------------------------------

def backtest_manual(
    *,
    symbol: str,
    market: str,
    signal_date: str,
    entry_price: float | None = None,
    stop_loss: float | None = None,
    target_price: float | None = None,
    holding_days: int = 10,
    security_type: str = "stock",
    cf_mode: str = "hold_cash",
) -> dict:
    """手动指定条件回测。"""
    db = SessionLocal()
    try:
        if not symbol or not signal_date:
            return {"ok": False, "error": "股票代码和信号日期必填"}

        # 拉历史 K 线
        bars = load_price_history(symbol, market, days=600)

        # 用 Backtester 做事件式回测
        sig = Signal(
            symbol=symbol,
            market=market,
            signal_date=signal_date,
            entry_price=entry_price,
            stop_loss=stop_loss,
            target_price=target_price,
            holding_days=holding_days,
        )
        bt = Backtester(cost_model=COST_MODEL)
        bt_trade = bt.run_single(sig, bars)

        if bt_trade is None:
            return {"ok": False, "error": "回测无结果（可能 K 线不足或入场价无效）"}

        # 获取当前价
        current_price = _fetch_current_price(symbol, market)
        if current_price is None and bars:
            current_price = bars[-1].close

        # 反事实对比
        cf = counterfactual_compare(
            entry_price=bt_trade.entry_price,
            exit_price=bt_trade.exit_price,
            quantity=bt_trade.quantity,
            fees=bt_trade.fees,
            current_price=current_price,
            holding_days_actual=bt_trade.holding_bars,
            security_type=security_type,
            mode=cf_mode,
        )

        # 持久化
        run = BacktestRun(
            source_type="manual",
            source_id=None,
            stock_symbol=symbol,
            stock_market=market,
            stock_name="",
            security_type=security_type,
            signal_date=signal_date,
            entry_price=entry_price,
            stop_loss=stop_loss,
            target_price=target_price,
            holding_days=holding_days,
            cf_mode=cf_mode,
            bt_entry_date=bt_trade.entry_date,
            bt_entry_price=bt_trade.entry_price,
            bt_exit_date=bt_trade.exit_date,
            bt_exit_price=bt_trade.exit_price,
            bt_quantity=bt_trade.quantity,
            bt_pnl=bt_trade.pnl,
            bt_pnl_pct=bt_trade.pnl_pct,
            bt_fees=bt_trade.fees,
            bt_exit_reason=bt_trade.exit_reason,
            bt_holding_bars=bt_trade.holding_bars,
            cf_holding_days=cf["cf_holding_days"],
            cf_current_price=cf["cf_current_price"],
            cf_return_pct=cf["cf_return_pct"],
            cf_pnl=cf["cf_pnl"],
            delta_pnl=cf["delta_pnl"],
            decision=cf["decision"],
            status="completed",
            params={
                "cf_mode": cf_mode,
                "security_type": security_type,
                "manual": True,
            },
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        return {
            "ok": True,
            "run_id": run.id,
            "stock_symbol": symbol,
            "stock_market": market,
            "signal_date": signal_date,
            "entry_price": bt_trade.entry_price,
            "exit_price": bt_trade.exit_price,
            "quantity": bt_trade.quantity,
            "bt_pnl": bt_trade.pnl,
            "bt_pnl_pct": bt_trade.pnl_pct,
            "bt_fees": bt_trade.fees,
            "bt_exit_reason": bt_trade.exit_reason,
            "holding_bars": bt_trade.holding_bars,
            "cf_mode": cf_mode,
            "cf_pnl": cf["cf_pnl"],
            "cf_return_pct": cf["cf_return_pct"],
            "cf_current_price": cf["cf_current_price"],
            "delta_pnl": cf["delta_pnl"],
            "decision": cf["decision"],
        }
    except Exception as e:
        logger.exception(f"[回测] 手动回测失败 symbol={symbol}: {e}")
        return {"ok": False, "error": str(e)}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 查询回测历史
# ---------------------------------------------------------------------------

def list_backtest_runs(
    *,
    symbol: str = "",
    market: str = "",
    source_type: str = "",
    limit: int = 50,
) -> dict:
    """查询回测历史列表。"""
    db = SessionLocal()
    try:
        q = db.query(BacktestRun).filter(BacktestRun.status == "completed")
        if symbol:
            q = q.filter(BacktestRun.stock_symbol == symbol)
        if market:
            q = q.filter(BacktestRun.stock_market == market.upper())
        if source_type:
            q = q.filter(BacktestRun.source_type == source_type)
        rows = q.order_by(BacktestRun.created_at.desc()).limit(max(1, min(limit, 200))).all()

        items = []
        for r in rows:
            items.append({
                "id": r.id,
                "source_type": r.source_type,
                "source_id": r.source_id,
                "stock_symbol": r.stock_symbol,
                "stock_market": r.stock_market,
                "stock_name": r.stock_name or "",
                "security_type": r.security_type or "stock",
                "signal_date": r.signal_date,
                "entry_price": r.entry_price,
                "bt_pnl": r.bt_pnl,
                "bt_pnl_pct": r.bt_pnl_pct,
                "bt_exit_reason": r.bt_exit_reason or "",
                "cf_mode": r.cf_mode or "hold_cash",
                "cf_pnl": r.cf_pnl,
                "delta_pnl": r.delta_pnl,
                "decision": r.decision or "",
                "created_at": r.created_at.isoformat() if r.created_at else "",
            })
        return {"count": len(items), "items": items}
    finally:
        db.close()


def get_backtest_run(run_id: int) -> dict | None:
    """获取单次回测详情。"""
    db = SessionLocal()
    try:
        r = db.query(BacktestRun).filter(BacktestRun.id == run_id).first()
        if not r:
            return None
        return {
            "id": r.id,
            "source_type": r.source_type,
            "source_id": r.source_id,
            "stock_symbol": r.stock_symbol,
            "stock_market": r.stock_market,
            "stock_name": r.stock_name or "",
            "security_type": r.security_type or "stock",
            "signal_date": r.signal_date,
            "entry_price": r.entry_price,
            "stop_loss": r.stop_loss,
            "target_price": r.target_price,
            "holding_days": r.holding_days,
            "cf_mode": r.cf_mode or "hold_cash",
            "bt_entry_date": r.bt_entry_date or "",
            "bt_entry_price": r.bt_entry_price,
            "bt_exit_date": r.bt_exit_date or "",
            "bt_exit_price": r.bt_exit_price,
            "bt_quantity": r.bt_quantity,
            "bt_pnl": r.bt_pnl,
            "bt_pnl_pct": r.bt_pnl_pct,
            "bt_fees": r.bt_fees,
            "bt_exit_reason": r.bt_exit_reason or "",
            "bt_holding_bars": r.bt_holding_bars,
            "cf_holding_days": r.cf_holding_days,
            "cf_current_price": r.cf_current_price,
            "cf_return_pct": r.cf_return_pct,
            "cf_pnl": r.cf_pnl,
            "delta_pnl": r.delta_pnl,
            "decision": r.decision or "",
            "status": r.status,
            "params": r.params or {},
            "created_at": r.created_at.isoformat() if r.created_at else "",
        }
    finally:
        db.close()
