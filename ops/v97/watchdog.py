"""Read-only, host-side health check for V9_7. All timestamps are UTC."""

import json
import re
import sys
from datetime import UTC, datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from urllib.request import Request, urlopen


PERIOD = timedelta(hours=4)
STEP = timedelta(minutes=15)
PAIRS = {"BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT"}
ENTRY = re.compile(
    r"v9_7 pair=(\S+) event=entry_gate reason=(?:pass|blocked) time=(.{19})\+00:00 "
    r".*latest_15m_open=(.{19})\+00:00 .*rechecked_4h=(True|False)"
)


def recent_lines(log: Path):
    # A rotation can split the four gate records or separate them from a heartbeat.
    for path in (log.with_suffix(".log.1"), log):
        try:
            with path.open("rb") as f:
                f.seek(max(0, f.seek(0, 2) - 512 * 1024))
                yield from (line.decode(errors="replace") for line in f)
        except FileNotFoundError:
            continue


def decision(line: str, boundary: datetime) -> tuple[str, str] | None:
    match = ENTRY.search(line)
    if not match:
        return None
    pair, candle, latest, checked = match.groups()
    if pair not in PAIRS or candle != str(boundary - PERIOD)[:19]:
        return None
    # Startup can report historical gates. Count the next slot only on recovery.
    if latest != str(boundary - STEP)[:19] and not (
        checked == "True" and latest == str(boundary)[:19]
    ):
        return None
    return pair, checked


def events(lines):
    for line in lines:
        if "Bot heartbeat." not in line and "event=entry_gate " not in line:
            continue
        try:
            stamp = datetime.fromisoformat(line[:23]).replace(tzinfo=UTC)
        except ValueError:
            continue
        yield stamp, line


def inspect_log(lines, now: datetime) -> dict:
    boundary = now.replace(hour=now.hour // 4 * 4, minute=0, second=0, microsecond=0)
    heartbeat = None
    running = False
    gates = {}
    rechecks = []
    for stamp, line in events(lines):
        if stamp > now:
            continue
        if "Bot heartbeat." in line:
            heartbeat = stamp
            running = "state='RUNNING'" in line
            continue
        if not boundary <= stamp < boundary + 2 * STEP:
            continue
        gate = decision(line, boundary)
        if not gate or gate[0] in gates:
            continue
        pair, checked = gate
        gates[pair] = round((stamp - boundary).total_seconds(), 3)
        if checked == "True":
            rechecks.append(pair)

    missing = sorted(PAIRS - gates.keys())
    alerts = []
    if not heartbeat or (now - heartbeat).total_seconds() > 150:
        alerts.append("RUNNING 心跳缺失超过 150 秒")
    elif not running:
        alerts.append("机器人未处于 RUNNING 状态")
    if missing and (now - boundary).total_seconds() >= 60:
        alerts.append(f"{boundary:%m-%d %H:%M} UTC 收盘缺少判定 {', '.join(missing)}")
    slow = sorted(pair for pair, delay in gates.items() if delay >= 60)
    if slow:
        alerts.append(f"{boundary:%m-%d %H:%M} UTC 判定延迟至少 60 秒 {', '.join(slow)}")
    return {
        "checked": now.isoformat(),
        "heartbeat": heartbeat.isoformat() if heartbeat else None,
        "boundary": boundary.isoformat(),
        "expected": len(PAIRS),
        "observed": len(gates),
        "delay_seconds": gates,
        "rechecked": sorted(rechecks),
        "missing": missing,
        "alerts": alerts,
    }


def notify(config: Path, message: str) -> None:
    # Only the deployment's existing alert destination. Never print URLs or responses.
    tg = json.loads(config.read_text())["telegram"]
    if not tg["enabled"]:
        raise ValueError("Telegram disabled")
    body = {"chat_id": tg["chat_id"], "text": message}
    if tg.get("topic_id"):
        body["message_thread_id"] = tg["topic_id"]
    request = Request(
        f"https://api.telegram.org/bot{tg['token']}/sendMessage",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=5) as response:  # noqa: S310 - fixed HTTPS endpoint
        if not json.load(response)["ok"]:
            raise RuntimeError("Notification failed")


def update(status: dict, state: Path, config: Path) -> None:
    old = json.loads(state.read_text()) if state.exists() else {}
    changed = old.get("alerts", []) != status["alerts"]
    # During the grace period of a new slot no positive recovery is known yet.
    if old.get("alerts") and not status["alerts"] and status["missing"]:
        status["alerts"] = old["alerts"]
        changed = False
    summary = ("boundary", "delay_seconds", "alerts")
    if any(status[k] != old.get(k) for k in summary):
        priority = "<2>" if status["alerts"] else "<6>"
        print(priority + json.dumps(status, ensure_ascii=False), flush=True)

    # Persist independently of Telegram. Retry delivery on a bounded schedule.
    pending = changed or old.get("retry_at") is not None
    now = datetime.fromisoformat(status["checked"])
    if pending:
        if not changed and now < datetime.fromisoformat(old["retry_at"]):
            status["retry_at"] = old["retry_at"]
        else:
            message = " / ".join(status["alerts"]) or "心跳和收盘判定已恢复"
            try:
                notify(config, "V9_7 实盘监控 | " + message)
            except (OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
                print(f"<3>Notification failed ({type(exc).__name__})", flush=True)
                status["retry_at"] = (now + timedelta(minutes=5)).isoformat()
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps(status, ensure_ascii=False) + "\n")
    tmp.replace(state)


if __name__ == "__main__":
    root = Path(sys.argv[1])
    result = inspect_log(recent_lines(root / "logs/freqtrade.log"), datetime.now(UTC))
    if len(sys.argv) == 2:  # Offline inspection never sends or writes anything.
        print(json.dumps(result, ensure_ascii=False))
    else:
        update(result, Path(sys.argv[2]), root / "secrets/config_private.json")
