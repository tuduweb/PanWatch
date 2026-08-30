"""交易/交割单文件导入核心(CSV/XLSX)。

流程:parse(解析预览) -> confirm(用户确认) -> 入库同步(TradeRecord + 持仓/资金回放)。

- 解析:CSV 用标准库(自动尝试 utf-8-sig/gbk),XLSX 用 openpyxl;内置通用中文
  列名映射(generic_cn profile),兼容常见券商交割单/成交流水表头;
- 去重:import_id = account_id + trade_no/order_no + traded_at + symbol + side + amount
  的 sha1,重复行跳过,保证同一文件重复确认幂等;
- 同步:confirm 后按账户维度回放该标的全部已同步交易重建持仓(Position/PositionTrade),
  账户现金按记录 sync_status 首次同步时记增量(编辑/删除后重放持仓,金额幂等)。
"""
from __future__ import annotations

import csv
import hashlib
import io
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from src.core.cn_symbol import get_cn_prefix
from src.web.models import Account, Position, PositionTrade, Stock, TradeImportBatch, TradeRecord

logger = logging.getLogger(__name__)

# ── 通用中文列名映射(generic_cn profile) ────────────────────────────────────

HEADER_ALIASES: dict[str, list[str]] = {
    "symbol": ["证券代码", "证券代码\t", "股票代码", "代码", "证券编码"],
    "stock_name": ["证券名称", "股票名称", "名称", "证券简称"],
    "side": ["买卖方向", "操作", "业务名称", "交易类别", "方向", "操作方向"],
    "price": ["成交价格", "成交价", "价格", "委托价格", "成交均价"],
    "quantity": ["成交数量", "成交数量（股）", "成交数量(股)", "数量", "成交股数", "委托数量"],
    "gross_amount": ["成交金额", "金额", "成交额"],
    "net_amount": ["发生金额", "净金额", "清算金额", "实际发生金额"],
    "commission": ["手续费", "佣金", "佣金及印花税", "规费"],
    "stamp_tax": ["印花税", "印花税率", "印花税费"],
    "transfer_fee": ["过户费", "过户费用"],
    "other_fee": ["其他费用", "附加费", "其他规费"],
    "traded_at": ["成交时间", "交易时间", "时间", "成交日期"],
    "settlement_date": ["交割日期", "清算日期", "交收日期", "结算日期"],
    "currency": ["币种", "币别", "货币", "资金币种"],
    "trade_no": ["合同编号", "成交编号", "合同号", "成交序号"],
    "order_no": ["订单编号", "委托编号", "订单号"],
}

SIDE_NORMALIZE: dict[str, str] = {
    "买入": "buy",
    "证券买入": "buy",
    "买": "buy",
    "买入开仓": "buy",
    "担保品买入": "buy",
    "卖出": "sell",
    "证券卖出": "sell",
    "卖": "sell",
    "卖出平仓": "sell",
    "担保品卖出": "sell",
    "分红": "dividend",
    "股息入账": "dividend",
    "红利入账": "dividend",
    "派息": "dividend",
    "划转": "transfer",
    "转入": "transfer",
    "转出": "transfer",
    "入金": "transfer",
    "出金": "transfer",
}

_FEE_KEYS = ("commission", "stamp_tax", "transfer_fee", "other_fee")


@dataclass
class ParsedRow:
    """解析后的规范化行(缺字段用 None,warnings 描述无法解释的部分)。"""

    symbol: str = ""
    stock_name: str = ""
    side: str = "buy"
    price: float | None = None
    quantity: int | None = None
    gross_amount: float | None = None
    net_amount: float | None = None
    amount: float | None = None  # 记账金额(净额优先,否则按方向推导)
    commission: float = 0.0
    stamp_tax: float = 0.0
    transfer_fee: float = 0.0
    other_fee: float = 0.0
    traded_at: str = ""
    settlement_date: str = ""
    currency: str = "CNY"
    trade_no: str = ""
    order_no: str = ""
    warnings: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        return d


def _read_table(content: bytes, filename: str) -> tuple[list[list[str]], list[str]]:
    """把文件内容读成二维表(字符串),返回 (rows, warnings)。"""
    name = (filename or "").lower()
    warnings: list[str] = []
    if name.endswith((".xlsx", ".xlsm")):
        try:
            from openpyxl import load_workbook
        except ImportError:
            raise RuntimeError("解析 XLSX 需要安装 openpyxl: pip install openpyxl") from None
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        rows = []
        for row in ws.iter_rows(values_only=True):
            rows.append(["" if v is None else str(v).strip() for v in row])
        wb.close()
        return rows, warnings

    # CSV:编码尝试 utf-8-sig -> gbk
    text = None
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            text = content.decode(enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if text is None:
        raise RuntimeError("无法识别文件编码(尝试过 utf-8/gbk)")
    sample = text[:2048]
    dialect = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=dialect)
    rows = [[(cell or "").strip() for cell in row] for row in reader if any((c or "").strip() for c in row)]
    return rows, warnings


def _map_headers(header: list[str]) -> tuple[dict[int, str], list[str]]:
    """把表头映射到标准字段名,返回 ({列号: 字段}, warnings)。"""
    col_map: dict[int, str] = {}
    warnings: list[str] = []
    for idx, cell in enumerate(header):
        key = (cell or "").replace(" ", "").replace("（", "(").replace("）", ")")
        for std, aliases in HEADER_ALIASES.items():
            norm = [a.replace("（", "(").replace("）", ")") for a in aliases]
            if key in norm and std not in col_map.values():
                col_map[idx] = std
                break
    if "symbol" not in col_map.values():
        warnings.append("未找到证券代码列,无法解析交易标的")
    if "side" not in col_map.values():
        warnings.append("未找到买卖方向列,默认按买入处理")
    return col_map, warnings


def _to_float(v: str) -> float | None:
    v = (v or "").replace(",", "").replace("¥", "").replace("￥", "").strip()
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _to_int(v: str) -> int | None:
    f = _to_float(v)
    return int(f) if f is not None else None


def _normalize_side(v: str) -> str:
    key = (v or "").strip()
    if key in SIDE_NORMALIZE:
        return SIDE_NORMALIZE[key]
    for k, std in SIDE_NORMALIZE.items():
        if k in key:
            return std
    return "buy"


def _normalize_time(v: str, warnings: list[str]) -> str:
    """把成交时间规范化为 'YYYY-MM-DD HH:MM:SS'(尽力解析,失败给 warning)。"""
    v = (v or "").strip()
    if not v:
        return ""
    fmts = (
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
        "%Y%m%d%H%M%S", "%Y-%m-%d", "%Y/%m/%d", "%Y%m%d",
    )
    for fmt in fmts:
        try:
            dt = datetime.strptime(v, fmt)
            return dt.strftime("%Y-%m-%d %H:%M:%S") if "%H" in fmt else dt.strftime("%Y-%m-%d 00:00:00")
        except ValueError:
            continue
    warnings.append(f"无法解析时间“{v}”,已留空(需手动补)")
    return ""


def _market_from_symbol(symbol: str) -> str:
    """根据代码形态推断市场(A股/港股/美股);港美股交割单第一版有限支持。"""
    sym = (symbol or "").strip().upper()
    if sym.isdigit() and len(sym) == 6:
        return "CN"
    if sym.isdigit() and len(sym) == 5:
        return "HK"
    if sym and not sym.isdigit():
        return "US"
    return "CN"


def parse_trade_file(content: bytes, filename: str, profile: str = "generic_cn") -> dict[str, Any]:
    """解析交割单/流水文件,返回 {rows: [ParsedRow.to_dict()], warnings}。

    抛 RuntimeError(无法解析)由 API 层转 400。
    """
    rows, warnings = _read_table(content, filename)
    if not rows:
        raise RuntimeError("文件内容为空")
    header = rows[0]
    col_map, map_warnings = _map_headers(header)
    warnings.extend(map_warnings)
    if "symbol" not in col_map.values():
        raise RuntimeError("表头缺少可识别的证券代码列,无法解析(仅支持通用中文列名模板)")

    parsed: list[dict[str, Any]] = []
    for raw in rows[1:]:
        get = lambda std: next(
            (raw[idx] for idx, stdname in col_map.items() if stdname == std), ""
        )
        row_warnings: list[str] = []
        symbol = get("symbol").zfill(6) if get("symbol").isdigit() else get("symbol")
        if not symbol:
            continue  # 汇总/空行
        side = _normalize_side(get("side"))
        price = _to_float(get("price"))
        quantity = _to_int(get("quantity"))
        gross = _to_float(get("gross_amount"))
        net = _to_float(get("net_amount"))
        fees = {k: (_to_float(get(k)) or 0.0) for k in _FEE_KEYS}
        if gross is None and price is not None and quantity is not None:
            gross = round(price * quantity, 2)
            row_warnings.append("缺成交金额,按 价格×数量 推算")
        if net is None and gross is not None:
            total_fee = sum(fees.values())
            net = round(gross + total_fee, 2) if side == "buy" else round(gross - total_fee, 2)
        amount = net if net is not None else gross
        if price is None and gross is not None and quantity:
            price = round(gross / quantity, 4)
            row_warnings.append("缺成交价,按 金额/数量 推算")
        if side in ("buy", "sell") and (price is None or quantity is None):
            row_warnings.append("缺少价格或数量,该行不会同步持仓")
        traded_at = _normalize_time(get("traded_at"), row_warnings)
        settlement = _normalize_time(get("settlement_date"), row_warnings)
        row = ParsedRow(
            symbol=symbol,
            stock_name=get("stock_name"),
            side=side,
            price=price,
            quantity=quantity,
            gross_amount=gross,
            net_amount=net,
            amount=amount,
            **fees,
            traded_at=traded_at,
            settlement_date=settlement,
            currency=(get("currency") or "CNY").strip().upper() or "CNY",
            trade_no=get("trade_no"),
            order_no=get("order_no"),
            warnings=row_warnings,
            raw={header[idx]: raw[idx] for idx in range(min(len(header), len(raw)))},
        )
        parsed.append(row.to_dict())

    if not parsed:
        raise RuntimeError("未解析出任何有效交易行")
    return {"rows": parsed, "warnings": warnings, "profile": profile}


def compute_import_id(account_id: int, row: dict[str, Any]) -> str:
    """导入去重 ID:同账户下按 业务要素 唯一。"""
    raw = "|".join(
        str(row.get(k) or "")
        for k in ("trade_no", "order_no", "traded_at", "symbol", "side", "amount")
    )
    return hashlib.sha1(f"{account_id}|{raw}".encode()).hexdigest()


# ── 确认入库 + 持仓/资金同步 ─────────────────────────────────────────────────


def _ensure_stock(db: Session, symbol: str, market: str, name: str) -> Stock:
    stock = db.query(Stock).filter(Stock.symbol == symbol, Stock.market == market).first()
    if stock:
        if name and not stock.name:
            stock.name = name
        return stock
    prefix = get_cn_prefix(symbol) if (market == "CN" and symbol.isdigit()) else ""
    stock = Stock(symbol=symbol, market=market, name=name or symbol, security_type="stock")
    db.add(stock)
    db.flush()
    return stock


def _replay_position(db: Session, account_id: int, stock: Stock) -> Position:
    """按该账户该标的全部 buy/sell 已同步交易,重放重建持仓(幂等)。

    返回重建后的 Position(卖出清仓则 status=closed、quantity=0)。
    """
    position = (
        db.query(Position)
        .filter(Position.account_id == account_id, Position.stock_id == stock.id)
        .first()
    )
    if position is None:
        position = Position(
            account_id=account_id,
            stock_id=stock.id,
            cost_price=0.0,
            quantity=0,
            invested_amount=0.0,
        )
        db.add(position)
        db.flush()

    trades = (
        db.query(TradeRecord)
        .filter(
            TradeRecord.account_id == account_id,
            TradeRecord.symbol == stock.symbol,
            TradeRecord.market == stock.market,
            TradeRecord.side.in_(("buy", "sell")),
            TradeRecord.sync_status == "synced",
        )
        .order_by(TradeRecord.traded_at.asc(), TradeRecord.id.asc())
        .all()
    )

    qty = 0
    cost = 0.0  # 持仓总成本
    realized = 0.0
    # 清掉旧流水,按回放重建(保证编辑/删除后可重复计算)
    position.trades.clear()
    db.flush()
    for t in trades:
        if t.price is None or t.quantity is None:
            continue
        qty_before, cost_before = qty, cost
        trade_amount = round(t.price * t.quantity, 2)
        if t.side == "buy":
            qty += t.quantity
            cost += trade_amount + (t.commission or 0.0) + (t.stamp_tax or 0.0) + (t.transfer_fee or 0.0) + (t.other_fee or 0.0)
        else:
            sell_qty = min(t.quantity, qty)
            if qty > 0:
                avg = cost / qty
                realized += trade_amount - avg * sell_qty - (t.commission or 0.0) - (t.stamp_tax or 0.0) - (t.transfer_fee or 0.0) - (t.other_fee or 0.0)
                qty -= sell_qty
                cost = round(avg * qty, 2)
        db.add(
            PositionTrade(
                position_id=position.id,
                side=t.side,
                price=t.price,
                quantity=t.quantity,
                amount=trade_amount,
                cost_before=round(cost_before, 4) if cost_before else 0.0,
                qty_before=qty_before,
                cost_after=round(cost, 4) if qty else 0.0,
                qty_after=qty,
                note=f"import:{t.trade_no or t.id}",
                traded_at=t.traded_at,
            )
        )

    position.quantity = qty
    position.cost_price = round(cost / qty, 4) if qty else 0.0
    position.invested_amount = round(cost, 2)
    position.realized_pnl = round(realized, 2)
    if qty == 0:
        position.status = "closed"
        position.closed_at = trades[-1].traded_at if trades else None
    else:
        position.status = "open"
        position.closed_at = None
    db.flush()
    return position


def confirm_import(batch: TradeImportBatch, db: Session) -> dict[str, Any]:
    """确认导入批次:建 TradeRecord、去重、回放持仓、记现金增量。返回统计。"""
    account = db.query(Account).filter(Account.id == batch.account_id).first()
    if account is None:
        raise ValueError("账户不存在")

    stats = {"created": 0, "skipped": 0, "updated": 0, "errors": 0, "cash_delta": 0.0}
    touched_stocks: set[tuple[str, str]] = set()
    errors: list[str] = []

    for idx, row in enumerate(batch.rows or []):
        try:
            # 单行 savepoint:某行异常只回滚该行,不拖垮整批已入库数据
            with db.begin_nested():
                symbol = str(row.get("symbol") or "").strip()
                market = _market_from_symbol(symbol)
                traded_at_raw = row.get("traded_at") or ""
                traded_at = (
                    datetime.strptime(traded_at_raw, "%Y-%m-%d %H:%M:%S")
                    if traded_at_raw
                    else datetime.now()
                )
                import_id = compute_import_id(batch.account_id, row)
                existing = (
                    db.query(TradeRecord)
                    .filter(
                        TradeRecord.account_id == batch.account_id,
                        TradeRecord.import_id == import_id,
                    )
                    .first()
                )
                if existing:
                    stats["skipped"] += 1
                else:
                    amount = row.get("amount")
                    if amount is None:
                        raise ValueError("缺金额")
                    stock = _ensure_stock(db, symbol, market, str(row.get("stock_name") or ""))
                    record = TradeRecord(
                        account_id=batch.account_id,
                        symbol=symbol,
                        market=market,
                        stock_name=str(row.get("stock_name") or ""),
                        side=str(row.get("side") or "buy"),
                        price=row.get("price"),
                        quantity=row.get("quantity"),
                        amount=float(amount),
                        fee=sum(float(row.get(k) or 0.0) for k in _FEE_KEYS),
                        note="",
                        source="import",
                        import_id=import_id,
                        traded_at=traded_at,
                        settlement_date=(
                            datetime.strptime(row["settlement_date"], "%Y-%m-%d %H:%M:%S")
                            if row.get("settlement_date")
                            else None
                        ),
                        currency=str(row.get("currency") or "CNY"),
                        gross_amount=row.get("gross_amount"),
                        net_amount=row.get("net_amount"),
                        commission=float(row.get("commission") or 0.0),
                        stamp_tax=float(row.get("stamp_tax") or 0.0),
                        transfer_fee=float(row.get("transfer_fee") or 0.0),
                        other_fee=float(row.get("other_fee") or 0.0),
                        trade_no=str(row.get("trade_no") or "") or None,
                        order_no=str(row.get("order_no") or "") or None,
                        raw_payload=row.get("raw") or {},
                        sync_status="none",
                    )
                    db.add(record)
                    db.flush()

                    # 现金增量:买 -净额 / 卖、分红 +净额;划转按净额符号(负数即出金)
                    net = float(row.get("net_amount") or amount)
                    if record.side == "buy":
                        stats["cash_delta"] -= net
                    elif record.side in ("sell", "dividend"):
                        stats["cash_delta"] += net
                    elif record.side == "transfer":
                        stats["cash_delta"] += net

                    if record.side in ("buy", "sell"):
                        touched_stocks.add((symbol, market))
                    record.sync_status = "synced"
                    stats["created"] += 1
        except Exception as e:  # noqa: BLE001 —— 单行失败(savepoint 回滚)不阻塞整批
            stats["errors"] += 1
            errors.append(f"第 {idx + 1} 行入库失败: {e}")

    # 回放重建涉及标的的持仓(幂等,编辑/删除后重放一致)
    for symbol, market in touched_stocks:
        stock = db.query(Stock).filter(Stock.symbol == symbol, Stock.market == market).first()
        if stock:
            _replay_position(db, batch.account_id, stock)

    if stats["cash_delta"]:
        account.available_funds = (account.available_funds or 0.0) + round(stats["cash_delta"], 2)

    batch.status = "confirmed"
    batch.confirmed_at = datetime.now()
    batch.stats = {**stats, "error_details": errors[:20]}
    db.commit()
    logger.info(
        f"导入批次 {batch.id} 确认: created={stats['created']} skipped={stats['skipped']} "
        f"errors={stats['errors']} cash_delta={stats['cash_delta']:.2f}"
    )
    return batch.stats
