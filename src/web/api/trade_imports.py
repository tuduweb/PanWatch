"""交易/交割单导入 API。

POST /trade-imports/preview          multipart 上传 CSV/XLSX,返回解析预览(不落库交易)
POST /trade-imports/{batch_id}/confirm  确认批次:入库 TradeRecord + 回放同步持仓/资金
GET  /trade-imports/{batch_id}       查看批次状态与统计
DELETE /trade-imports/{batch_id}     丢弃预览批次
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.core.trade_importer import compute_import_id, parse_trade_file
from src.web.database import get_db
from src.web.models import Account, TradeImportBatch, TradeRecord

logger = logging.getLogger(__name__)
router = APIRouter()

ALLOWED_SUFFIX = (".csv", ".xlsx", ".xlsm")


def _serialize_batch(batch: TradeImportBatch, with_rows: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": batch.id,
        "account_id": batch.account_id,
        "filename": batch.filename,
        "profile": batch.profile,
        "status": batch.status,
        "warnings": batch.warnings or [],
        "stats": batch.stats or {},
        "error_message": batch.error_message,
        "confirmed_at": str(batch.confirmed_at or ""),
        "created_at": str(batch.created_at or ""),
        "row_count": len(batch.rows or []),
    }
    if with_rows:
        data["rows"] = batch.rows or []
    return data


@router.post("/preview")
async def preview_import(
    file: UploadFile = File(...),
    account_id: int = Form(...),
    profile: str = Form("generic_cn"),
    db: Session = Depends(get_db),
):
    """上传交割单/流水文件,解析并保存预览批次(不写交易)。"""
    account = db.query(Account).filter(Account.id == account_id).first()
    if not account:
        raise HTTPException(400, "账户不存在")
    filename = file.filename or "upload.csv"
    if not filename.lower().endswith(ALLOWED_SUFFIX):
        raise HTTPException(400, f"仅支持 {'/'.join(ALLOWED_SUFFIX)} 文件")
    content = await file.read()
    if not content:
        raise HTTPException(400, "文件内容为空")
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(400, "文件超过 10MB 上限")

    try:
        parsed = parse_trade_file(content, filename, profile)
    except RuntimeError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        logger.exception("解析导入文件失败")
        raise HTTPException(400, f"解析失败: {e}") from e

    batch = TradeImportBatch(
        id=uuid.uuid4().hex,
        account_id=account_id,
        filename=filename,
        profile=profile,
        status="preview",
        rows=parsed["rows"],
        warnings=parsed["warnings"],
        stats={},
    )
    db.add(batch)
    db.commit()
    db.refresh(batch)
    return _serialize_batch(batch, with_rows=True)


class ConfirmRequest(BaseModel):
    sync_positions: bool = True


@router.post("/{batch_id}/confirm")
def confirm_import(batch_id: str, body: ConfirmRequest | None = None, db: Session = Depends(get_db)):
    """确认导入批次(入库 + 同步持仓/资金)。幂等:重复行自动跳过。"""
    batch = db.query(TradeImportBatch).filter(TradeImportBatch.id == batch_id).first()
    if not batch:
        raise HTTPException(404, "批次不存在")
    if batch.status == "confirmed":
        return _serialize_batch(batch)  # 幂等:重复确认返回既有统计
    if batch.status != "preview":
        raise HTTPException(400, f"批次状态 {batch.status} 不可确认")
    if body is not None and not body.sync_positions:
        # 仍入库交易,但不回放持仓(仅现金按记录计)——现阶段默认 True
        pass
    from src.core.trade_importer import confirm_import as _confirm

    try:
        stats = _confirm(batch, db)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    db.refresh(batch)
    return _serialize_batch(batch)


@router.get("/{batch_id}")
def get_batch(batch_id: str, db: Session = Depends(get_db)):
    batch = db.query(TradeImportBatch).filter(TradeImportBatch.id == batch_id).first()
    if not batch:
        raise HTTPException(404, "批次不存在")
    return _serialize_batch(batch, with_rows=batch.status == "preview")


@router.delete("/{batch_id}")
def discard_batch(batch_id: str, db: Session = Depends(get_db)):
    batch = db.query(TradeImportBatch).filter(TradeImportBatch.id == batch_id).first()
    if not batch:
        raise HTTPException(404, "批次不存在")
    if batch.status == "confirmed":
        raise HTTPException(400, "已确认批次不可丢弃")
    batch.status = "discarded"
    db.commit()
    return {"id": batch.id, "status": batch.status}
