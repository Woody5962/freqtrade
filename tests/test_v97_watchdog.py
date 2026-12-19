import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

from ops.v97 import watchdog as watch


CLOSE = datetime(2026, 12, 19, 4, tzinfo=UTC)
BEAT = "2026-12-19 04:00:01,000 - Bot heartbeat. PID=1, state='RUNNING'\n"


def record(pair, latest="03:45", rechecked=False, logged="04:00"):
    return (
        f"2026-12-19 {logged}:08,330 - TurtleStrategyOptV9_7 - INFO - "
        f"v9_7 pair={pair} event=entry_gate reason=blocked time=2026-12-19 00:00:00+00:00 "
        f"close=59.85 latest_15m_open=2026-12-19 {latest}:00+00:00 actionable=False "
        f"recovered=False rechecked_4h={rechecked} breakout=True\n"
    )


def test_rotated_log_and_missing_heartbeat(tmp_path):
    log = tmp_path / "freqtrade.log"
    (tmp_path / "freqtrade.log.1").write_text(BEAT + record("SOL/USDT", rechecked=True))
    log.write_text("".join(record(p) for p in watch.PAIRS))
    ok = watch.inspect_log(watch.recent_lines(log), CLOSE + timedelta(seconds=70))
    assert not ok["alerts"]
    assert ok["observed"] == ok["expected"] == 4
    assert ok["rechecked"] == ["SOL/USDT"]
    assert ok["delay_seconds"]["SOL/USDT"] == 8.33
    stale = watch.inspect_log(watch.recent_lines(log), CLOSE + timedelta(seconds=152))
    assert len(stale["alerts"]) == 1 and "150" in stale["alerts"][0]


def test_skip_startup_history_and_duplicate_wrong_pair_or_slot():
    lines = [
        BEAT,
        record("ETH/USDT"),
        record("ETH/USDT"),
        record("ADA/USDT"),
        record("BTC/USDT", "04:00"),
        record("SOL/USDT", logged="04:15"),
        record("XRP/USDT").replace("00:00:00+", "20:00:00+"),
    ]
    assert not watch.inspect_log(lines, CLOSE + timedelta(seconds=59))["alerts"]
    late = watch.inspect_log(lines, CLOSE + timedelta(seconds=60))
    assert late["missing"] == ["BTC/USDT", "SOL/USDT", "XRP/USDT"]
    assert len(late["alerts"]) == 1
    assert watch.inspect_log([BEAT.replace("RUNNING", "STOPPED")], CLOSE + timedelta(seconds=5))[
        "alerts"
    ]


def test_cross_slot_and_late_decision():
    lines = [record("BTC/USDT", "04:00", True, "04:15"), record("SOL/USDT", logged="04:01")]
    status = watch.inspect_log(lines, CLOSE + timedelta(minutes=16))
    assert status["observed"] == 2 and status["rechecked"] == ["BTC/USDT"]
    assert "延迟" in status["alerts"][-1]


def test_dedup_and_recovery(tmp_path, monkeypatch):
    send = Mock()
    monkeypatch.setattr(watch, "notify", send)
    state = tmp_path / "state.json"
    now = CLOSE + timedelta(seconds=120)
    for lines in [[], [], [BEAT] + [record(p) for p in watch.PAIRS]]:
        watch.update(watch.inspect_log(lines, now), state, tmp_path)
    assert send.call_count == 2
    assert "恢复" in send.call_args.args[1]
    assert not json.loads(state.read_text())["alerts"]


def test_failure_does_not_leak_credentials_or_lose_alert(tmp_path, monkeypatch, capsys):
    send = Mock(side_effect=OSError("secret"))
    monkeypatch.setattr(watch, "notify", send)
    state = tmp_path / "state.json"
    for offset in (90, 120, 391):
        watch.update(watch.inspect_log([], CLOSE + timedelta(seconds=offset)), state, tmp_path)
    assert send.call_count == 2
    assert json.loads(state.read_text())["alerts"]
    out = capsys.readouterr().out
    assert "secret" not in out and "<2>" in out and "Notification failed" in out


def test_no_false_recovery_during_next_boundary(tmp_path, monkeypatch):
    send = Mock()
    monkeypatch.setattr(watch, "notify", send)
    state = tmp_path / "state.json"
    watch.update(watch.inspect_log([], CLOSE - timedelta(seconds=30)), state, tmp_path)
    watch.update(watch.inspect_log([BEAT], CLOSE + timedelta(seconds=12)), state, tmp_path)
    assert send.call_count == 1
    assert json.loads(state.read_text())["alerts"]


def test_notification_uses_only_configured_destination(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"telegram": {"enabled": True, "token": "fake", "chat_id": "42"}}))
    response = Mock()
    response.read.return_value = b'{"ok":true}'
    from contextlib import nullcontext

    send = Mock(return_value=nullcontext(response))
    monkeypatch.setattr(watch, "urlopen", send)
    watch.notify(config, "test")
    request = send.call_args.args[0]
    assert json.loads(request.data) == {"chat_id": "42", "text": "test"}
    assert request.host == "api.telegram.org"
