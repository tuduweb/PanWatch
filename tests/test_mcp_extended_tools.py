"""MCP 阶段二扩展工具测试(导入预览/确认/批量写入/复盘),PAT 权限 + 审计。"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.web.api import mcp as mcp_api
from src.web.api import pats as pats_api
from src.web.database import Base, get_db
import src.web.models  # noqa: F401
from src.web.models import Account

CSV = """证券代码,证券名称,买卖方向,成交价格,成交数量,成交金额,手续费,发生金额,成交时间
600519,贵州茅台,证券买入,1700.00,100,170000.00,25.50,170197.20,2026-08-10 09:31:00
600519,贵州茅台,证券卖出,1720.00,100,172000.00,25.60,171800.70,2026-08-11 14:55:00
"""


@pytest.fixture()
def client_and_session(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine)

    def _db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(mcp_api, "SessionLocal", TestSession)

    app = FastAPI()
    app.include_router(pats_api.router, prefix="/api/pats")
    app.include_router(mcp_api.router, prefix="/mcp")
    app.dependency_overrides[get_db] = _db
    return TestClient(app), TestSession


def _create_pat(client, scopes=None):
    resp = client.post("/api/pats", json={"name": "t", "scopes": scopes})
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def _rpc(method, params=None, rid=1):
    body = {"jsonrpc": "2.0", "method": method}
    if rid is not None:
        body["id"] = rid
    if params is not None:
        body["params"] = params
    return body


def test_tools_list_includes_extended_tools(client_and_session):
    client, _ = client_and_session
    token = _create_pat(client)
    r = client.post("/mcp", json=_rpc("tools/list"), headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    for name in (
        "trade_imports.preview",
        "trade_imports.confirm",
        "trade_records.list",
        "trade_records.create.batch",
        "portfolio_reviews.generate",
        "portfolio_reviews.list",
        "portfolio_reviews.get",
    ):
        assert name in tools, name
    assert tools["trade_imports.confirm"]["access"] == "write"
    assert tools["trade_imports.confirm"]["risk_level"] == "medium"


def test_write_tool_requires_write_scope(client_and_session):
    client, _ = client_and_session
    token = _create_pat(client, scopes=["mcp:read"])
    r = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "portfolio_reviews.generate", "arguments": {}}),
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    assert r.json()["error"]["message"], "应拒绝: 缺 mcp:write scope"


def test_import_preview_and_confirm_roundtrip(client_and_session):
    client, TestSession = client_and_session
    token = _create_pat(client, scopes=["mcp:read", "mcp:write"])
    headers = {"Authorization": f"Bearer {token}"}

    db = TestSession()
    acc = Account(name="mcp户", available_funds=200000.0)
    db.add(acc)
    db.commit()
    account_id = acc.id
    db.close()

    r = client.post(
        "/mcp",
        json=_rpc(
            "tools/call",
            {
                "name": "trade_imports.preview",
                "arguments": {"account_id": account_id, "csv_text": CSV},
            },
        ),
        headers=headers,
    )
    assert r.status_code == 200, r.text
    result = r.json()["result"]["content"][0]["text"]
    import json

    payload = json.loads(result)
    assert payload["row_count"] == 2
    assert payload["warnings"] == []
    batch_id = payload["batch_id"]

    r2 = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "trade_imports.confirm", "arguments": {"batch_id": batch_id}}),
        headers=headers,
    )
    assert r2.status_code == 200
    confirm = json.loads(r2.json()["result"]["content"][0]["text"])
    assert confirm["created"] == 2
    assert confirm["skipped"] == 0
    assert confirm["cash_delta"] == pytest.approx(171800.70 - 170197.20, abs=0.01)

    # 幂等:再次确认 → skipped
    r3 = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "trade_imports.confirm", "arguments": {"batch_id": batch_id}}),
        headers=headers,
    )
    confirm2 = json.loads(r3.json()["result"]["content"][0]["text"])
    assert confirm2.get("skipped") in (None, 0)  # 已确认批次直接返回既有 stats

    # trade_records.list 可查
    r4 = client.post(
        "/mcp",
        json=_rpc(
            "tools/call",
            {"name": "trade_records.list", "arguments": {"account_id": account_id, "symbol": "600519"}},
        ),
        headers=headers,
    )
    listing = json.loads(r4.json()["result"]["content"][0]["text"])
    assert listing["count"] == 2


def test_create_batch_and_portfolio_generate(client_and_session, monkeypatch):
    """结构化批量写入 + 复盘生成/查询(AI 失败回退规则文本)。"""
    client, TestSession = client_and_session
    token = _create_pat(client, scopes=["mcp:read", "mcp:write"])
    headers = {"Authorization": f"Bearer {token}"}

    db = TestSession()
    acc = Account(name="mcp户2", available_funds=50000.0)
    db.add(acc)
    db.commit()
    account_id = acc.id
    db.close()

    records = [
        {"symbol": "000725", "side": "buy", "price": 4.2, "quantity": 1000,
         "amount": 4200.0, "traded_at": "2026-08-10 10:00:00", "stock_name": "京东方A"},
    ]
    r = client.post(
        "/mcp",
        json=_rpc(
            "tools/call",
            {
                "name": "trade_records.create.batch",
                "arguments": {"account_id": account_id, "records": records},
            },
        ),
        headers=headers,
    )
    import json

    stats = json.loads(r.json()["result"]["content"][0]["text"])
    assert stats["created"] == 1 and stats["errors"] == 0

    r2 = client.post(
        "/mcp",
        json=_rpc(
            "tools/call",
            {"name": "portfolio_reviews.generate", "arguments": {"date": "2026-08-10", "account_id": account_id}},
        ),
        headers=headers,
    )
    review = json.loads(r2.json()["result"]["content"][0]["text"])
    assert review["generated"] == 1
    assert review["reviews"][0]["metrics"]["position_count"] == 1

    r3 = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "portfolio_reviews.get", "arguments": {"date": "2026-08-10"}}),
        headers=headers,
    )
    detail = json.loads(r3.json()["result"]["content"][0]["text"])
    assert detail["positions"][0]["symbol"] == "000725"

    r4 = client.post(
        "/mcp",
        json=_rpc("tools/call", {"name": "portfolio_reviews.list", "arguments": {}}),
        headers=headers,
    )
    assert json.loads(r4.json()["result"]["content"][0]["text"])["count"] >= 1
