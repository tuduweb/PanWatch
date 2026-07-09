"""交易记录管理 API（独立于 Position，支持手动录入 + 图片识别）"""

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, desc
from sqlalchemy.orm import Session

from src.config import Settings
from src.core.ai_client import AIClient
from src.core.timezone import to_utc
from src.web.database import get_db
from src.web.models import (
    Account,
    AIModel,
    AIService,
    Position,
    PositionTrade,
    Stock,
    TradeRecord,
    TradeRecognitionBatch,
)

logger = logging.getLogger(__name__)
router = APIRouter()

DATA_DIR = os.environ.get("DATA_DIR", "./data")
UPLOAD_DIR = os.path.join(DATA_DIR, "trade_uploads")

RECOGNITION_SYSTEM_PROMPT = """你是一个 A 股交易记录识别助手。请从用户上传的券商成交截图中提取交易信息。

券商可能包括：同花顺、东方财富、通达信、华泰证券、招商证券等。

输出 JSON 格式（不要输出其他内容，只输出 JSON）：
{
  "trades": [
    {
      "symbol": "600519",
      "name": "贵州茅台",
      "market": "CN",
      "side": "buy",
      "price": 1680.50,
      "quantity": 100,
      "amount": 168050.00,
      "fee": 5.00,
      "traded_at": "2026-07-03 10:30:00",
      "note": ""
    }
  ],
  "confidence": 0.95,
  "warnings": []
}

规则：
- symbol 必须是 6 位纯数字（A 股代码）
- side 只能是 buy 或 sell
- amount = price × quantity（含手续费时与 price×qty 可能略有差异，以截图显示金额为准）
- fee 为手续费/佣金，截图未显示则为 0
- traded_at 格式 YYYY-MM-DD HH:MM:SS，截图无时间则设为 null
- 一张图可能包含多笔交易，全部提取
- 无法确定的字段设为 null
- confidence 为整体识别置信度 0~1
- warnings 列出识别中遇到的问题（如模糊、部分遮挡等）"""

VALID_SIDES = frozenset({"buy", "sell", "dividend", "transfer"})
VALID_SOURCES = frozenset({"manual", "image", "import"})
VALID_MARKETS = frozenset({"CN", "HK", "US"})

# 图片压缩参数：AI 识别不需要高分辨率，限制长边 1280 + JPEG 质量 75 即可
_IMAGE_MAX_LONG_SIDE = 1280
_IMAGE_JPEG_QUALITY = 75
_IMAGE_MAX_SIZE_BYTES = 1_500_000  # 单张压缩后上限 ~1.5MB（base64 后约 2MB）


def _compress_image(content: bytes, max_long_side: int = _IMAGE_MAX_LONG_SIDE, quality: int = _IMAGE_JPEG_QUALITY) -> bytes:
    """压缩图片：缩放长边 + 转 JPEG 压缩，确保 base64 后不超过 API 限制。"""
    from PIL import Image

    img = Image.open(BytesIO(content))

    # 如果是 RGBA（如 PNG 透明），转 RGB
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")

    # 缩放：长边不超过 max_long_side
    w, h = img.size
    if max(w, h) > max_long_side:
        ratio = max_long_side / max(w, h)
        new_w = int(w * ratio)
        new_h = int(h * ratio)
        img = img.resize((new_w, new_h), Image.LANCZOS)

    # 输出为 JPEG
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    result = buf.getvalue()

    # 如果仍然超过大小限制，逐步降低质量
    while len(result) > _IMAGE_MAX_SIZE_BYTES and quality > 30:
        quality -= 10
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        result = buf.getvalue()

    return result


# ──────────────── Pydantic Models ────────────────


class TradeRecordCreate(BaseModel):
    """手动创建交易记录"""

    account_id: int
    symbol: str = Field(min_length=1, description="股票代码")
    market: str = Field(default="CN", description="市场: CN/HK/US")
    stock_name: str = Field(default="", description="股票名称")
    side: str = Field(description="方向: buy/sell/dividend/transfer")
    price: float | None = Field(default=None, description="成交单价")
    quantity: int | None = Field(default=None, description="成交数量")
    amount: float = Field(description="成交金额")
    fee: float = Field(default=0, description="手续费")
    note: str | None = Field(default=None, description="备注")
    source: str = Field(default="manual", description="来源: manual/image/import")
    image_batch_id: str | None = Field(default=None, description="图片识别批次 ID")
    position_id: int | None = Field(default=None, description="关联持仓 ID")
    traded_at: datetime = Field(description="成交时间")

    @field_validator("side")
    @classmethod
    def validate_side(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in VALID_SIDES:
            raise ValueError(f"方向只能是 {', '.join(sorted(VALID_SIDES))}")
        return v

    @field_validator("market")
    @classmethod
    def validate_market(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in VALID_MARKETS:
            raise ValueError(f"市场只能是 {', '.join(sorted(VALID_MARKETS))}")
        return v

    @field_validator("source")
    @classmethod
    def validate_source(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in VALID_SOURCES:
            raise ValueError(f"来源只能是 {', '.join(sorted(VALID_SOURCES))}")
        return v


class TradeRecordUpdate(BaseModel):
    """编辑交易记录"""

    symbol: str | None = None
    market: str | None = None
    stock_name: str | None = None
    side: str | None = None
    price: float | None = None
    quantity: int | None = None
    amount: float | None = None
    fee: float | None = None
    note: str | None = None
    position_id: int | None = None
    traded_at: datetime | None = None

    @field_validator("side")
    @classmethod
    def validate_side(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip().lower()
        if v not in VALID_SIDES:
            raise ValueError(f"方向只能是 {', '.join(sorted(VALID_SIDES))}")
        return v

    @field_validator("market")
    @classmethod
    def validate_market(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip().upper()
        if v not in VALID_MARKETS:
            raise ValueError(f"市场只能是 {', '.join(sorted(VALID_MARKETS))}")
        return v


class RecognizedTrade(BaseModel):
    """识别结果中的单条交易"""

    symbol: str | None = None
    name: str | None = None
    market: str = "CN"
    side: str = "buy"
    price: float | None = None
    quantity: int | None = None
    amount: float | None = None
    fee: float = 0
    traded_at: str | None = None
    note: str = ""


class TradeRecordConfirmRequest(BaseModel):
    """确认识别结果"""

    batch_id: str
    account_id: int
    trades: list[RecognizedTrade]


class TradeRecordResponse(BaseModel):
    id: int
    account_id: int
    symbol: str
    market: str
    stock_name: str
    side: str
    price: float | None
    quantity: int | None
    amount: float
    fee: float
    note: str | None
    source: str
    image_batch_id: str | None
    position_id: int | None
    traded_at: datetime
    created_at: datetime | None
    updated_at: datetime | None
    # 关联信息
    account_name: str | None = None

    model_config = {"from_attributes": True}


# ──────────────── Helpers ────────────────


def _get_ai_client(db: Session, model_id: int | None = None) -> AIClient:
    """获取 AI 客户端实例。"""
    model = None
    service = None

    if model_id:
        model = db.query(AIModel).filter(AIModel.id == model_id).first()

    if not model:
        model = db.query(AIModel).filter(AIModel.is_default == True).first()  # noqa: E712

    if not model:
        model = db.query(AIModel).first()

    if model:
        service = db.query(AIService).filter(AIService.id == model.service_id).first()

    if model and service:
        return AIClient(
            base_url=service.base_url,
            api_key=service.api_key,
            model=model.model,
        )

    settings = Settings()
    return AIClient(
        base_url=settings.ai_base_url,
        api_key=settings.ai_api_key,
        model=settings.ai_model,
    )


def _normalize_traded_at(dt: datetime | None) -> datetime:
    """统一成交时间为 UTC naive，供数据库存储。"""
    if dt is None:
        return datetime.now(timezone.utc).replace(tzinfo=None)
    return to_utc(dt).replace(tzinfo=None)


def _serialize_trade_record(record: TradeRecord) -> dict:
    """序列化交易记录为字典。"""
    return {
        "id": record.id,
        "account_id": record.account_id,
        "symbol": record.symbol,
        "market": record.market,
        "stock_name": record.stock_name,
        "side": record.side,
        "price": record.price,
        "quantity": record.quantity,
        "amount": record.amount,
        "fee": record.fee,
        "note": record.note,
        "source": record.source,
        "image_batch_id": record.image_batch_id,
        "position_id": record.position_id,
        "traded_at": record.traded_at,
        "created_at": record.created_at,
        "updated_at": record.updated_at,
        "account_name": record.account.name if record.account else None,
    }


def _try_match_stock(db: Session, symbol: str, market: str) -> Stock | None:
    """尝试在 Stock 表中查找匹配的股票。"""
    return db.query(Stock).filter(
        Stock.symbol == symbol,
        Stock.market == market,
    ).first()


def _try_match_position(db: Session, account_id: int, stock_id: int) -> Position | None:
    """尝试查找匹配的 open 持仓。"""
    return db.query(Position).filter(
        Position.account_id == account_id,
        Position.stock_id == stock_id,
        Position.status == "open",
    ).first()


def _ensure_stock(db: Session, symbol: str, market: str, name: str = "") -> Stock:
    """确保 Stock 存在，不存在则创建。"""
    stock = _try_match_stock(db, symbol, market)
    if stock:
        # 更新名称（如果提供了更好的名称）
        if name and not stock.name:
            stock.name = name
        return stock

    stock = Stock(
        symbol=symbol,
        name=name or symbol,
        market=market,
    )
    db.add(stock)
    db.flush()
    logger.info(f"自动创建股票: {symbol} ({name})")
    return stock


# ──────────────── CRUD Endpoints ────────────────


@router.get("", response_model=list[TradeRecordResponse])
def list_trade_records(
    account_id: int | None = None,
    symbol: str | None = None,
    side: str | None = None,
    source: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """交易记录列表，支持筛选和分页"""
    query = db.query(TradeRecord)

    if account_id is not None:
        query = query.filter(TradeRecord.account_id == account_id)
    if symbol:
        query = query.filter(TradeRecord.symbol == symbol)
    if side:
        query = query.filter(TradeRecord.side == side.strip().lower())
    if source:
        query = query.filter(TradeRecord.source == source.strip().lower())
    if date_from:
        query = query.filter(TradeRecord.traded_at >= date_from)
    if date_to:
        query = query.filter(TradeRecord.traded_at <= date_to)

    offset = (page - 1) * page_size
    records = (
        query.order_by(TradeRecord.traded_at.desc(), TradeRecord.id.desc())
        .offset(offset)
        .limit(page_size)
        .all()
    )
    return [_serialize_trade_record(r) for r in records]


@router.post("", response_model=TradeRecordResponse)
def create_trade_record(data: TradeRecordCreate, db: Session = Depends(get_db)):
    """手动创建交易记录"""
    # 验证账户
    account = db.query(Account).filter(Account.id == data.account_id).first()
    if not account:
        raise HTTPException(400, "账户不存在")

    # 自动查找或创建 Stock
    stock = _try_match_stock(db, data.symbol, data.market)
    if not stock:
        _ensure_stock(db, data.symbol, data.market, data.stock_name)

    # 自动匹配持仓（可选）
    position_id = data.position_id
    if position_id is None and stock and data.side in ("buy", "sell"):
        pos = _try_match_position(db, data.account_id, stock.id)
        if pos:
            position_id = pos.id

    traded_at = _normalize_traded_at(data.traded_at)

    record = TradeRecord(
        account_id=data.account_id,
        symbol=data.symbol,
        market=data.market,
        stock_name=data.stock_name,
        side=data.side,
        price=data.price,
        quantity=data.quantity,
        amount=data.amount,
        fee=data.fee,
        note=data.note,
        source=data.source,
        image_batch_id=data.image_batch_id,
        position_id=position_id,
        traded_at=traded_at,
    )
    db.add(record)
    db.commit()
    db.refresh(record)

    logger.info(
        f"创建交易记录: {account.name} {data.side} {data.symbol} "
        f"×{data.quantity}@{data.price} (来源: {data.source})"
    )
    return _serialize_trade_record(record)


@router.put("/{record_id}", response_model=TradeRecordResponse)
def update_trade_record(
    record_id: int, data: TradeRecordUpdate, db: Session = Depends(get_db)
):
    """编辑交易记录"""
    record = db.query(TradeRecord).filter(TradeRecord.id == record_id).first()
    if not record:
        raise HTTPException(404, "交易记录不存在")

    if data.symbol is not None:
        record.symbol = data.symbol
    if data.market is not None:
        record.market = data.market
    if data.stock_name is not None:
        record.stock_name = data.stock_name
    if data.side is not None:
        record.side = data.side
    if data.price is not None:
        record.price = data.price
    if data.quantity is not None:
        record.quantity = data.quantity
    if data.amount is not None:
        record.amount = data.amount
    if data.fee is not None:
        record.fee = data.fee
    if data.note is not None:
        record.note = data.note
    if data.position_id is not None:
        record.position_id = data.position_id
    if data.traded_at is not None:
        record.traded_at = _normalize_traded_at(data.traded_at)

    db.commit()
    db.refresh(record)

    logger.info(f"编辑交易记录 #{record_id}")
    return _serialize_trade_record(record)


@router.delete("/{record_id}")
def delete_trade_record(record_id: int, db: Session = Depends(get_db)):
    """删除交易记录"""
    record = db.query(TradeRecord).filter(TradeRecord.id == record_id).first()
    if not record:
        raise HTTPException(404, "交易记录不存在")

    db.delete(record)
    db.commit()
    logger.info(f"删除交易记录 #{record_id}")
    return {"success": True}


# ──────────────── Image Recognition ────────────────


@router.post("/recognize")
async def recognize_trades(
    images: list[UploadFile] = File(..., description="券商截图（1~5 张）"),
    account_id: int | None = Form(default=None),
    model_id: int | None = Form(default=None),
    db: Session = Depends(get_db),
):
    """上传券商截图，AI 识别交易信息"""
    if not images:
        raise HTTPException(400, "请上传至少一张图片")
    if len(images) > 5:
        raise HTTPException(400, "最多上传 5 张图片")

    # 生成批次 ID
    batch_id = uuid.uuid4().hex[:12]

    # 保存图片
    batch_dir = Path(UPLOAD_DIR) / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True)

    image_paths: list[str] = []
    for i, img in enumerate(images):
        content = await img.read()

        # 压缩图片（原图可能很大，base64 后会超过 API 限制）
        try:
            compressed = _compress_image(content)
            logger.debug(
                f"图片 {i} 压缩: {len(content)} → {len(compressed)} bytes "
                f"({round(len(compressed) / len(content) * 100)}%)"
            )
            content = compressed
        except Exception as e:
            logger.warning(f"图片 {i} 压缩失败，使用原图: {e}")

        ext = ".jpg"  # 压缩后统一 JPEG
        file_path = batch_dir / f"image_{i}{ext}"
        file_path.write_bytes(content)
        image_paths.append(str(file_path))

    logger.info(f"保存 {len(image_paths)} 张图片到批次 {batch_id}")

    # 调用 AI 识别
    ai_client = _get_ai_client(db, model_id)
    try:
        raw_response = await ai_client.chat(
            system_prompt=RECOGNITION_SYSTEM_PROMPT,
            user_content="请识别这些券商截图中的交易信息",
            images=image_paths,
            temperature=0.1,
        )
    except Exception as e:
        logger.error(f"AI 识别调用失败: {e}")
        raise HTTPException(502, f"AI 识别失败: {e}")

    # 解析 AI 返回的 JSON
    try:
        # 尝试从 markdown code block 中提取 JSON
        response_text = raw_response.strip()
        if response_text.startswith("```"):
            lines = response_text.split("\n")
            # 去掉首尾的 ``` 行
            json_lines = []
            in_block = False
            for line in lines:
                if line.strip().startswith("```"):
                    in_block = not in_block
                    continue
                if in_block:
                    json_lines.append(line)
            response_text = "\n".join(json_lines)

        result = json.loads(response_text)
    except json.JSONDecodeError:
        logger.warning(f"AI 返回非 JSON: {raw_response[:200]}")
        result = {
            "trades": [],
            "confidence": 0,
            "warnings": ["AI 返回格式异常，无法解析交易信息"],
            "raw_response": raw_response,
        }

    # 保存批次记录
    batch = TradeRecognitionBatch(
        id=batch_id,
        account_id=account_id,
        image_count=len(image_paths),
        status="pending",
        raw_result=result,
    )
    db.add(batch)
    db.commit()

    return {
        "batch_id": batch_id,
        "trades": result.get("trades", []),
        "confidence": result.get("confidence", 0),
        "warnings": result.get("warnings", []),
    }


@router.post("/confirm")
def confirm_recognition(data: TradeRecordConfirmRequest, db: Session = Depends(get_db)):
    """确认识别结果，批量创建交易记录"""
    # 验证批次
    batch = db.query(TradeRecognitionBatch).filter(
        TradeRecognitionBatch.id == data.batch_id
    ).first()
    if not batch:
        raise HTTPException(404, "识别批次不存在")
    if batch.status == "confirmed":
        raise HTTPException(400, "该批次已确认")

    # 验证账户
    account = db.query(Account).filter(Account.id == data.account_id).first()
    if not account:
        raise HTTPException(400, "账户不存在")

    created_records: list[dict] = []
    for trade_data in data.trades:
        if not trade_data.symbol:
            continue

        # 自动查找或创建 Stock
        market = trade_data.market or "CN"
        stock = _try_match_stock(db, trade_data.symbol, market)
        if not stock:
            stock = _ensure_stock(
                db, trade_data.symbol, market, trade_data.name or ""
            )

        # 自动匹配持仓
        position_id = None
        if trade_data.side in ("buy", "sell"):
            pos = _try_match_position(db, data.account_id, stock.id)
            if pos:
                position_id = pos.id

        # 解析成交时间
        traded_at = datetime.now(timezone.utc).replace(tzinfo=None)
        if trade_data.traded_at:
            try:
                traded_at = datetime.strptime(
                    trade_data.traded_at, "%Y-%m-%d %H:%M:%S"
                )
            except ValueError:
                try:
                    traded_at = datetime.strptime(trade_data.traded_at, "%Y-%m-%d")
                except ValueError:
                    pass

        # 计算金额
        amount = trade_data.amount
        if amount is None and trade_data.price is not None and trade_data.quantity is not None:
            amount = round(trade_data.price * trade_data.quantity, 4)
        elif amount is None:
            amount = 0

        record = TradeRecord(
            account_id=data.account_id,
            symbol=trade_data.symbol,
            market=market,
            stock_name=trade_data.name or "",
            side=trade_data.side or "buy",
            price=trade_data.price,
            quantity=trade_data.quantity,
            amount=amount,
            fee=trade_data.fee or 0,
            note=trade_data.note or "",
            source="image",
            image_batch_id=data.batch_id,
            position_id=position_id,
            traded_at=traded_at,
        )
        db.add(record)
        created_records.append(_serialize_trade_record(record))

    # 更新批次状态
    batch.status = "confirmed"
    db.commit()

    logger.info(
        f"确认识别批次 {data.batch_id}: 创建 {len(created_records)} 条交易记录"
    )
    return {
        "batch_id": data.batch_id,
        "created_count": len(created_records),
        "records": created_records,
    }


# ──────────────── Statistics ────────────────


@router.get("/stats")
def trade_records_stats(
    account_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    db: Session = Depends(get_db),
):
    """交易统计（按月/按股票汇总）"""
    query = db.query(TradeRecord)

    if account_id is not None:
        query = query.filter(TradeRecord.account_id == account_id)
    if date_from:
        query = query.filter(TradeRecord.traded_at >= date_from)
    if date_to:
        query = query.filter(TradeRecord.traded_at <= date_to)

    records = query.all()

    # 按月汇总
    monthly: dict[str, dict] = {}
    # 按股票汇总
    by_symbol: dict[str, dict] = {}

    total_buy_amount = 0.0
    total_sell_amount = 0.0
    total_fee = 0.0
    total_buy_count = 0
    total_sell_count = 0

    for r in records:
        # 月度汇总
        month_key = (r.traded_at or datetime.min).strftime("%Y-%m")
        if month_key not in monthly:
            monthly[month_key] = {
                "buy_amount": 0.0,
                "sell_amount": 0.0,
                "buy_count": 0,
                "sell_count": 0,
                "fee": 0.0,
                "net_amount": 0.0,
            }
        m = monthly[month_key]

        # 股票汇总
        sym_key = f"{r.symbol}.{r.market}"
        if sym_key not in by_symbol:
            by_symbol[sym_key] = {
                "symbol": r.symbol,
                "market": r.market,
                "stock_name": r.stock_name,
                "buy_amount": 0.0,
                "sell_amount": 0.0,
                "buy_count": 0,
                "sell_count": 0,
                "fee": 0.0,
                "net_amount": 0.0,
            }
        s = by_symbol[sym_key]

        amount = float(r.amount or 0)
        fee = float(r.fee or 0)

        if r.side == "buy":
            m["buy_amount"] += amount
            m["buy_count"] += 1
            s["buy_amount"] += amount
            s["buy_count"] += 1
            total_buy_amount += amount
            total_buy_count += 1
        elif r.side == "sell":
            m["sell_amount"] += amount
            m["sell_count"] += 1
            s["sell_amount"] += amount
            s["sell_count"] += 1
            total_sell_amount += amount
            total_sell_count += 1

        m["fee"] += fee
        m["net_amount"] = round(m["sell_amount"] - m["buy_amount"], 4)
        s["fee"] += fee
        s["net_amount"] = round(s["sell_amount"] - s["buy_amount"], 4)
        total_fee += fee

    # 按月排序
    monthly_list = [
        {"month": k, **v}
        for k, v in sorted(monthly.items(), reverse=True)
    ]
    # 按净金额排序
    symbol_list = sorted(
        [{"key": k, **v} for k, v in by_symbol.items()],
        key=lambda x: x["net_amount"],
        reverse=True,
    )

    return {
        "total": {
            "buy_amount": round(total_buy_amount, 4),
            "sell_amount": round(total_sell_amount, 4),
            "buy_count": total_buy_count,
            "sell_count": total_sell_count,
            "fee": round(total_fee, 4),
            "net_amount": round(total_sell_amount - total_buy_amount, 4),
        },
        "monthly": monthly_list,
        "by_symbol": symbol_list,
    }
