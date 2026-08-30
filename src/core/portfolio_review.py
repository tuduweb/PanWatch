"""每日持仓复盘(结构化指标 + AI 摘要)。

从交易记录回放重建复盘日收盘时点的持仓截面,用 marketdata 取日 K
(收盘价/昨收)计算当日盈亏、累计盈亏、市值、权重、贡献/拖累与集中度,
AI 摘要复用 failover AI client,输出固定六段:今日总结/主要贡献/主要拖累/
交易复盘/明日关注/风险事项。

复盘按 (review_date, account_id) 唯一落库;account_id=None 表示全账户汇总。
支持 force=True 重新生成(覆盖旧记录)。
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from src.web.models import (
    Account,
    PortfolioDailyReview,
    PortfolioDailyReviewPosition,
    Position,
    Stock,
    TradeRecord,
)

logger = logging.getLogger(__name__)

# 全组合单一标的权重超过该阈值提示集中度风险
CONCENTRATION_WARN_PCT = 60.0


def _cny_rate(currency: str) -> float:
    """原币种 -> CNY 折算率(与 accounts API 同口径的静态近似)。"""
    return {"CNY": 1.0, "HKD": 0.92, "USD": 7.25}.get((currency or "CNY").upper(), 1.0)


def _positions_at_date(db: Session, account_id: int, at: datetime) -> list[dict[str, Any]]:
    """回放到 at 时点收盘的持仓截面(用 marketdata 取行情;离线时行情字段为空)。"""
    stocks = (
        db.query(Stock, Position)
        .join(Position, Position.stock_id == Stock.id)
        .filter(Position.account_id == account_id)
        .all()
    )
    out: list[dict[str, Any]] = []
    for stock, _position in stocks:
        # 按截至 at 的交易回放临时 Position(借用 importer 的重放,不入库)
        trades = (
            db.query(TradeRecord)
            .filter(
                TradeRecord.account_id == account_id,
                TradeRecord.symbol == stock.symbol,
                TradeRecord.market == stock.market,
                TradeRecord.side.in_(("buy", "sell")),
                TradeRecord.sync_status == "synced",
                TradeRecord.traded_at <= at,
            )
            .order_by(TradeRecord.traded_at.asc(), TradeRecord.id.asc())
            .all()
        )
        qty = 0
        cost = 0.0
        for t in trades:
            if t.price is None or t.quantity is None:
                continue
            if t.side == "buy":
                qty += t.quantity
                cost += t.price * t.quantity + (t.fee or 0.0)
            elif qty > 0:
                avg = cost / qty
                sell_qty = min(t.quantity, qty)
                cost -= avg * sell_qty
                qty -= sell_qty
        if qty <= 0:
            continue
        currency = "CNY"
        day_pnl = None
        close_price = prev_close = None
        try:
            from src.core.marketdata_client import get_market_data

            klines = get_market_data().klines(stock.symbol, market=stock.market, days=5)
            if klines:
                close_price = float(klines[-1].close)
                prev_close = float(klines[-2].close) if len(klines) > 1 else None
        except Exception as e:  # noqa: BLE001 —— 行情缺失时降级为仅持仓截面
            logger.debug(f"复盘行情获取失败 {stock.symbol}: {e}")
        if close_price is not None:
            day_pnl = (
                (close_price - prev_close) * qty if prev_close is not None else None
            )
        out.append(
            {
                "symbol": stock.symbol,
                "market": stock.market,
                "name": stock.name or stock.symbol,
                "quantity": qty,
                "cost_price": round(cost / qty, 4) if qty else 0.0,
                "close_price": close_price,
                "prev_close": prev_close,
                "currency": currency,
                "day_pnl": round(day_pnl, 2) if day_pnl is not None else None,
                "total_pnl": round((close_price - cost / qty) * qty, 2) if close_price else None,
                "trades_today": [
                    {
                        "side": t.side,
                        "price": t.price,
                        "quantity": t.quantity,
                        "traded_at": str(t.traded_at),
                    }
                    for t in trades
                    if t.traded_at >= at.replace(hour=0, minute=0, second=0)
                ],
            }
        )
    return out


def build_review_metrics(
    db: Session, review_date: date, account_id: int
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """计算某账户某日的组合指标与个股截面。"""
    at = datetime(review_date.year, review_date.month, review_date.day, 23, 59, 59)
    positions = _positions_at_date(db, account_id, at)
    account = db.query(Account).filter(Account.id == account_id).first()
    currency = (account.base_currency if account else "CNY") or "CNY"

    for p in positions:
        rate = _cny_rate(p["currency"])
        p["market_value"] = round((p["close_price"] or 0.0) * p["quantity"], 2) or None
        p["market_value_cny"] = round((p["market_value"] or 0.0) * rate, 2) or None
        p["day_pnl_cny"] = round(p["day_pnl"] * rate, 2) if p["day_pnl"] is not None else None

    total_mv = sum(p["market_value_cny"] or 0.0 for p in positions)
    day_pnl_total = sum(p["day_pnl_cny"] or 0.0 for p in positions if p["day_pnl_cny"] is not None)
    for p in positions:
        mv = p["market_value_cny"] or 0.0
        p["weight_pct"] = round(mv / total_mv * 100, 2) if total_mv else None
        p["day_pnl_pct"] = (
            round(p["day_pnl"] / (p["prev_close"] * p["quantity"]) * 100, 2)
            if p["day_pnl"] is not None and p["prev_close"]
            else None
        )
        if p["day_pnl_cny"] is not None and p["day_pnl_cny"] > 0:
            p["contribution"] = "contribute"
        elif p["day_pnl_cny"] is not None and p["day_pnl_cny"] < 0:
            p["contribution"] = "drag"
        else:
            p["contribution"] = "neutral"

    contributors = sorted(
        (p for p in positions if p["day_pnl_cny"] is not None),
        key=lambda p: p["day_pnl_cny"],
        reverse=True,
    )
    metrics = {
        "account_id": account_id,
        "currency": currency,
        "total_market_value_cny": round(total_mv, 2),
        "day_pnl_cny": round(day_pnl_total, 2),
        "position_count": len(positions),
        "top_contributor": contributors[0]["symbol"] if contributors else None,
        "top_drag": contributors[-1]["symbol"] if contributors else None,
        "max_weight_pct": max((p["weight_pct"] or 0.0) for p in positions) if positions else 0.0,
        "concentration_warning": any(
            (p["weight_pct"] or 0.0) > CONCENTRATION_WARN_PCT for p in positions
        ),
        "trades_today": sum(len(p["trades_today"]) for p in positions),
    }
    return metrics, positions


def _ai_summary(metrics: dict[str, Any], positions: list[dict[str, Any]]) -> str:
    """调 failover AI 生成固定结构摘要;失败时回退规则文本(fail-soft)。"""
    contributors = sorted(
        (p for p in positions if p.get("day_pnl_cny") is not None),
        key=lambda p: p["day_pnl_cny"],
        reverse=True,
    )
    tops = "、".join(
        f"{p['name']}({p['day_pnl_cny']:+.2f})" for p in contributors[:3] if p["day_pnl_cny"]
    )
    drags = "、".join(
        f"{p['name']}({p['day_pnl_cny']:+.2f})" for p in contributors[-3:] if p["day_pnl_cny"] < 0
    )
    fallback = (
        f"今日总结:组合当日盈亏 {metrics['day_pnl_cny']:+.2f} CNY,"
        f"总市值 {metrics['total_market_value_cny']:.2f} CNY,共 {metrics['position_count']} 只持仓。\n"
        f"主要贡献:{tops or '无'}\n"
        f"主要拖累:{drags or '无'}\n"
        f"交易复盘:当日共 {metrics['trades_today']} 笔交易。\n"
        f"明日关注:最大权重 {metrics['max_weight_pct']:.1f}% 的仓位变动与量能变化。\n"
        f"风险事项:"
        + ("组合集中度偏高,存在单一标的权重超 60% 的风险。" if metrics["concentration_warning"] else "未发现明显集中度风险。")
    )
    try:
        from src.core.ai_failover import build_failover_client
        from src.web.database import SessionLocal
        from src.web.models import AIService, AIModel

        db = SessionLocal()
        try:
            svc = db.query(AIService).first()
            model = db.query(AIModel).first()
            if not svc or not model:
                return fallback
            client = build_failover_client(model.model_id, svc, "")
            prompt = (
                "你是持仓复盘助手。基于以下 JSON 数据,输出六段复盘(每段一行,前缀固定):"
                "今日总结:/主要贡献:/主要拖累:/交易复盘:/明日关注:/风险事项:\n"
                f"组合指标: {metrics}\n"
                f"个股截面: {[
                    {k: p.get(k) for k in ('symbol','name','quantity','weight_pct','day_pnl_cny','contribution')}
                    for p in positions
                ]}"
            )
            import asyncio

            text = asyncio.run(client.chat("持仓复盘", prompt, temperature=0.3))
            return text or fallback
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001 —— AI 失败回退规则文本
        logger.warning(f"复盘 AI 摘要生成失败,使用规则文本: {e}")
        return fallback


def generate_review(
    db: Session,
    review_date: date,
    account_id: int | None = None,
    force: bool = False,
) -> PortfolioDailyReview:
    """生成(或强制重新生成)某日某账户/全账户的复盘并落库。"""
    existing = (
        db.query(PortfolioDailyReview)
        .filter(
            PortfolioDailyReview.review_date == review_date,
            PortfolioDailyReview.account_id == account_id,
        )
        .first()
    )
    if existing and not force:
        return existing

    if account_id is None:
        # 全账户汇总:各账户截面合并(权重按合并市值重算)
        account_ids = [a.id for a in db.query(Account).all()]
        all_positions: list[dict[str, Any]] = []
        for aid in account_ids:
            _, positions = build_review_metrics(db, review_date, aid)
            all_positions.extend(positions)
        total_mv = sum(p["market_value_cny"] or 0.0 for p in all_positions)
        for p in all_positions:
            mv = p["market_value_cny"] or 0.0
            p["weight_pct"] = round(mv / total_mv * 100, 2) if total_mv else None
        day_pnl_total = sum(p["day_pnl_cny"] or 0.0 for p in all_positions if p["day_pnl_cny"] is not None)
        metrics = {
            "account_id": None,
            "scope": "all",
            "total_market_value_cny": round(total_mv, 2),
            "day_pnl_cny": round(day_pnl_total, 2),
            "position_count": len(all_positions),
            "trades_today": sum(len(p["trades_today"]) for p in all_positions),
            "max_weight_pct": max((p["weight_pct"] or 0.0) for p in all_positions) if all_positions else 0.0,
            "concentration_warning": any(
                (p["weight_pct"] or 0.0) > CONCENTRATION_WARN_PCT for p in all_positions
            ),
        }
        positions = all_positions
    else:
        metrics, positions = build_review_metrics(db, review_date, account_id)

    summary = _ai_summary(metrics, positions)

    if existing:
        review = existing
        review.metrics = metrics
        review.positions.clear()
        review.status = "ready"
        review.error_message = None
    else:
        review = PortfolioDailyReview(review_date=review_date, account_id=account_id, metrics=metrics)
        db.add(review)
    db.flush()
    for p in positions:
        db.add(
            PortfolioDailyReviewPosition(
                review_id=review.id,
                symbol=p["symbol"],
                market=p["market"],
                name=p["name"],
                quantity=p["quantity"],
                close_price=p.get("close_price"),
                prev_close=p.get("prev_close"),
                market_value=p.get("market_value"),
                currency=p.get("currency", "CNY"),
                market_value_cny=p.get("market_value_cny"),
                day_pnl=p.get("day_pnl_cny"),
                day_pnl_pct=p.get("day_pnl_pct"),
                total_pnl=p.get("total_pnl"),
                weight_pct=p.get("weight_pct"),
                contribution=p.get("contribution", "neutral"),
                trades_json=p.get("trades_today") or [],
                extra={"cost_price": p.get("cost_price")},
            )
        )
    review.ai_summary = summary
    db.commit()
    db.refresh(review)
    logger.info(f"复盘已生成: {review_date} account={account_id} positions={len(positions)}")
    return review


def serialize_review(review: PortfolioDailyReview) -> dict[str, Any]:
    """复盘 -> API 响应 dict。"""
    return {
        "id": review.id,
        "review_date": review.review_date.isoformat() if isinstance(review.review_date, date) else str(review.review_date),
        "account_id": review.account_id,
        "metrics": review.metrics or {},
        "ai_summary": review.ai_summary or "",
        "status": review.status,
        "error_message": review.error_message,
        "created_at": str(review.created_at or ""),
        "positions": [
            {
                "symbol": p.symbol,
                "market": p.market,
                "name": p.name,
                "quantity": p.quantity,
                "close_price": p.close_price,
                "prev_close": p.prev_close,
                "market_value": p.market_value,
                "market_value_cny": p.market_value_cny,
                "day_pnl": p.day_pnl,
                "day_pnl_pct": p.day_pnl_pct,
                "total_pnl": p.total_pnl,
                "weight_pct": p.weight_pct,
                "contribution": p.contribution,
                "trades": p.trades_json or [],
            }
            for p in review.positions
        ],
    }
