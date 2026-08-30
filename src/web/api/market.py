"""市场指数 API - 公共数据，无需认证"""
import asyncio
import logging
import time
from typing import Any
from fastapi import APIRouter

from src.collectors.kline_collector import get_index_klines
from src.models.market import MarketCode

logger = logging.getLogger(__name__)
router = APIRouter()


def get_market_data():
    """惰性 import,避免包未装/循环 import 影响本模块加载。"""
    from src.core.marketdata_client import get_market_data as _g

    return _g()

# 主要市场指数配置
# response_symbol: 腾讯 API 返回的 symbol（用于匹配）
# eastmoney_secid: 东财全球指数 secid（腾讯无覆盖时使用，如美元指数）
MARKET_INDICES: list[dict[str, str]] = [
    # A股指数
    {"symbol": "000001", "name": "上证指数", "market": "CN", "tencent_symbol": "sh000001", "response_symbol": "000001"},
    {"symbol": "399001", "name": "深证成指", "market": "CN", "tencent_symbol": "sz399001", "response_symbol": "399001"},
    {"symbol": "399006", "name": "创业板指", "market": "CN", "tencent_symbol": "sz399006", "response_symbol": "399006"},
    {"symbol": "000300", "name": "沪深300", "market": "CN", "tencent_symbol": "sh000300", "response_symbol": "000300"},
    # 港股指数
    {"symbol": "HSI", "name": "恒生指数", "market": "HK", "tencent_symbol": "hkHSI", "response_symbol": "HSI"},
    {"symbol": "HSTECH", "name": "恒生科技", "market": "HK", "tencent_symbol": "hkHSTECH", "response_symbol": "HSTECH"},
    # 美股指数 (腾讯返回的 symbol 带点号前缀: .IXIC, .DJI)
    {"symbol": "INX", "name": "标普500", "market": "US", "tencent_symbol": "usINX", "response_symbol": ".INX"},
    {"symbol": "NDX", "name": "纳斯达克100", "market": "US", "tencent_symbol": "usNDX", "response_symbol": ".NDX"},
    {"symbol": "IXIC", "name": "纳斯达克", "market": "US", "tencent_symbol": "usIXIC", "response_symbol": ".IXIC"},
    {"symbol": "DJI", "name": "道琼斯", "market": "US", "tencent_symbol": "usDJI", "response_symbol": ".DJI"},
    # 全球 / 外汇（腾讯无覆盖，走东财）
    {"symbol": "UDI", "name": "美元指数", "market": "GLOBAL", "eastmoney_secid": "100.UDI"},
]

# 指数响应内存缓存:60s(行情价格要新鲜)。
_INDICES_CACHE: dict[str, tuple[float, list[dict]]] = {}
_INDICES_CACHE_TTL_S = 60

# spark(近20日收盘)独立缓存:日线一天才变,30 分钟足够新鲜。
# 没有它,响应缓存每 60s 过期就要重付一轮 6×指数K线(部分环境东财先失败再腾讯兜底,
# 串行约 4s)——这曾是首页快车道最大的延迟来源。空结果也缓存(坏源别反复重拉)。
_SPARK_CACHE: dict[str, tuple[float, list[float]]] = {}
_SPARK_TTL_S = 1800


def clear_indices_cache() -> None:
    """清空指数响应/spark 缓存(测试隔离用)。"""
    _INDICES_CACHE.clear()
    _SPARK_CACHE.clear()


def _spark_for(idx: dict) -> list[float]:
    """近 20 日收盘价,供首页指数走势 sparkline 用(带 30min 独立缓存)。

    fail-soft:市场码非法/取数异常/无映射一律吞掉,返回空列表,绝不影响 quote 主体。
    """
    now = time.time()
    hit = _SPARK_CACHE.get(idx["symbol"])
    if hit and now - hit[0] < _SPARK_TTL_S:
        return hit[1]
    try:
        market_code = MarketCode(idx["market"])
        klines = get_index_klines(idx["symbol"], market_code, days=20)
        spark = [k.close for k in klines] if klines else []
    except Exception as e:
        logger.debug(f"指数 spark 获取失败 {idx['symbol']}: {e}")
        spark = []
    _SPARK_CACHE[idx["symbol"]] = (now, spark)
    return spark


def _empty_index(idx: dict[str, str]) -> dict[str, Any]:
    return {
        "symbol": idx["symbol"],
        "name": idx["name"],
        "market": idx["market"],
        "current_price": None,
        "change_pct": None,
        "change_amount": None,
        "prev_close": None,
    }


def _quote_payload(idx: dict[str, str], quote: dict[str, Any]) -> dict[str, Any]:
    return {
        "symbol": idx["symbol"],
        "name": idx["name"],
        "market": idx["market"],
        "current_price": quote.get("current_price"),
        "change_pct": quote.get("change_pct"),
        "change_amount": quote.get("change_amount"),
        "prev_close": quote.get("prev_close"),
    }


def _fetch_eastmoney_index(secid: str) -> dict[str, float] | None:
    """东财全球指数单条行情（fail-soft）。"""
    try:
        data = market_get(
            "https://push2.eastmoney.com/api/qt/stock/get",
            host_key="push2.eastmoney.com",
            params={"secid": secid, "fields": "f43,f169,f170"},
            parse="json",
            min_interval_s=0.2,
        )
        row = (data or {}).get("data") if isinstance(data, dict) else None
        if not row:
            return None

        def _scaled(raw: Any, default: float | None = None) -> float | None:
            if raw in (None, "", "-"):
                return default
            try:
                return float(raw) / 100.0
            except (TypeError, ValueError):
                return default

        current_price = _scaled(row.get("f43"))
        if current_price is None:
            return None
        change_amount = _scaled(row.get("f169"), 0.0)
        change_pct = _scaled(row.get("f170"))
        prev_close = current_price - change_amount if change_amount is not None else None
        return {
            "current_price": current_price,
            "change_pct": change_pct,
            "change_amount": change_amount,
            "prev_close": prev_close,
        }
    except Exception as e:
        logger.debug("东财指数 %s 获取失败: %s", secid, e)
        return None


@router.get("/indices")
async def get_market_indices():
    """获取主要市场指数（公共数据，无需认证）"""
    now = time.time()
    cached = _INDICES_CACHE.get("indices")
    if cached and now - cached[0] < _INDICES_CACHE_TTL_S:
        return cached[1]

    tencent_symbols = [idx["tencent_symbol"] for idx in MARKET_INDICES if idx.get("tencent_symbol")]

    try:
        quotes = get_market_data().index_quotes(tencent_symbols)
    except Exception as e:
        logger.error(f"获取市场指数失败: {e}")
        return []

    # 构建 response_symbol -> quote 映射
    quote_map = {}
    for q in quotes:
        quote_map[q["symbol"]] = q

    # spark 并行取(缓存未过期时零成本;冷启动=最慢单个≈1s,而非 6 个串行累加)
    sparks = await asyncio.gather(
        *[asyncio.to_thread(_spark_for, idx) for idx in MARKET_INDICES],
        return_exceptions=True,
    )
    spark_map = {
        idx["symbol"]: (sp if isinstance(sp, list) else [])
        for idx, sp in zip(MARKET_INDICES, sparks)
    }

    result = []
    for idx in MARKET_INDICES:
        # 使用 response_symbol 匹配
        quote = quote_map.get(idx.get("response_symbol", ""))
        if quote is None and idx.get("eastmoney_secid"):
            # 腾讯无覆盖的全球指数(如美元指数)走东财兜底
            quote = _fetch_eastmoney_index(idx["eastmoney_secid"]) or None
        spark = spark_map.get(idx["symbol"], [])

        if quote:
            result.append({
                "symbol": idx["symbol"],
                "name": idx["name"],
                "market": idx["market"],
                "current_price": quote["current_price"],
                "change_pct": quote["change_pct"],
                "change_amount": quote["change_amount"],
                "prev_close": quote["prev_close"],
                "spark": spark,
            })
        else:
            # 即使没有行情也返回基本信息
            result.append({
                "symbol": idx["symbol"],
                "name": idx["name"],
                "market": idx["market"],
                "current_price": None,
                "change_pct": None,
                "change_amount": None,
                "prev_close": None,
                "spark": spark,
            })

    _INDICES_CACHE["indices"] = (now, result)
    return result
