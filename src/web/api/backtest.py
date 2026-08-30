"""回测 API 端点。"""

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.core.backtest.service import (
    backtest_trade,
    backtest_position_trade,
    backtest_signal,
    backtest_manual,
    list_backtest_runs,
    get_backtest_run,
)
from src.core.backtest.snapshot_backtest import backtest_position_snapshots
from src.web.database import get_db

logger = logging.getLogger(__name__)
router = APIRouter()


# ── Request bodies ──────────────────────────────────────────────────

class CfModeBody(BaseModel):
    cf_mode: str = "hold_cash"  # "hold_cash" | "hold_stock"


class SignalBacktestBody(BaseModel):
    stop_loss: float | None = None
    target_price: float | None = None
    holding_days: int | None = None
    cf_mode: str = "hold_cash"


class ManualBacktestBody(BaseModel):
    symbol: str
    market: str = "CN"
    signal_date: str  # YYYY-MM-DD
    entry_price: float | None = None
    stop_loss: float | None = None
    target_price: float | None = None
    holding_days: int = 10
    security_type: str = "stock"
    cf_mode: str = "hold_cash"


class BatchBacktestBody(BaseModel):
    market: str | None = None
    strategy_code: str | None = None
    date_from: str | None = None  # YYYY-MM-DD
    date_to: str | None = None    # YYYY-MM-DD
    source_type: str | None = None  # "trade" | "signal" | "position_trade"
    cf_mode: str = "hold_cash"


class SnapshotBacktestBody(BaseModel):
    dates: list[str]          # N 个日期，如 ["2026-06-01", "2026-07-01"]
    account_id: int | None = None
    source: str = "both"      # "position" | "trade_record" | "both"


# ── Endpoints ───────────────────────────────────────────────────────

@router.post("/trade/{trade_id}")
def api_backtest_trade(trade_id: int, body: CfModeBody = CfModeBody()):
    """对模拟盘交易做反事实回测。"""
    result = backtest_trade(trade_id, cf_mode=body.cf_mode)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "回测失败"))
    return result


@router.post("/position-trade/{position_trade_id}")
def api_backtest_position_trade(position_trade_id: int, body: CfModeBody = CfModeBody()):
    """对真实持仓流水做反事实回测。"""
    result = backtest_position_trade(position_trade_id, cf_mode=body.cf_mode)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "回测失败"))
    return result


@router.post("/signal/{signal_run_id}")
def api_backtest_signal(signal_run_id: int, body: SignalBacktestBody = SignalBacktestBody()):
    """对策略信号做回测。"""
    result = backtest_signal(
        signal_run_id,
        stop_loss=body.stop_loss,
        target_price=body.target_price,
        holding_days=body.holding_days,
        cf_mode=body.cf_mode,
    )
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "回测失败"))
    return result


@router.post("/manual")
def api_backtest_manual(body: ManualBacktestBody):
    """手动回测。"""
    result = backtest_manual(
        symbol=body.symbol,
        market=body.market,
        signal_date=body.signal_date,
        entry_price=body.entry_price,
        stop_loss=body.stop_loss,
        target_price=body.target_price,
        holding_days=body.holding_days,
        security_type=body.security_type,
        cf_mode=body.cf_mode,
    )
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "回测失败"))
    return result


@router.get("/runs")
def api_list_runs(
    symbol: str = "",
    market: str = "",
    source_type: str = "",
    limit: int = 50,
    db: Session = Depends(get_db),
):
    """查询回测历史列表。"""
    return list_backtest_runs(
        symbol=symbol,
        market=market,
        source_type=source_type,
        limit=limit,
    )


@router.get("/runs/{run_id}")
def api_get_run(run_id: int, db: Session = Depends(get_db)):
    """获取单次回测详情。"""
    result = get_backtest_run(run_id)
    if not result:
        raise HTTPException(404, "回测记录不存在")
    return result


@router.post("/batch")
def api_batch_backtest(body: BatchBacktestBody, db: Session = Depends(get_db)):
    """批量回测：对筛选出的交易逐笔回测。"""
    from src.web.models import PaperTradingTrade, StrategySignalRun, PositionTrade

    results = []
    errors = []

    # 筛选模拟盘交易
    if body.source_type in (None, "trade"):
        q = db.query(PaperTradingTrade)
        if body.market:
            q = q.filter(PaperTradingTrade.stock_market == body.market.upper())
        if body.date_from:
            q = q.filter(PaperTradingTrade.closed_at >= body.date_from)
        if body.date_to:
            q = q.filter(PaperTradingTrade.closed_at <= body.date_to + " 23:59:59")
        trades = q.order_by(PaperTradingTrade.closed_at.desc()).limit(20).all()
        for t in trades:
            r = backtest_trade(t.id, cf_mode=body.cf_mode)
            if r.get("ok"):
                results.append(r)
            else:
                errors.append({"source_type": "trade", "source_id": t.id, "error": r.get("error")})

    # 筛选策略信号
    if body.source_type in (None, "signal"):
        q = db.query(StrategySignalRun).filter(
            StrategySignalRun.action.in_(("buy", "add")),
            StrategySignalRun.status == "active",
        )
        if body.market:
            q = q.filter(StrategySignalRun.stock_market == body.market.upper())
        if body.strategy_code:
            q = q.filter(StrategySignalRun.strategy_code == body.strategy_code)
        if body.date_from:
            q = q.filter(StrategySignalRun.snapshot_date >= body.date_from)
        if body.date_to:
            q = q.filter(StrategySignalRun.snapshot_date <= body.date_to)
        signals = q.order_by(StrategySignalRun.rank_score.desc()).limit(20).all()
        for s in signals:
            r = backtest_signal(s.id, cf_mode=body.cf_mode)
            if r.get("ok"):
                results.append(r)
            else:
                errors.append({"source_type": "signal", "source_id": s.id, "error": r.get("error")})

    # 汇总统计
    total = len(results)
    correct = sum(1 for r in results if r.get("decision") == "correct")
    wrong = sum(1 for r in results if r.get("decision") == "wrong")
    neutral = sum(1 for r in results if r.get("decision") == "neutral")
    avg_delta = sum(r.get("delta_pnl", 0) for r in results) / max(1, total)

    return {
        "total": total,
        "correct": correct,
        "wrong": wrong,
        "neutral": neutral,
        "avg_delta_pnl": round(avg_delta, 4),
        "results": results[:50],
        "errors": errors[:10],
    }


@router.post("/snapshot")
def api_snapshot_backtest(body: SnapshotBacktestBody):
    """持仓快照回测：重建 N 个日期的持仓快照，计算持有至今收益，多线对比。"""
    result = backtest_position_snapshots(
        dates=body.dates,
        account_id=body.account_id,
        source=body.source,
    )
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "回测失败"))
    return result
