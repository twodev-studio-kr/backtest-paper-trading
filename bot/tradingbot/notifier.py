"""Alerting. A ``Notifier`` interface plus a Telegram-format renderer that
writes messages to a local file and SQLite instead of sending them.

There are NO tokens and NO network calls here. A real TelegramNotifier would
implement ``_deliver`` with a Bot API call; this one just persists the exact
text that would have been sent.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Message:
    kind: str          # FILL | DAILY | HALT | ERROR
    title: str
    body: str
    ts: str


class Notifier(ABC):
    @abstractmethod
    def send(self, msg: Message) -> None:
        ...


class TelegramFileNotifier(Notifier):
    """Renders Telegram-style messages and appends them to a log file.

    Optionally also records to the SQLite store (via a callback) so the daily
    report and the portfolio images can read the real, sent messages back.
    """

    _ICON = {"FILL": "✅", "DAILY": "📊", "HALT": "⛔", "ERROR": "⚠️"}

    def __init__(self, log_path: str | Path, record=None):
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._record = record       # callable(ts, kind, title, body) or None
        self.sent: list[Message] = []

    def render(self, msg: Message) -> str:
        icon = self._ICON.get(msg.kind, "•")
        # Telegram message layout: bold title line, then body, then footer.
        lines = [f"{icon} *{msg.title}*", ""]
        lines.append(msg.body.rstrip())
        lines.append("")
        lines.append(f"🤖 모의투자 자동매매 봇 · {msg.ts}")
        return "\n".join(lines)

    def send(self, msg: Message) -> None:
        text = self.render(msg)
        self._deliver(text)
        self.sent.append(msg)
        if self._record:
            self._record(msg.ts, msg.kind, msg.title, msg.body)

    def _deliver(self, text: str) -> None:
        # Where a real notifier would POST to the Telegram Bot API, we append
        # the rendered text to a local file.
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(text + "\n" + ("─" * 32) + "\n")


# --- message builders (Korean) --------------------------------------------

def _now(date: str) -> str:
    return f"{date} 15:40"   # replay uses the session close time for the stamp


def fill_message(date: str, note: str, symbol_name: str, qty: int, price: float, fee: float) -> Message:
    body = (
        f"종목: {symbol_name}\n"
        f"내용: {note}\n"
        f"체결가: {price:,.0f}원 · 수량: {qty:,}주\n"
        f"수수료·세금: {fee:,.0f}원"
    )
    return Message("FILL", "체결 알림", body, _now(date))


def daily_message(
    date: str, equity: float, day_pnl: float, cum_pnl: float, positions: list[tuple[str, int, float]]
) -> Message:
    sign = "+" if day_pnl >= 0 else ""
    csign = "+" if cum_pnl >= 0 else ""
    pos_lines = "\n".join(
        f"  · {name} {qty:,}주 (평가 {val:,.0f}원)" for name, qty, val in positions
    ) or "  · 보유 종목 없음"
    body = (
        f"기준일: {date}\n"
        f"평가 자산: {equity:,.0f}원\n"
        f"당일 손익: {sign}{day_pnl:,.0f}원\n"
        f"누적 손익: {csign}{cum_pnl:,.0f}원\n"
        f"보유 종목:\n{pos_lines}"
    )
    return Message("DAILY", "일일 손익 요약", body, _now(date))


def halt_message(date: str, kind: str, day_pnl: float, limit: float) -> Message:
    if kind == "KILL_SWITCH":
        title = "킬스위치 작동 — 전체 매매 중지"
        body = (
            f"기준일: {date}\n"
            f"누적 손실이 한도({limit:,.0f}원)를 넘어 킬스위치가 작동했습니다.\n"
            f"수동 해제 전까지 신규 주문을 내지 않습니다."
        )
    else:
        title = "손실 한도 도달 — 당일 매매 중지"
        body = (
            f"기준일: {date}\n"
            f"당일 손익 {day_pnl:,.0f}원으로 일일 손실 한도({limit:,.0f}원)에 도달했습니다.\n"
            f"오늘은 신규 주문을 내지 않고 다음 영업일에 재개합니다."
        )
    return Message("HALT", title, body, _now(date))


def error_message(date: str, context: str, detail: str, attempt: int, max_attempts: int) -> Message:
    body = (
        f"기준일: {date}\n"
        f"상황: {context}\n"
        f"오류: {detail}\n"
        f"재시도: {attempt}/{max_attempts}회"
    )
    return Message("ERROR", "오류 · 재시도 알림", body, _now(date))
