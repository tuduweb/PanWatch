"""每日持仓复盘单元测试(截面重建、指标计算、落库幂等)。"""
from __future__ import annotations

import uuid
from datetime import date, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.web.database import Base
import src.web.models  # noqa: F401
from src.web.models import (
    Account,
    PortfolioDailyReview,
    Position,
    Stock,
    TradeImportBatch,
)
from src.core.trade_importer import confirm_import, parse_trade_file


CSV = """证券代码,证券名称,买卖方向,成交价格,成交数量,成交金额,手续费,发生金额,成交时间
600519,贵州茅台,证券买入,1700.00,100,170000.00,25.50,170197.20,2026-08-10 09:31:00
000725,京东方A,证券买入,4.20,1000,4200.00,5.00,4210.20,2026-08-10 10:00:00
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
def seeded_account(db):
    """导入两笔买入(2026-08-10)形成持仓。"""
    acc = Account(name="复盘户", available_funds=100000.0)
    db.add(acc)
    db.commit()
    parsed = parse_trade_file(CSV.encode("utf-8"), "t.csv")
    batch = TradeImportBatch(
        id=uuid.uuid4().hex,
        account_id=acc.id,
        filename="t.csv",
        status="preview",
        rows=parsed["rows"],
        warnings=parsed["warnings"],
        stats={},
    )
    db.add(batch)
    db.commit()
    confirm_import(batch, db)
    return acc


def test_review_generated_with_positions(db, seeded_account, monkeypatch):
    """复盘日(持仓建仓日)生成复盘:含个股截面与组合指标。"""
    from src.core.portfolio_review import generate_review, serialize_review

    # 行情缺失降级:close_price 为 None,权重为 0,但持仓截面仍在
    review = generate_review(db, date(2026, 8, 10), seeded_account.id, force=True)
    data = serialize_review(review)
    assert data["review_date"] == "2026-08-10"
    assert data["account_id"] == seeded_account.id
    symbols = {p["symbol"] for p in data["positions"]}
    assert symbols == {"600519", "000725"}
    assert data["metrics"]["position_count"] == 2
    assert data["metrics"]["trades_today"] == 2
    assert "今日总结" in data["ai_summary"]  # AI 不可用时回退规则文本(六段结构)


def test_review_idempotent_unless_forced(db, seeded_account):
    from src.core.portfolio_review import generate_review

    r1 = generate_review(db, date(2026, 8, 10), seeded_account.id)
    assert r1.id is not None
    r2 = generate_review(db, date(2026, 8, 10), seeded_account.id)
    assert r2.id == r1.id  # 不 force 时返回已有复盘
    assert db.query(PortfolioDailyReview).count() == 1


def test_review_range_generate_in_api(db, seeded_account, monkeypatch):
    """API:区间生成 + 列表 + 详情(空持仓日也生成空截面复盘)。"""
    from fastapi.testclient import TestClient
    from src.web.app import app
    from src.web.database import get_db

    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    try:
        client = TestClient(app)
        r = client.post(
            "/api/portfolio/reviews/generate",
            json={"date_from": "2026-08-10", "date_to": "2026-08-11", "account_id": seeded_account.id},
        )
        assert r.status_code == 200, r.text
        body = r.json()["data"]
        assert body["generated"] == 2

        r2 = client.get("/api/portfolio/reviews", params={"account_id": seeded_account.id})
        assert r2.status_code == 200
        assert len(r2.json()["data"]) == 2

        r3 = client.get(
            "/api/portfolio/reviews/2026-08-10", params={"account_id": seeded_account.id}
        )
        assert r3.status_code == 200
        assert r3.json()["data"]["metrics"]["position_count"] == 2
    finally:
        app.dependency_overrides.clear()


def test_trade_imports_api_preview_and_confirm(db, seeded_account):
    """导入 API:CSV 上传预览 -> 确认 -> 统计返回。"""
    import io

    from fastapi.testclient import TestClient
    from src.web.app import app
    from src.web.database import get_db

    def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    try:
        client = TestClient(app)
        r = client.post(
            "/api/trade-imports/preview",
            data={"account_id": seeded_account.id},
            files={"file": ("t.csv", io.BytesIO(CSV.encode("utf-8")), "text/csv")},
        )
        assert r.status_code == 200, r.text
        batch = r.json()["data"]
        assert batch["row_count"] == 2
        assert batch["status"] == "preview"

        r2 = client.post(f"/api/trade-imports/{batch['id']}/confirm", json={"sync_positions": True})
        assert r2.status_code == 200, r2.text
        stats = r2.json()["data"]["stats"]
        # 同一批数据在 seeded_account 已导入过 → 全部 skipped(幂等)
        assert stats["skipped"] == 2

        r3 = client.post(f"/api/trade-imports/{batch['id']}/confirm", json={})
        assert r3.status_code == 200  # 重复确认幂等返回
    finally:
        app.dependency_overrides.clear()
