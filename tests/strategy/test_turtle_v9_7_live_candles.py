from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

from freqtrade.enums import RunMode, SignalDirection
from freqtrade.strategy import merge_informative_pair
from user_data.strategies import TurtleStrategyOptV9_7 as module


PAIR = "ETH/USDT"
BOUNDARY = pd.Timestamp("2026-12-13T04:00:00Z")
STEP = pd.Timedelta(minutes=15)


@pytest.fixture(params=["enter", "exit"])
def live_signal(monkeypatch, request):
    kind = request.param
    strategy = module.TurtleStrategyOptV9_7({})
    strategy.process_only_new_candles = True
    clock = Mock()
    monkeypatch.setattr(module, "dt_now", clock)
    monkeypatch.setattr("freqtrade.strategy.interface.dt_now", clock)
    base = pd.DataFrame(
        {
            "date": pd.date_range(BOUNDARY - 2 * STEP, BOUNDARY + STEP, freq="15min"),
            "volume": 1.0,
        }
    )
    informative = pd.DataFrame(
        {
            "date": [BOUNDARY - pd.Timedelta(hours=h) for h in (8, 4, 0)],
            "close": [98.0, 105.0 if kind == "enter" else 85.0, 120.0],
            "dc_upper_20": 100.0,
            "dc_lower_20": 90.0,
            "ema_fast_19": 102.0,
            "ema_slow_37": 101.0,
            "adx_21": 28.0,
            "regime_ema_200": 101.0,
        }
    )
    provider = Mock(runmode=RunMode.DRY_RUN)
    strategy.dp = provider
    market = {
        "4h": informative.iloc[:1],
        "1m": pd.DataFrame({"date": [BOUNDARY - pd.Timedelta(minutes=1)]}),
    }
    provider.ohlcv.side_effect = lambda _pair, timeframe, **kwargs: market[timeframe]

    # Fix the indicator values to exercise the real merge, analyzer, flags and
    # entry/exit consumers without requiring a full historical warmup.
    def indicators(frame, _metadata):
        if market["4h"].empty:
            return frame
        return merge_informative_pair(frame, market["4h"], "15m", "4h", ffill=True)

    monkeypatch.setattr(strategy, "populate_indicators", indicators)

    def process(minutes, visible, *, seconds=0):
        clock.return_value = BOUNDARY + pd.Timedelta(minutes=minutes, seconds=seconds)
        market["4h"] = informative.iloc[:visible]
        ended = base.loc[base["date"] + STEP <= clock.return_value]
        strategy._analyze_ticker_internal(ended.copy(), {"pair": PAIR})
        cached = provider._set_cached_df.call_args.args[2]
        if kind == "enter":
            signal, _ = strategy.get_entry_signal(PAIR, "15m", cached)
            active = signal == SignalDirection.LONG
        else:
            _, active, _ = strategy.get_exit_signal(PAIR, "15m", cached)
        return active, cached.loc[cached[f"{kind}_long"].eq(1), "date"].tolist()

    return process


def test_punctual_4h_signal_uses_original_15m_slot(live_signal):
    assert live_signal(0, 2) == (True, [BOUNDARY - STEP])
    assert live_signal(15, 2) == (False, [BOUNDARY - STEP])


def test_same_15m_is_reanalyzed_when_4h_catches_up(live_signal, caplog):
    with caplog.at_level("INFO"):
        assert live_signal(0, 1) == (False, [])
        assert live_signal(0, 2, seconds=5) == (True, [BOUNDARY - STEP])
        assert live_signal(0, 2, seconds=10) == (True, [BOUNDARY - STEP])
        assert live_signal(15, 2) == (False, [BOUNDARY - STEP])
    statuses = [r.message for r in caplog.records if "event=market_data" in r.message]
    assert len(statuses) == 3
    assert "ready_4h=False" in statuses[0] and "minute_age_seconds=0.0" in statuses[0]
    assert "ready_4h=True" in statuses[1] and "close_age_seconds=5.000" in statuses[1]
    assert "fresh_1m=False" in statuses[2]


def test_4h_recovery_on_next_15m_with_initially_empty_history(live_signal):
    assert live_signal(0, 0) == (False, [])
    assert live_signal(15, 3) == (True, [BOUNDARY])
    assert live_signal(15, 3, seconds=5) == (True, [BOUNDARY])
    assert live_signal(30, 3) == (False, [BOUNDARY - STEP])


def test_old_signal_not_replayed_on_late_startup(live_signal):
    assert live_signal(15, 2) == (False, [BOUNDARY - STEP])


def test_signal_after_recovery_window_stays_historical(live_signal):
    assert live_signal(0, 1) == (False, [])
    assert live_signal(15, 1) == (False, [])
    assert live_signal(30, 2) == (False, [BOUNDARY - STEP])


def test_order_diagnostics_log_prices_and_stop_trigger(caplog):
    strategy = module.TurtleStrategyOptV9_7({})
    strategy.dp = Mock(runmode=RunMode.DRY_RUN)
    strategy._signal_slots[PAIR] = (BOUNDARY - pd.Timedelta(hours=4), BOUNDARY - STEP)
    now = datetime(2026, 12, 13, 4, 0, 5, tzinfo=UTC)
    trade = SimpleNamespace(id=14, entry_side="buy", stop_loss=95.0)
    order = SimpleNamespace(
        ft_order_side="sell",
        ft_order_tag="trailing_stop_loss",
        status="closed",
        order_id="example",
        order_date_utc=now,
        order_filled_utc=now,
        stop_price=None,
        ft_price=94.0,
        safe_price=94.5,
        safe_filled=2.0,
        stake_amount_filled=189.0,
    )
    with caplog.at_level("INFO"):
        assert strategy.confirm_trade_entry(
            PAIR, "limit", 2.0, 100.0, "GTC", now, "v9_7_4h_signal", "long"
        )
        assert strategy.confirm_trade_exit(
            PAIR, trade, "limit", 2.0, 94.0, "GTC", "trailing_stop_loss", now
        )
        strategy.order_filled(PAIR, trade, order, now)
    requests = [r.message for r in caplog.records if "event=order_request" in r.message]
    assert "signal_4h_close=2026-12-13 04:00:00+00:00" in requests[0]
    assert "requested_price=94.0" in requests[1] and "stop_trigger=95.0" in requests[1]
    fill = next(r.message for r in caplog.records if "event=fill" in r.message)
    assert "requested_price=94.0 price=94.5" in fill and "stop_trigger=95.0" in fill
