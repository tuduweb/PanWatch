"""每日持仓复盘 API。

POST /portfolio/reviews/generate   生成单日或区间复盘(支持 force 重算)
GET  /portfolio/reviews            复盘列表(可按账户/日期过滤)
GET  /portfolio/reviews/{date}     单日详情(含个股截面)
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from src.core.portfolio_review import generate_review, serialize_review
from src.web.database import get_db
from src.web.models import Account, PortfolioDailyReview

logger = logging.getLogger(__name__)
router = APIRouter()


class ReviewGenerateBody(BaseModel):
    # 注意字段不能叫 date:类命名空间中默认值 None 会在 Pydantic 求值 date|None 注解时遮蔽 datetime.date
    review_date: date | None = None
    date_from: date | None = None
    date_to: date | None = None
    account_id: int | None = None  # None = 全账户
    force: bool = Field(default=False, description="已存在时强制重算")


def _validate_range(body: ReviewGenerateBody) -> list[date]:
    if body.review_date:
        return [body.review_date]
    if body.date_from and body.date_to:
        if body.date_from > body.date_to:
            raise HTTPException(400, "date_from 不能晚于 date_to")
        if (body.date_to - body.date_from).days > 92:
            raise HTTPException(400, "区间最长 92 天(防止批量刷 AI 调用)")
        days: list[date] = []
        cur = body.date_from
        while cur <= body.date_to:
            days.append(cur)
            cur += timedelta(days=1)
        return days
    # 默认今天
    return [date.today()]


@router.post("/reviews/generate")
def generate(body: ReviewGenerateBody, db: Session = Depends(get_db)):
    """生成单日或日期区间复盘;account_id 为空表示全账户汇总。"""
    if body.account_id is not None:
        if not db.query(Account).filter(Account.id == body.account_id).first():
            raise HTTPException(400, "账户不存在")
    results = []
    errors = []
    for day in _validate_range(body):
        try:
            review = generate_review(db, day, body.account_id, force=body.force)
            results.append(serialize_review(review))
        except Exception as e:  # noqa: BLE001 —— 单日失败不阻塞区间
            logger.exception(f"生成复盘失败 {day}")
            errors.append({"date": day.isoformat(), "error": str(e)})
    return {"generated": len(results), "reviews": results, "errors": errors}


@router.get("/reviews")
def list_reviews(
    account_id: int | None = Query(None),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    limit: int = Query(30, ge=1, le=200),
    db: Session = Depends(get_db),
):
    query = db.query(PortfolioDailyReview)
    if account_id is not None:
        query = query.filter(PortfolioDailyReview.account_id == account_id)
    if date_from:
        query = query.filter(PortfolioDailyReview.review_date >= date_from)
    if date_to:
        query = query.filter(PortfolioDailyReview.review_date <= date_to)
    rows = (
        query.order_by(PortfolioDailyReview.review_date.desc(), PortfolioDailyReview.id.desc())
        .limit(limit)
        .all()
    )
    return [serialize_review(r) for r in rows]


@router.get("/reviews/{review_date}")
def get_review(review_date: date, account_id: int | None = Query(None), db: Session = Depends(get_db)):
    query = db.query(PortfolioDailyReview).filter(PortfolioDailyReview.review_date == review_date)
    review = (
        query.filter(PortfolioDailyReview.account_id == account_id).first()
        if account_id is not None
        else query.order_by(PortfolioDailyReview.id.desc()).first()
    )
    if not review:
        raise HTTPException(404, "该日暂无复盘,可调用 generate 生成")
    return serialize_review(review)
