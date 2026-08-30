"""交易/交割单导入单元测试(解析、去重、同步持仓/资金、重放幂等)。"""
from __future__ import annotations

import io
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.core.trade_importer import (
    _normalize_side,
    confirm_import,
    compute_import_id,
    parse_trade_file,
)
from src.web.database import Base
import src.web.models  # noqa: F401
from src.web.models import (
    Account,
    PortfolioDailyReview,
    Position,
    PositionTrade,
    Stock,
    TradeImportBatch,
    TradeRecord,
)

CSV_UTF8 = """证券代码,证券名称,买卖方向,成交价格,成交数量,成交金额,手续费,印花税,过户费,发生金额,成交时间,合同编号
600519,贵州茅台,证券买入,1700.00,100,170000.00,25.50,170.00,1.70,170197.20,2026-08-10 09:31:00,HT20260810001
600519,贵州茅台,证券卖出,1720.00,100,172000.00,25.60,172.00,1.70,171800.70,2026-08-11 14:55:00,HT20260811002
000725,京东方A,证券买入,4.20,1000,4200.00,5.00,4.20,1.00,4210.20,2026-08-12 10:00:00,HT20260812003
"""

CSV_GBK = CSV_UTF8.encode("gbk")
CSV_MIN = """代码,名称,操作,成交价,数量,发生金额,成交时间
300750,宁德时代,买入,180.5,200,36100,2026-08-13 09:35
"""


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = Session()
    yield session
    session.close()


@pytest.fixture()
def account(db):
    acc = Account(name="导入测试户", available_funds=100000.0)
    db.add(acc)
    db.commit()
    return acc


def _make_batch(account_id: int, parsed: dict, status="preview") -> TradeImportBatch:
    return TradeImportBatch(
        id=uuid.uuid4().hex,
        account_id=account_id,
        filename="test.csv",
        status=status,
        rows=parsed["rows"],
        warnings=parsed["warnings"],
        stats={},
    )


def test_parse_csv_generic_cn_headers():
    parsed = parse_trade_file(CSV_UTF8.encode("utf-8"), "a.csv")
    assert len(parsed["rows"]) == 3
    row = parsed["rows"][0]
    assert row["symbol"] == "600519"
    assert row["side"] == "buy"
    assert row["price"] == 1700.0
    assert row["quantity"] == 100
    assert row["net_amount"] == 170197.20
    assert row["amount"] == 170197.20
    assert row["traded_at"] == "2026-08-10 09:31:00"
    assert row["trade_no"] == "HT20260810001"
    # 费用拆分
    assert row["commission"] == 25.50
    assert row["stamp_tax"] == 170.0
    assert row["transfer_fee"] == 1.70


def test_parse_csv_gbk_encoding():
    parsed = parse_trade_file(CSV_GBK, "gbk.csv")
    assert parsed["rows"][0]["stock_name"] == "贵州茅台"


def test_parse_minimal_headers_derives_amount():
    """极简列:无成交金额列时按 价格×数量 推算并给 warning。"""
    parsed = parse_trade_file(CSV_MIN.encode("utf-8"), "m.csv")
    row = parsed["rows"][0]
    assert row["symbol"] == "300750"
    assert row["side"] == "buy"
    assert row["gross_amount"] == 36100.0  # 180.5 * 200
    assert any("金额" in w for w in row["warnings"])


def test_parse_bad_header_raises():
    content = b"foo,bar\n1,2\n"
    with pytest.raises(RuntimeError):
        parse_trade_file(content, "bad.csv")


def test_normalize_side_variants():
    assert _normalize_side("证券买入") == "buy"
    assert _normalize_side("担保品卖出") == "sell"
    assert _normalize_side("红利入账") == "dividend"
    assert _normalize_side("转入") == "transfer"
    assert _normalize_side("未知操作") == "buy"


def test_import_id_dedupes_on_business_keys(account):
    row = {"trade_no": "T1", "order_no": "", "traded_at": "2026-08-10 09:31:00",
           "symbol": "600519", "side": "buy", "amount": 170197.2}
    other = dict(row, traded_at="2026-08-11 09:31:00")
    assert compute_import_id(account.id, row) == compute_import_id(account.id, dict(row))
    assert compute_import_id(account.id, row) != compute_import_id(account.id, other)


def test_confirm_import_syncs_positions_and_cash(db, account):
    parsed = parse_trade_file(CSV_UTF8.encode("utf-8"), "a.csv")
    batch = _make_batch(account.id, parsed)
    db.add(batch)
    db.commit()

    stats = confirm_import(batch, db)
    assert stats["created"] == 3
    assert stats["skipped"] == 0
    assert stats["errors"] == 0

    records = db.query(TradeRecord).order_by(TradeRecord.traded_at).all()
    assert len(records) == 3
    assert all(r.sync_status == "synced" for r in records)
    assert all(r.currency == "CNY" for r in records)
    buy = records[0]
    assert buy.gross_amount == 170000.0
    assert buy.settlement_date is None

    # 持仓:600519 买 100 卖 100 → 清仓;000725 持仓 1000
    stocks = {s.symbol: s for s in db.query(Stock).all()}
    pos = (
        db.query(Position)
        .join(Stock, Stock.id == Position.stock_id)
        .filter(Stock.symbol == "600519")
        .first()
    )
    assert pos is not None and pos.quantity == 0 and pos.status == "closed"
    pos2 = (
        db.query(Position)
        .join(Stock, Stock.id == Position.stock_id)
        .filter(Stock.symbol == "000725")
        .first()
    )
    assert pos2 is not None and pos2.quantity == 1000
    assert pos2.cost_price > 0
    # PositionTrade 流水已重建
    assert db.query(PositionTrade).count() >= 3

    # 现金:100000 - 170197.20 + 171800.70 - 4210.20 = 97393.30
    db.refresh(account)
    assert account.available_funds == pytest.approx(97393.30, abs=0.01)


def test_confirm_import_is_idempotent(db, account):
    """同一文件重复确认:第二次全部 skipped,持仓/资金不再漂移。"""
    parsed = parse_trade_file(CSV_UTF8.encode("utf-8"), "a.csv")
    batch1 = _make_batch(account.id, parsed)
    db.add(batch1)
    db.commit()
    confirm_import(batch1, db)
    db.refresh(account)
    cash_after_first = account.available_funds
    pos_count = db.query(Position).count()

    batch2 = _make_batch(account.id, parsed)
    db.add(batch2)
    db.commit()
    stats = confirm_import(batch2, db)
    assert stats["skipped"] == 3 and stats["created"] == 0
    db.refresh(account)
    assert account.available_funds == cash_after_first
    assert db.query(Position).count() == pos_count


def test_replay_position_survives_trade_deletion(db, account):
    """删除一笔已同步交易后重放:持仓数量/成本可重复计算。"""
    parsed = parse_trade_file(CSV_UTF8.encode("utf-8"), "a.csv")
    batch = _make_batch(account.id, parsed)
    db.add(batch)
    db.commit()
    confirm_import(batch, db)

    from src.core.trade_importer import _replay_position

    stock = db.query(Stock).filter(Stock.symbol == "000725").first()
    pos = db.query(Position).filter(Position.stock_id == stock.id).first()
    assert pos.quantity == 1000

    # 删除买入记录的一半数量场景改为直接删该标的唯一交易 → 重放后清仓
    trade = (
        db.query(TradeRecord)
        .filter(TradeRecord.symbol == "000725")
        .first()
    )
    db.delete(trade)
    db.commit()
    _replay_position(db, account.id, stock)
    db.refresh(pos)
    assert pos.quantity == 0 and pos.status == "closed"
