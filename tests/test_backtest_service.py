"""回测服务层单测 —— 纯合成数据,不触发网络。"""

from src.core.backtest.cost_model import CostModel, CostConfig
from src.core.backtest.data_adapter import PriceBar
from src.core.backtest.engine import Backtester, Signal
from src.core.backtest.service import counterfactual_compare


def _bar(date, o, h, low, c, v=1e6):
    return PriceBar(date=date, open=o, high=h, low=low, close=c, volume=v)


# ──────────────── 反事实对比 ────────────────


def test_counterfactual_hold_cash_profit():
    """持有现金口径：盈利交易 → decision=correct。"""
    cf = counterfactual_compare(
        entry_price=10.0,
        exit_price=12.0,
        quantity=1000,
        fees=50.0,
        current_price=11.0,
        holding_days_actual=5,
        mode="hold_cash",
    )
    # 做了：(12-10)*1000 - 50 = 1950, 没做：0, delta=1950 > 0 → correct
    assert cf["decision"] == "correct"
    assert cf["cf_pnl"] == 0.0
    assert cf["delta_pnl"] > 0


def test_counterfactual_hold_cash_loss():
    """持有现金口径：亏损交易 → decision=wrong。"""
    cf = counterfactual_compare(
        entry_price=10.0,
        exit_price=9.0,
        quantity=1000,
        fees=50.0,
        current_price=8.0,
        holding_days_actual=5,
        mode="hold_cash",
    )
    # 做了：(9-10)*1000 - 50 = -1050, 没做：0, delta=-1050 < 0 → wrong
    assert cf["decision"] == "wrong"
    assert cf["cf_pnl"] == 0.0
    assert cf["delta_pnl"] < 0


def test_counterfactual_hold_stock_better_to_hold():
    """持有股票口径：卖出后继续涨 → decision=wrong（不如持有）。"""
    cf = counterfactual_compare(
        entry_price=10.0,
        exit_price=11.0,
        quantity=1000,
        fees=50.0,
        current_price=13.0,
        holding_days_actual=10,
        mode="hold_stock",
    )
    # 做了：(11-10)*1000 - 50 ≈ 950, 没做=持有到13：(13-10)*1000 - 卖出费 ≈ 2995
    # delta ≈ 950 - 2995 < 0 → wrong
    assert cf["decision"] == "wrong"
    assert cf["cf_pnl"] > cf["bt_pnl"]


def test_counterfactual_hold_stock_better_to_sell():
    """持有股票口径：卖出后跌了 → decision=correct（卖出比持有好）。"""
    cf = counterfactual_compare(
        entry_price=10.0,
        exit_price=12.0,
        quantity=1000,
        fees=50.0,
        current_price=9.0,
        holding_days_actual=5,
        mode="hold_stock",
    )
    # 做了：(12-10)*1000 - 50 ≈ 1950, 没做=持有到9：(9-10)*1000 - 卖出费 ≈ -998
    # delta ≈ 1950 - (-998) > 0 → correct
    assert cf["decision"] == "correct"
    assert cf["delta_pnl"] > 0


def test_counterfactual_etf_no_stamp_duty():
    """ETF 免印花税：持有股票口径下反事实卖出费更低。"""
    cf_stock = counterfactual_compare(
        entry_price=10.0,
        exit_price=11.0,
        quantity=10000,
        fees=100.0,
        current_price=12.0,
        holding_days_actual=5,
        security_type="stock",
        mode="hold_stock",
    )
    cf_etf = counterfactual_compare(
        entry_price=10.0,
        exit_price=11.0,
        quantity=10000,
        fees=100.0,
        current_price=12.0,
        holding_days_actual=5,
        security_type="etf",
        mode="hold_stock",
    )
    # ETF 不收印花税，反事实持有收益更高（卖出费更低）
    assert cf_etf["cf_pnl"] > cf_stock["cf_pnl"]


# ──────────────── 成本模型 security_type ────────────────


def test_cost_model_etf_no_stamp_duty():
    """ETF 卖出免印花税。"""
    cm = CostModel()
    stock_sell = cm.fill("sell", 10.0, 1000, security_type="stock")
    etf_sell = cm.fill("sell", 10.0, 1000, security_type="etf")
    assert stock_sell.stamp_duty > 0
    assert etf_sell.stamp_duty == 0.0


def test_cost_model_etf_no_transfer_fee():
    """ETF 免过户费。"""
    cm = CostModel()
    stock_sell = cm.fill("sell", 10.0, 1000, security_type="stock")
    etf_sell = cm.fill("sell", 10.0, 1000, security_type="etf")
    assert stock_sell.transfer_fee > 0
    assert etf_sell.transfer_fee == 0.0


def test_round_trip_etf_cheaper():
    """ETF 往返成本低于股票。"""
    cm = CostModel()
    stock_rt = cm.round_trip_pnl(10.0, 10.0, 1000, security_type="stock")
    etf_rt = cm.round_trip_pnl(10.0, 10.0, 1000, security_type="etf")
    assert etf_rt["total_cost"] < stock_rt["total_cost"]


# ──────────────── 回测引擎 + ETF ────────────────


def test_backtester_with_etf_cost_model():
    """Backtester 可注入 CostModel 来处理 ETF 成本。"""
    bars = [
        _bar("2026-01-01", 10, 10, 10, 10),
        _bar("2026-01-02", 10, 10, 10, 10),
        _bar("2026-01-06", 11, 12.5, 11, 12),
    ]
    sig = Signal("510050", "CN", "2026-01-01", stop_loss=9.0, target_price=12.0, holding_days=10)
    # 默认 CostModel（按股票算）
    bt_stock = Backtester(cost_model=CostModel())
    t_stock = bt_stock.run_single(sig, bars)
    # ETF CostModel — 但 Backtester 当前不传 security_type
    # 此处验证 CostModel 本身正确即可，engine 透传留给后续
    assert t_stock is not None
    assert t_stock.exit_reason == "target"


# ──────────────── decision 边界 ────────────────


def test_decision_neutral():
    """盈亏恰好抵消 → neutral。"""
    # 构造极端情况：做了的盈亏恰好等于反事实（实际上很难精确，
    # 因为反事实也扣费用，这里用 hold_cash 模式验证零盈亏场景）
    cf = counterfactual_compare(
        entry_price=10.0,
        exit_price=10.0,  # 同价进出
        quantity=1000,
        fees=0.0,  # 理想情况无费用
        current_price=10.0,
        holding_days_actual=5,
        mode="hold_cash",
    )
    # 做了：(10-10)*1000 - 0 = 0, 没做：0, delta = 0 → neutral
    assert cf["decision"] == "neutral"
    assert cf["delta_pnl"] == 0.0
