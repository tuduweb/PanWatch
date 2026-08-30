"""MCP Server —— 把 chat 的 5 个只读工具暴露为 Model Context Protocol 端点。

设计选择(在报告中说明):
- **手写轻量 JSON-RPC**(Streamable HTTP 的 JSON 响应模式),不引入 mcp SDK ——
  依赖最小、测试自包含、协议表面小(只读场景仅需 initialize/tools/list/tools/call);
- 挂在**顶层 `/mcp`**(不在 `/api/` 下),绕开 ResponseWrapperMiddleware 的
  `{code,data,message}` 包装,保证 JSON-RPC 报文原样返回;
- 鉴权用**独立 PAT 体系**(pwmcp_ 前缀 + sha256 存库 + 常数时间比较 + mcp:read
  scope),与登录 JWT 分流;工具全只读,天然安全;每次调用落审计日志。

工具实现直接复用 chat.py 的 CHAT_TOOLS(schema)与 _execute_tool(dispatch),
不重写业务逻辑。
"""

import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from src.core.pat import (
    SCOPE_MCP_READ,
    SCOPE_MCP_WRITE,
    hash_token,
    looks_like_pat,
    verify_pat_hash,
)
from src.web.api.chat import READONLY_CHAT_TOOLS, _execute_tool
from src.web.database import SessionLocal, get_db
from src.web.models import MCPCallLog, PersonalAccessToken, Stock

logger = logging.getLogger(__name__)
router = APIRouter()

# 协议版本(客户端未协商时的默认值)
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "PanWatch", "version": "0.1.0"}

# 只读工具白名单(复用 chat 的工具定义,新增工具自动纳入)
READ_TOOL_NAMES = {t["function"]["name"] for t in READONLY_CHAT_TOOLS}

# ── 阶段二扩展工具:交易导入 / 交易记录 / 持仓复盘 ──────────────────────────
# 写工具(access=write)要求 PAT 具备 mcp:write scope,全部走本网关的审计日志。

TOOL_SCHEMA_OVERRIDES: list[dict] = [
    {
        "name": "trade_imports.preview",
        "description": "上传交割单/流水(CSV 文本)解析为导入预览,返回 batch_id、行数与 warnings",
        "access": "write",
        "risk_level": "medium",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "integer", "description": "导入到哪个账户"},
                "csv_text": {"type": "string", "description": "CSV 文本内容(含表头)"},
                "filename": {"type": "string", "description": "文件名(可选,默认 mcp.csv)"},
            },
            "required": ["account_id", "csv_text"],
        },
    },
    {
        "name": "trade_imports.confirm",
        "description": "确认导入批次:入库 TradeRecord 并回放同步持仓/资金,返回 created/skipped/errors 明细",
        "access": "write",
        "risk_level": "medium",
        "inputSchema": {
            "type": "object",
            "properties": {
                "batch_id": {"type": "string", "description": "preview 返回的批次 ID"},
            },
            "required": ["batch_id"],
        },
    },
    {
        "name": "trade_records.list",
        "description": "查询交易记录,支持账户/标的/日期区间过滤",
        "access": "read",
        "risk_level": "low",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "integer"},
                "symbol": {"type": "string"},
                "date_from": {"type": "string", "description": "YYYY-MM-DD"},
                "date_to": {"type": "string", "description": "YYYY-MM-DD"},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "trade_records.create.batch",
        "description": "结构化批量写入交易记录(每行 symbol/side/price/quantity/amount/traded_at),回放同步持仓",
        "access": "write",
        "risk_level": "medium",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "integer"},
                "records": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "symbol": {"type": "string"},
                            "side": {"type": "string", "enum": ["buy", "sell", "dividend", "transfer"]},
                            "price": {"type": "number"},
                            "quantity": {"type": "integer"},
                            "amount": {"type": "number"},
                            "traded_at": {"type": "string"},
                            "stock_name": {"type": "string"},
                        },
                        "required": ["symbol", "side", "amount", "traded_at"],
                    },
                },
            },
            "required": ["account_id", "records"],
        },
    },
    {
        "name": "portfolio_reviews.generate",
        "description": "生成单日或日期区间持仓复盘(含 AI 摘要),force=true 时重算覆盖",
        "access": "write",
        "risk_level": "medium",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD,单日"},
                "date_from": {"type": "string"},
                "date_to": {"type": "string"},
                "account_id": {"type": "integer", "description": "缺省=全账户汇总"},
                "force": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "portfolio_reviews.list",
        "description": "查询复盘历史列表",
        "access": "read",
        "risk_level": "low",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "integer"},
                "limit": {"type": "integer", "default": 30},
            },
        },
    },
    {
        "name": "portfolio_reviews.get",
        "description": "查询单日复盘详情(含个股截面)",
        "access": "read",
        "risk_level": "low",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "account_id": {"type": "integer"},
            },
            "required": ["date"],
        },
    },
]

EXTENDED_TOOL_NAMES = {t["name"] for t in TOOL_SCHEMA_OVERRIDES}
WRITE_TOOL_NAMES = {t["name"] for t in TOOL_SCHEMA_OVERRIDES if t["access"] == "write"}

# last_used 写入节流窗口(秒),避免每次 tool call 都写库
_LAST_USED_THROTTLE_S = 60
# 审计摘要长度上限
_ARG_SUMMARY_MAX = 200
_ARG_VALUE_MAX = 40


# ──────────────── PAT 鉴权 ────────────────


def _to_utc(dt: datetime | None) -> datetime | None:
    """SQLite 存的 DateTime 是 naive,统一按 UTC 处理,避免 aware/naive 比较报错。"""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _bump_last_used(db: Session, row: PersonalAccessToken, request: Request) -> None:
    now = datetime.now(timezone.utc)
    last = _to_utc(row.last_used_at)
    if last is None or (now - last).total_seconds() > _LAST_USED_THROTTLE_S:
        row.last_used_at = now.replace(tzinfo=None)
        row.last_used_ip = request.client.host if request.client else None
        db.commit()


def authenticate_pat(request: Request, db: Session) -> dict:
    """校验 Authorization: Bearer pwmcp_...，返回 PAT 元数据；失败抛 HTTPException。"""
    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("bearer "):
        raise HTTPException(401, "缺少 Bearer PAT")
    token = header[7:].strip()
    if not looks_like_pat(token):
        raise HTTPException(403, "MCP 端点需要 PAT(pwmcp_ 前缀)")

    row = (
        db.query(PersonalAccessToken)
        .filter(PersonalAccessToken.token_hash == hash_token(token))
        .first()
    )
    if row is None or not verify_pat_hash(token, row.token_hash):
        raise HTTPException(401, "无效的 token")
    if row.revoked_at is not None:
        raise HTTPException(401, "token 已吊销")
    exp = _to_utc(row.expires_at)
    if exp is not None and exp < datetime.now(timezone.utc):
        raise HTTPException(401, "token 已过期")

    try:
        scopes = set(json.loads(row.scopes_json or "[]"))
    except Exception:
        scopes = set()
    if SCOPE_MCP_READ not in scopes:
        raise HTTPException(403, f"PAT 缺少所需 scope: {SCOPE_MCP_READ}")

    _bump_last_used(db, row, request)
    return {
        "id": row.id,
        "prefix": row.prefix,
        "name": row.name,
        "client_ip": request.client.host if request.client else None,
        "scopes": sorted(scopes),
    }


# ──────────────── 审计日志 ────────────────


def _summarize_args(args: dict) -> str | None:
    """脱敏摘要:结构化字段 k=v，截断，供审计调试。"""
    if not args:
        return None
    parts: list[str] = []
    for k, v in args.items():
        if v is None:
            continue
        if isinstance(v, str):
            shown = v if len(v) <= _ARG_VALUE_MAX else v[: _ARG_VALUE_MAX - 1] + "…"
        elif isinstance(v, (list, tuple)):
            shown = f"[{len(v)}]"
        elif isinstance(v, dict):
            shown = f"{{{len(v)}}}"
        else:
            shown = repr(v)
        parts.append(f"{k}={shown}")
    summary = ", ".join(parts)
    return summary[:_ARG_SUMMARY_MAX] if summary else None


def _write_call_log(
    pat: dict,
    tool_name: str,
    status: str,
    error: str | None,
    args_summary: str | None,
    duration_ms: int,
    client_ip: str | None,
) -> None:
    """落审计日志(独立 session，失败静默不影响主流程)。"""
    db = SessionLocal()
    try:
        db.add(
            MCPCallLog(
                pat_id=pat.get("id"),
                pat_prefix=pat.get("prefix"),
                tool_name=(tool_name or "")[:200],
                status=status,
                error_message=(str(error)[:500] if error else None),
                args_summary=args_summary,
                duration_ms=duration_ms,
                client_ip=client_ip,
            )
        )
        db.commit()
    except Exception:
        logger.warning("写入 MCPCallLog 失败", exc_info=True)
        db.rollback()
    finally:
        db.close()


MCP_LOG_RETENTION_DAYS = 30


def prune_mcp_logs(retention_days: int = MCP_LOG_RETENTION_DAYS) -> int:
    """清理超过保留期的 MCP 调用日志,返回删除条数(供每日调度调用)。"""
    from datetime import timedelta

    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    db = SessionLocal()
    try:
        deleted = (
            db.query(MCPCallLog).filter(MCPCallLog.called_at < cutoff).delete()
        )
        db.commit()
        if deleted:
            logger.info("MCP 调用日志保留期清理: 删除 %d 条", deleted)
        return deleted
    except Exception:
        logger.warning("MCP 调用日志清理失败", exc_info=True)
        db.rollback()
        return 0
    finally:
        db.close()


# ──────────────── JSON-RPC 处理 ────────────────


def _mcp_tools() -> list[dict]:
    """READONLY_CHAT_TOOLS + 阶段二扩展工具(含 access/risk_level 元数据)→ MCP tool 列表。"""
    tools = []
    for t in READONLY_CHAT_TOOLS:
        fn = t["function"]
        tools.append(
            {
                "name": fn["name"],
                "description": fn.get("description", ""),
                "inputSchema": fn.get("parameters", {"type": "object", "properties": {}}),
                "access": "read",
                "risk_level": "low",
            }
        )
    for t in TOOL_SCHEMA_OVERRIDES:
        tools.append(
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
                "access": t["access"],
                "risk_level": t["risk_level"],
            }
        )
    return tools


def _rpc_result(req_id, result) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": result})


def _rpc_error(req_id, code: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
    )


# ── 阶段二扩展工具执行 ───────────────────────────────────────────────────────


def _execute_extended_tool(db: Session, name: str, args: dict) -> str:
    """阶段二扩展工具(交易导入/交易记录/持仓复盘)的同步执行入口。

    返回 JSON 文本;失败返回 "工具执行出错: ..."(协议层据此标 isError)。
    """
    import json as _json

    def _ok(payload) -> str:
        return _json.dumps(payload, ensure_ascii=False, default=str)

    try:
        if name == "trade_imports.preview":
            from src.core.trade_importer import parse_trade_file
            from src.web.models import TradeImportBatch
            import uuid as _uuid

            account_id = int(args.get("account_id") or 0)
            csv_text = str(args.get("csv_text") or "")
            if not account_id or not csv_text:
                return "工具执行出错: 缺少 account_id 或 csv_text"
            filename = str(args.get("filename") or "mcp.csv")
            parsed = parse_trade_file(csv_text.encode("utf-8"), filename)
            batch = TradeImportBatch(
                id=_uuid.uuid4().hex,
                account_id=account_id,
                filename=filename,
                status="preview",
                rows=parsed["rows"],
                warnings=parsed["warnings"],
                stats={},
            )
            db.add(batch)
            db.commit()
            return _ok(
                {
                    "batch_id": batch.id,
                    "row_count": len(batch.rows or []),
                    "warnings": batch.warnings or [],
                    "rows": batch.rows or [],
                }
            )

        if name == "trade_imports.confirm":
            from src.core.trade_importer import confirm_import as _confirm
            from src.web.models import TradeImportBatch

            batch_id = str(args.get("batch_id") or "")
            batch = db.query(TradeImportBatch).filter(TradeImportBatch.id == batch_id).first()
            if batch is None:
                return "工具执行出错: 批次不存在"
            if batch.status == "confirmed":
                return _ok({"batch_id": batch.id, "status": "confirmed", "stats": batch.stats})
            stats = _confirm(batch, db)
            return _ok(
                {
                    "batch_id": batch.id,
                    "status": batch.status,
                    "created": stats.get("created"),
                    "skipped": stats.get("skipped"),
                    "updated": stats.get("updated"),
                    "errors": stats.get("errors"),
                    "error_details": stats.get("error_details"),
                    "cash_delta": stats.get("cash_delta"),
                }
            )

        if name == "trade_records.list":
            from src.web.models import TradeRecord

            q = db.query(TradeRecord)
            if args.get("account_id"):
                q = q.filter(TradeRecord.account_id == int(args["account_id"]))
            if args.get("symbol"):
                q = q.filter(TradeRecord.symbol == str(args["symbol"]).strip())
            if args.get("date_from"):
                q = q.filter(TradeRecord.traded_at >= datetime.strptime(str(args["date_from"]), "%Y-%m-%d"))
            if args.get("date_to"):
                q = q.filter(TradeRecord.traded_at <= datetime.strptime(str(args["date_to"]) + " 23:59:59", "%Y-%m-%d %H:%M:%S"))
            limit = min(int(args.get("limit") or 50), 200)
            rows = q.order_by(TradeRecord.traded_at.desc()).limit(limit).all()
            return _ok(
                {
                    "count": len(rows),
                    "records": [
                        {
                            "id": r.id, "account_id": r.account_id, "symbol": r.symbol,
                            "market": r.market, "side": r.side, "price": r.price,
                            "quantity": r.quantity, "amount": r.amount, "fee": r.fee,
                            "net_amount": r.net_amount, "trade_no": r.trade_no,
                            "traded_at": str(r.traded_at), "sync_status": r.sync_status,
                        }
                        for r in rows
                    ],
                }
            )

        if name == "trade_records.create.batch":
            from src.core.trade_importer import _ensure_stock, compute_import_id, _replay_position
            from datetime import datetime as _dt
            from src.web.models import TradeRecord as _TR

            account_id = int(args.get("account_id") or 0)
            records = args.get("records") or []
            if not account_id or not records:
                return "工具执行出错: 缺少 account_id 或 records"
            stats = {"created": 0, "skipped": 0, "updated": 0, "errors": 0}
            touched: set[tuple[str, str]] = set()
            for idx, rec in enumerate(records):
                try:
                    with db.begin_nested():
                        symbol = str(rec.get("symbol") or "").strip()
                        market = str(rec.get("market") or ("CN" if symbol.isdigit() and len(symbol) == 6 else "CN"))
                        traded_at = _dt.strptime(str(rec.get("traded_at")), "%Y-%m-%d %H:%M:%S")
                        amount = float(rec.get("amount") or 0.0)
                        row = {
                            "trade_no": rec.get("trade_no") or "", "order_no": rec.get("order_no") or "",
                            "traded_at": rec.get("traded_at"), "symbol": symbol,
                            "side": rec.get("side") or "buy", "amount": amount,
                        }
                        import_id = compute_import_id(account_id, row)
                        exists = (
                            db.query(_TR)
                            .filter(_TR.account_id == account_id, _TR.import_id == import_id)
                            .first()
                        )
                        if exists:
                            stats["skipped"] += 1
                        else:
                            stock = _ensure_stock(db, symbol, market, str(rec.get("stock_name") or ""))
                            record = _TR(
                                account_id=account_id, symbol=symbol, market=market,
                                stock_name=str(rec.get("stock_name") or ""),
                                side=str(rec.get("side") or "buy"),
                                price=rec.get("price"), quantity=rec.get("quantity"),
                                amount=amount, fee=float(rec.get("fee") or 0.0),
                                source="import", import_id=import_id,
                                traded_at=traded_at, sync_status="synced",
                            )
                            db.add(record)
                            db.flush()
                            if record.side in ("buy", "sell"):
                                touched.add((symbol, market))
                            stats["created"] += 1
                except Exception as e:  # noqa: BLE001
                    stats["errors"] += 1
                    if stats["errors"] <= 5:
                        stats.setdefault("error_details", []).append(f"第 {idx + 1} 行: {e}")
            for symbol, market in touched:
                stock = db.query(Stock).filter(Stock.symbol == symbol, Stock.market == market).first()
                if stock:
                    _replay_position(db, account_id, stock)
            db.commit()
            return _ok(stats)

        if name == "portfolio_reviews.generate":
            from datetime import date as _date, datetime as _datetime, timedelta as _timedelta
            from src.core.portfolio_review import generate_review, serialize_review

            account_id = int(args["account_id"]) if args.get("account_id") else None
            force = bool(args.get("force"))
            days: list[_date] = []
            if args.get("date"):
                days = [_datetime.strptime(str(args["date"]), "%Y-%m-%d").date()]
            elif args.get("date_from") and args.get("date_to"):
                start = _datetime.strptime(str(args["date_from"]), "%Y-%m-%d").date()
                end = _datetime.strptime(str(args["date_to"]), "%Y-%m-%d").date()
                if start > end or (end - start).days > 92:
                    return "工具执行出错: 日期区间无效或超过 92 天"
                cur = start
                while cur <= end:
                    days.append(cur)
                    cur += _timedelta(days=1)
            else:
                days = [_date.today()]
            results, errors = [], []
            for day in days:
                try:
                    results.append(serialize_review(generate_review(db, day, account_id, force=force)))
                except Exception as e:  # noqa: BLE001
                    errors.append({"date": day.isoformat(), "error": str(e)})
            return _ok({"generated": len(results), "errors": errors, "reviews": results})

        if name == "portfolio_reviews.list":
            from src.core.portfolio_review import serialize_review
            from src.web.models import PortfolioDailyReview as _PDR

            q = db.query(_PDR)
            if args.get("account_id"):
                q = q.filter(_PDR.account_id == int(args["account_id"]))
            limit = min(int(args.get("limit") or 30), 200)
            rows = q.order_by(_PDR.review_date.desc()).limit(limit).all()
            return _ok({"count": len(rows), "reviews": [serialize_review(r) for r in rows]})

        if name == "portfolio_reviews.get":
            from datetime import datetime as _datetime
            from src.core.portfolio_review import serialize_review
            from src.web.models import PortfolioDailyReview as _PDR

            day = _datetime.strptime(str(args.get("date")), "%Y-%m-%d").date()
            q = db.query(_PDR).filter(_PDR.review_date == day)
            if args.get("account_id"):
                review = q.filter(_PDR.account_id == int(args["account_id"])).first()
            else:
                review = q.order_by(_PDR.id.desc()).first()
            if review is None:
                return "工具执行出错: 该日暂无复盘"
            return _ok(serialize_review(review))

        return f"工具执行出错: 未知扩展工具 {name}"
    except Exception as e:  # noqa: BLE001
        logger.error(f"扩展工具 {name} 执行失败: {e}")
        return f"工具执行出错: {e}"


async def _handle_tools_call(params: dict, db: Session, pat: dict, req_id) -> JSONResponse:
    import time

    name = params.get("name")
    args = params.get("arguments") or {}
    if not name:
        return _rpc_error(req_id, -32602, "缺少工具名 name")
    is_extended = name in EXTENDED_TOOL_NAMES
    if not is_extended and name not in READ_TOOL_NAMES:
        _write_call_log(pat, str(name), "error", "unknown tool", None, 0, pat.get("client_ip"))
        return _rpc_error(req_id, -32602, f"未知或不允许的工具: {name}")

    # 写工具需要 mcp:write scope(read scope 是 authenticate_pat 的最低要求)
    if is_extended and name in WRITE_TOOL_NAMES and SCOPE_MCP_WRITE not in set(pat.get("scopes") or []):
        _write_call_log(
            pat, str(name), "error", f"PAT 缺少 scope: {SCOPE_MCP_WRITE}", None, 0, pat.get("client_ip")
        )
        return _rpc_error(req_id, -32603, f"该工具为写操作,需要 PAT 含 {SCOPE_MCP_WRITE} scope")

    start = time.perf_counter()
    err: str | None = None
    try:
        if is_extended:
            text = _execute_extended_tool(db, name, args if isinstance(args, dict) else {})
            is_error = text.startswith("工具执行出错")
            if is_error:
                err = text
            return _rpc_result(
                req_id,
                {"content": [{"type": "text", "text": text}], "isError": is_error},
            )
        text = await _execute_tool(db, name, args if isinstance(args, dict) else {})
        is_error = text.startswith("工具执行出错")
        if is_error:
            err = text
        return _rpc_result(
            req_id,
            {"content": [{"type": "text", "text": text}], "isError": is_error},
        )
    except Exception as e:  # noqa: BLE001 — 兜底,不让异常穿透协议层
        err = str(e)
        return _rpc_error(req_id, -32603, f"工具执行异常: {e}")
    finally:
        duration_ms = int((time.perf_counter() - start) * 1000)
        _write_call_log(
            pat,
            str(name),
            "error" if err else "ok",
            err,
            _summarize_args(args if isinstance(args, dict) else {}),
            duration_ms,
            pat.get("client_ip"),
        )


@router.post("")
@router.post("/")
async def mcp_endpoint(request: Request, db: Session = Depends(get_db)):
    """MCP Streamable HTTP 单端点:处理 initialize / tools/list / tools/call 等。"""
    pat = authenticate_pat(request, db)

    try:
        payload = await request.json()
    except Exception:
        return _rpc_error(None, -32700, "JSON 解析失败")

    if not isinstance(payload, dict):
        return _rpc_error(None, -32600, "仅支持单条 JSON-RPC 请求")

    method = payload.get("method")
    req_id = payload.get("id")
    params = payload.get("params") or {}

    # 通知类消息(无 id)不需要响应,返回 202
    if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
        return Response(status_code=202)

    if method == "initialize":
        proto = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
        return _rpc_result(
            req_id,
            {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        )
    if method == "ping":
        return _rpc_result(req_id, {})
    if method == "tools/list":
        return _rpc_result(req_id, {"tools": _mcp_tools()})
    if method == "tools/call":
        return await _handle_tools_call(params, db, pat, req_id)

    return _rpc_error(req_id, -32601, f"方法不支持: {method}")
