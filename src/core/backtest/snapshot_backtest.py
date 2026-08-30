"""持仓快照回测：重建 N 个日期的持仓快照，计算「持有到今天」的收益，多线对比。

核心思路：
  1. 给定日期 A，重放 PositionTrade / TradeRecord 流水到 A 为止，得到该日的持仓快照
  2. 对快照中每只股票拉取当前价，计算浮动盈亏
  3. 对比多个日期的快照收益，回答「如果我在 A 日就不再操作，现在会怎样？」
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from src.web.database import SessionLocal
from src.web.models import Account, Position, PositionTrade, Stock, TradeRecord

logger = logging.getLogger(__name__)


# ──────────────── Data Structures ────────────────


@dataclass
class PositionSnapshot:
    """某日期某只股票的持仓快照"""

    symbol: str
    market: str
    stock_name: str
    quantity: int
    cost_price: float  # 加权平均成本
    invested_amount: float  # 投入金额 = cost_price × quantity
    account_id: int
    account_name: str


@dataclass
class SnapshotPnlItem:
    """单只股票持有至今的收益"""

    symbol: str
    market: str
    stock_name: str
    quantity: int
    cost_price: float
    current_price: float | None
    market_value: float | None  # current_price × quantity
    invested_amount: float
    pnl: float | None  # market_value - invested_amount
    pnl_pct: float | None  # pnl / invested_amount × 100
    account_name: str


@dataclass
class SnapshotPnlResult:
    """一个日期快照的整体收益"""

    snapshot_date: str
    total_cost: float  # Σ invested_amount
    total_market_value: float | None  # Σ market_value
    total_pnl: float | None  # total_market_value - total_cost
    total_pnl_pct: float | None  # total_pnl / total_cost × 100
    position_count: int
    positions: list[SnapshotPnlItem] = field(default_factory=list)


# ──────────────── Snapshot Rebuilding ────────────────


def _parse_date(d) -> datetime | None:
    """将字符串或 datetime 解析为 naive UTC datetime（用于比较）。"""
    if d is None:
        return None
    if isinstance(d, datetime):
        if d.tzinfo is not None:
            return d.replace(tzinfo=None)
        return d
    try:
        return datetime.strptime(str(d)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            return datetime.strptime(str(d)[:10], "%Y-%m-%d")
        except ValueError:
            return None


def _rebuild_from_position_trades(
    db: Session,
    snapshot_date: str,
    account_id: int | None = None,
) -> list[PositionSnapshot]:
    """从 PositionTrade 流水重建到 snapshot_date 为止的持仓。"""
    cutoff = _parse_date(snapshot_date)
    if cutoff is None:
        return []

    # 查询 Position
    q = db.query(Position)
    if account_id is not None:
        q = q.filter(Position.account_id == account_id)
    positions = q.all()

    snapshots: list[PositionSnapshot] = []
    for pos in positions:
        stock = pos.stock
        account = pos.account
        if not stock or not account:
            continue

        # 查询该 Position 的所有流水，按时间排序
        trades = (
            db.query(PositionTrade)
            .filter(PositionTrade.position_id == pos.id)
            .order_by(PositionTrade.traded_at.asc(), PositionTrade.id.asc())
            .all()
        )

        # 重放到 cutoff 为止
        qty = 0
        cost = 0.0
        for t in trades:
            t_time = _parse_date(t.traded_at)
            if t_time is None or t_time > cutoff:
                break  # 超过截止日期，停止重放

            price = float(t.price or 0)
            t_qty = int(t.quantity or 0)
            side = (t.side or "buy").strip().lower()

            if side == "buy":
                if qty <= 0 or cost <= 0:
                    # 新建仓
                    qty = t_qty
                    cost = price
                else:
                    # 加仓：加权平均
                    total_cost = qty * cost + t_qty * price
                    new_qty = qty + t_qty
                    if new_qty > 0:
                        cost = round(total_cost / new_qty, 6)
                    qty = new_qty
            elif side == "sell":
                qty -= t_qty
                # 卖出后成本单价不变

        # 只保留有持仓的
        if qty > 0 and cost > 0:
            snapshots.append(
                PositionSnapshot(
                    symbol=stock.symbol,
                    market=stock.market,
                    stock_name=stock.name or stock.symbol,
                    quantity=qty,
                    cost_price=cost,
                    invested_amount=round(cost * qty, 4),
                    account_id=account.id,
                    account_name=account.name,
                )
            )

    return snapshots


def _rebuild_from_trade_records(
    db: Session,
    snapshot_date: str,
    account_id: int | None = None,
) -> list[PositionSnapshot]:
    """从 TradeRecord 重建到 snapshot_date 为止的持仓。"""
    cutoff = _parse_date(snapshot_date)
    if cutoff is None:
        return []

    # 查询截止日期之前的所有交易记录
    q = db.query(TradeRecord).filter(
        TradeRecord.traded_at <= cutoff,
        TradeRecord.side.in_(("buy", "sell")),
    )
    if account_id is not None:
        q = q.filter(TradeRecord.account_id == account_id)
    records = q.order_by(TradeRecord.traded_at.asc(), TradeRecord.id.asc()).all()

    # 按 (account_id, symbol, market) 分组重放
    groups: dict[tuple, list] = {}
    for r in records:
        key = (r.account_id, r.symbol, r.market)
        groups.setdefault(key, []).append(r)

    # 加载账户名
    account_ids = {r.account_id for r in records}
    account_map: dict[int, str] = {}
    if account_ids:
        for acc in db.query(Account).filter(Account.id.in_(account_ids)).all():
            account_map[acc.id] = acc.name

    snapshots: list[PositionSnapshot] = []
    for (acc_id, symbol, market), trades in groups.items():
        qty = 0
        cost = 0.0
        stock_name = ""

        for t in trades:
            price = float(t.price or 0)
            t_qty = int(t.quantity or 0)
            side = (t.side or "buy").strip().lower()
            if t.stock_name:
                stock_name = t.stock_name

            if side == "buy":
                if qty <= 0 or cost <= 0:
                    qty = t_qty
                    cost = price if price > 0 else 0
                else:
                    total_cost = qty * cost + t_qty * price
                    new_qty = qty + t_qty
                    if new_qty > 0:
                        cost = round(total_cost / new_qty, 6)
                    qty = new_qty
            elif side == "sell":
                qty -= t_qty

        if qty > 0 and cost > 0:
            snapshots.append(
                PositionSnapshot(
                    symbol=symbol,
                    market=market,
                    stock_name=stock_name or symbol,
                    quantity=qty,
                    cost_price=cost,
                    invested_amount=round(cost * qty, 4),
                    account_id=acc_id,
                    account_name=account_map.get(acc_id, ""),
                )
            )

    return snapshots


def _merge_snapshots(
    a: list[PositionSnapshot], b: list[PositionSnapshot]
) -> list[PositionSnapshot]:
    """合并两组快照，同股数量相加、成本价加权平均。"""
    merged: dict[tuple, PositionSnapshot] = {}

    for s in a + b:
        key = (s.symbol, s.market)
        if key in merged:
            existing = merged[key]
            total_qty = existing.quantity + s.quantity
            if total_qty > 0:
                total_invested = existing.invested_amount + s.invested_amount
                merged[key] = PositionSnapshot(
                    symbol=s.symbol,
                    market=s.market,
                    stock_name=s.stock_name or existing.stock_name,
                    quantity=total_qty,
                    cost_price=round(total_invested / total_qty, 6),
                    invested_amount=round(total_invested, 4),
                    account_id=existing.account_id,  # 保留第一个
                    account_name=existing.account_name,
                )
        else:
            merged[key] = s

    return list(merged.values())


def rebuild_position_snapshot(
    snapshot_date: str,
    account_id: int | None = None,
    source: str = "both",
) -> list[PositionSnapshot]:
    """重建指定日期的持仓快照。

    Args:
        snapshot_date: 日期，如 "2026-06-01"
        account_id: 可选，限定账户
        source: "position" | "trade_record" | "both"

    Returns:
        该日期各股票的持仓快照列表
    """
    db = SessionLocal()
    try:
        snapshots_a: list[PositionSnapshot] = []
        snapshots_b: list[PositionSnapshot] = []

        if source in ("position", "both"):
            snapshots_a = _rebuild_from_position_trades(db, snapshot_date, account_id)

        if source in ("trade_record", "both"):
            snapshots_b = _rebuild_from_trade_records(db, snapshot_date, account_id)

        if source == "both" and snapshots_a and snapshots_b:
            return _merge_snapshots(snapshots_a, snapshots_b)
        elif source == "both":
            return snapshots_a or snapshots_b
        elif source == "position":
            return snapshots_a
        else:
            return snapshots_b
    finally:
        db.close()


# ──────────────── PnL Computation ────────────────


def _fetch_current_price(symbol: str, market: str) -> float | None:
    """获取当前价（复用 service 层的函数）。"""
    try:
        from src.core.backtest.service import _fetch_current_price as _fp
        return _fp(symbol, market)
    except Exception as e:
        logger.warning(f"[快照回测] 获取 {symbol} 当前价失败: {e}")
        return None


def compute_snapshot_pnl(
    snapshots: list[PositionSnapshot],
) -> SnapshotPnlResult:
    """计算持仓快照持有到当前的收益。

    对每只股票拉取当前价，计算浮动盈亏。
    """
    # 去重：同股合并（跨账户）
    merged: dict[tuple, PositionSnapshot] = {}
    for s in snapshots:
        key = (s.symbol, s.market)
        if key in merged:
            existing = merged[key]
            total_qty = existing.quantity + s.quantity
            if total_qty > 0:
                total_invested = existing.invested_amount + s.invested_amount
                merged[key] = PositionSnapshot(
                    symbol=s.symbol,
                    market=s.market,
                    stock_name=s.stock_name or existing.stock_name,
                    quantity=total_qty,
                    cost_price=round(total_invested / total_qty, 6),
                    invested_amount=round(total_invested, 4),
                    account_id=existing.account_id,
                    account_name=existing.account_name,
                )
        else:
            merged[key] = s

    items: list[SnapshotPnlItem] = []
    total_cost = 0.0
    total_mv = 0.0
    any_price = False

    for s in merged.values():
        current_price = _fetch_current_price(s.symbol, s.market)
        invested = s.invested_amount
        total_cost += invested

        if current_price is not None and current_price > 0:
            mv = round(current_price * s.quantity, 4)
            pnl = round(mv - invested, 4)
            pnl_pct = round(pnl / invested * 100, 4) if invested > 0 else 0
            total_mv += mv
            any_price = True
        else:
            mv = None
            pnl = None
            pnl_pct = None

        items.append(
            SnapshotPnlItem(
                symbol=s.symbol,
                market=s.market,
                stock_name=s.stock_name,
                quantity=s.quantity,
                cost_price=s.cost_price,
                current_price=current_price,
                market_value=mv,
                invested_amount=invested,
                pnl=pnl,
                pnl_pct=pnl_pct,
                account_name=s.account_name,
            )
        )

    # 按市值降序排列
    items.sort(key=lambda x: x.market_value or 0, reverse=True)

    return SnapshotPnlResult(
        snapshot_date="",
        total_cost=round(total_cost, 4),
        total_market_value=round(total_mv, 4) if any_price else None,
        total_pnl=round(total_mv - total_cost, 4) if any_price else None,
        total_pnl_pct=round((total_mv - total_cost) / total_cost * 100, 4) if any_price and total_cost > 0 else None,
        position_count=len(items),
        positions=items,
    )


# ──────────────── Multi-Date Comparison ────────────────


def backtest_position_snapshots(
    dates: list[str],
    account_id: int | None = None,
    source: str = "both",
) -> dict:
    """持仓快照回测主入口。

    对每个日期重建快照 → 计算持有至今收益 → 返回多线对比结果。
    """
    if not dates:
        return {"ok": False, "error": "请至少选择一个日期"}

    # 去重 + 排序
    unique_dates = sorted(set(dates))

    results: list[dict] = []
    for date_str in unique_dates:
        try:
            snapshots = rebuild_position_snapshot(date_str, account_id, source)
            if not snapshots:
                results.append({
                    "snapshot_date": date_str,
                    "total_cost": 0,
                    "total_market_value": None,
                    "total_pnl": None,
                    "total_pnl_pct": None,
                    "position_count": 0,
                    "positions": [],
                    "warning": "该日期无持仓数据",
                })
                continue

            pnl_result = compute_snapshot_pnl(snapshots)
            pnl_result.snapshot_date = date_str

            results.append({
                "snapshot_date": pnl_result.snapshot_date,
                "total_cost": pnl_result.total_cost,
                "total_market_value": pnl_result.total_market_value,
                "total_pnl": pnl_result.total_pnl,
                "total_pnl_pct": pnl_result.total_pnl_pct,
                "position_count": pnl_result.position_count,
                "positions": [
                    {
                        "symbol": p.symbol,
                        "market": p.market,
                        "stock_name": p.stock_name,
                        "quantity": p.quantity,
                        "cost_price": p.cost_price,
                        "current_price": p.current_price,
                        "market_value": p.market_value,
                        "invested_amount": p.invested_amount,
                        "pnl": p.pnl,
                        "pnl_pct": p.pnl_pct,
                        "account_name": p.account_name,
                    }
                    for p in pnl_result.positions
                ],
            })
        except Exception as e:
            logger.exception(f"[快照回测] 日期 {date_str} 回测失败: {e}")
            results.append({
                "snapshot_date": date_str,
                "total_cost": 0,
                "total_market_value": None,
                "total_pnl": None,
                "total_pnl_pct": None,
                "position_count": 0,
                "positions": [],
                "error": str(e),
            })

    # 对比摘要
    comparison = _build_comparison(results)

    return {
        "ok": True,
        "snapshots": results,
        "comparison": comparison,
    }


def _build_comparison(results: list[dict]) -> dict:
    """构建多线对比摘要。"""
    # 找出最佳和最差日期（按 total_pnl_pct）
    valid = [r for r in results if r.get("total_pnl_pct") is not None and r.get("total_cost", 0) > 0]
    if not valid:
        return {}

    best = max(valid, key=lambda r: r["total_pnl_pct"] or 0)
    worst = min(valid, key=lambda r: r["total_pnl_pct"] or 0)

    delta_pct = round((best["total_pnl_pct"] or 0) - (worst["total_pnl_pct"] or 0), 4)
    delta_pnl = round((best["total_pnl"] or 0) - (worst["total_pnl"] or 0), 4)

    return {
        "best_date": best["snapshot_date"],
        "best_pnl_pct": best["total_pnl_pct"],
        "worst_date": worst["snapshot_date"],
        "worst_pnl_pct": worst["total_pnl_pct"],
        "delta_pnl_pct": delta_pct,
        "delta_pnl": delta_pnl,
    }
