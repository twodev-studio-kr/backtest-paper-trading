"""Entry point: run the paper-trading replay end to end.

    python run.py                 # fresh run (clears previous outputs)
    python run.py --resume        # restart recovery from the persisted state
    python run.py --config path   # use a different config file

This replays REAL historical Korean daily bars through a SIMULATED broker.
It never connects to a real brokerage and never places real orders.
"""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

import yaml
from tradingbot import data as datamod
from tradingbot.engine import Engine, EngineConfig
from tradingbot.notifier import TelegramFileNotifier
from tradingbot.paper_broker import ExecConfig, PaperBroker
from tradingbot.report import build_report, write_excel, write_json
from tradingbot.risk import RiskConfig, RiskManager
from tradingbot.store import Store
from tradingbot.strategy import build_strategy

ROOT = Path(__file__).resolve().parent


class Logger:
    """Writes the Korean run log to both stdout and a file."""

    def __init__(self, path: Path, append: bool):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = path.open("a" if append else "w", encoding="utf-8")

    def __call__(self, msg: str) -> None:
        print(msg)
        self.fh.write(msg + "\n")
        self.fh.flush()

    def close(self) -> None:
        self.fh.close()


def _abs(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else ROOT / path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config/strategy.yaml"))
    ap.add_argument("--resume", action="store_true", help="restart recovery from persisted state")
    ap.add_argument("--stop-after", default=None, help="process up to this date then exit (simulate a crash)")
    args = ap.parse_args()

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    run_cfg = cfg["run"]
    symbols: dict[str, str] = {str(k): v for k, v in run_cfg["symbols"].items()}

    data_dir = _abs(cfg["paths"]["data_dir"])
    db_file = _abs(cfg["paths"]["db_file"])
    run_log = _abs(cfg["paths"]["run_log"])
    messages_log = _abs(cfg["paths"]["messages_log"])

    if not args.resume:
        for f in (db_file, messages_log):
            if f.exists():
                f.unlink()

    log = Logger(run_log, append=args.resume)
    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    mode = "재시작(복구)" if args.resume else "신규"
    log("=" * 64)
    log(f"모의투자 자동매매 봇 실행 [{mode}] — {started}")
    log(f"전략: {cfg['strategy']['type']} · 대상: {', '.join(symbols.values())}")
    log(f"기간: {run_cfg['start']} ~ {run_cfg['end']} · 초기자금 {run_cfg['initial_cash']:,}원")
    log("※ 모의(시뮬레이션) 브로커 환경 — 실제 주문/계좌 연결 없음")
    log("=" * 64)

    prices = datamod.load_prices(list(symbols), run_cfg["start"], run_cfg["end"], data_dir, log=log)
    calendar = datamod.trading_calendar(prices)
    log(f"[데이터] 거래일 {len(calendar)}일 적재 완료 ({calendar[0]} ~ {calendar[-1]})")

    exec_cfg = ExecConfig(**cfg["execution"])
    risk_cfg = RiskConfig(**cfg["risk"])
    eng_cfg = EngineConfig(
        symbols=symbols,
        initial_cash=float(run_cfg["initial_cash"]),
        cash_fraction_per_order=float(cfg["sizing"]["cash_fraction_per_order"]),
        exec_cfg=exec_cfg,
        risk_cfg=risk_cfg,
        transient_delay_threshold=float(cfg["ops"]["transient_delay_threshold"]),
        max_submit_retries=int(cfg["ops"]["max_submit_retries"]),
    )

    store = Store(db_file)
    strategy = build_strategy(cfg["strategy"])

    if args.resume:
        broker = store.rehydrate_broker(eng_cfg.initial_cash, exec_cfg)
        risk_state = store.load_risk_state()
        risk = RiskManager(risk_cfg, risk_state)
        start_after = store.get_meta("last_processed_date")
        log(f"[복구] 마지막 처리일 {start_after} 이후부터 재개 — "
            f"현금 {broker.get_cash():,.0f}원, 보유 {len(broker.get_positions())}종목")
    else:
        broker = PaperBroker(eng_cfg.initial_cash, exec_cfg)
        risk = RiskManager(risk_cfg)
        start_after = None

    notifier = TelegramFileNotifier(messages_log, record=store.record_message)

    engine = Engine(eng_cfg, prices, calendar, broker, risk, store, notifier, strategy, log=log)
    stats = engine.run(start_after=start_after, stop_after=args.stop_after)

    log("-" * 64)
    log("실행 요약")
    log(f"  거래일수: {stats.days}일 ({stats.first_day} ~ {stats.last_day})")
    log(f"  주문: {stats.orders}건 · 체결: {stats.fills}건(부분체결 {stats.partials}) · "
        f"거부: {stats.rejects}건 · 취소: {stats.cancels}건")
    log(f"  중복 주문 차단: {stats.duplicates_blocked}건 · 접수 재시도: {stats.retries}건")
    log(f"  일일 손실 한도 발동: {stats.daily_halts}일 · 킬스위치: {'작동' if stats.kill_switch_tripped else '미작동'}")
    log(f"  알림 발송: 체결 {stats.alerts['FILL']} · 손익요약 {stats.alerts['DAILY']} · "
        f"중지 {stats.alerts['HALT']} · 오류 {stats.alerts['ERROR']}")
    log(f"  최종 평가자산: {stats.final_equity:,.0f}원 (누적손익 {stats.final_equity - eng_cfg.initial_cash:+,.0f}원)")

    # Reconciliation: engine-side positions vs broker-side positions.
    recon_ok = _reconcile(store, broker, log)
    log(f"  정합성 점검(봇 ↔ 브로커 포지션): {'일치' if recon_ok else '불일치'}")

    # Reports
    report = build_report(db_file, symbols, eng_cfg.initial_cash)
    json_path = write_json(report, _abs(cfg["paths"]["output_dir"]) / "daily_report.json")
    xlsx_path = write_excel(report, _abs(cfg["paths"]["output_dir"]) / "daily_report.xlsx")
    log(f"  리포트: {json_path.name}, {xlsx_path.name}")
    log("-" * 64)
    store.close()
    log.close()


def _reconcile(store: Store, broker: PaperBroker, log) -> bool:
    """Compare positions persisted (bot view) with broker.get_positions()."""
    import sqlite3

    conn = sqlite3.connect(store.db_file)
    conn.row_factory = sqlite3.Row
    persisted = {r["symbol"]: r["quantity"] for r in conn.execute("SELECT symbol, quantity FROM positions")}
    conn.close()
    broker_pos = {s: p.quantity for s, p in broker.get_positions().items()}
    ok = persisted == broker_pos
    if not ok:
        log(f"  [경고] 포지션 불일치 봇={persisted} 브로커={broker_pos}")
    return ok


if __name__ == "__main__":
    main()
