"""Part 1 - run two strategies on one ETF, write JSON / CSV / Excel / log.

Case study A: "전략 백테스트 리포트".
Honest reporting: results are printed and saved exactly as computed, even
where a strategy underperforms simple buy-and-hold.
"""
from __future__ import annotations

import csv
import json
import logging
from datetime import datetime
from pathlib import Path

import data_loader
import engine
import pandas as pd
import report
import strategies as st

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"
OUT.mkdir(exist_ok=True)

INSTRUMENT_CODE = "069500"
INSTRUMENT_NAME = "KODEX 200 (069500)"

log = logging.getLogger("backtest")


def _setup_log() -> Path:
    log_path = OUT / "run_part1.log"
    log.setLevel(logging.INFO)
    log.handlers.clear()
    fmt = logging.Formatter("%(asctime)s  %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(log_path, mode="w", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    log.addHandler(fh)
    log.addHandler(sh)
    return log_path


def yearly_returns(equity: pd.Series) -> dict[int, float]:
    """Calendar-year returns from the equity curve (end-of-year to end-of-year)."""
    year_end = equity.resample("YE").last()
    out: dict[int, float] = {}
    prev = None
    for ts, val in year_end.items():
        year = ts.year
        if prev is None:
            # first partial year: from initial equity base
            base = equity.iloc[0]
            out[year] = val / base - 1
        else:
            out[year] = val / prev - 1
        prev = val
    return out


def main() -> None:
    _setup_log()
    log.info("=== Part 1: 전략 백테스트 시작 ===")
    costs = engine.Costs()
    log.info("비용 가정: 수수료 %.3f%%/편도, 매도세 %.3f%%, 슬리피지 %.2f%% (익일 시가 체결)",
             costs.commission * 100, costs.sell_tax * 100, costs.slippage * 100)
    log.info("  주의: ETF는 증권거래세 면제 대상이라 매도세 0%로 둠 (개별 주식은 0.15%)")

    df, source = data_loader.load(INSTRUMENT_CODE)
    log.info("데이터 수집 완료: %s  소스=%s  %d개 거래일  %s ~ %s",
             INSTRUMENT_NAME, source, len(df), df.index[0].date(), df.index[-1].date())

    strat_defs = [
        ("이동평균 교차 (20/60)", st.ma_crossover(df, short=20, long=60)),
        ("RSI 평균회귀 (14, 30/55)", st.rsi_mean_reversion(df, period=14, low=30, high=55)),
    ]

    results = []
    for name, sig in strat_defs:
        res = engine.run(df, sig, costs=costs, name=name)
        results.append(res)
        m = res.metrics
        log.info("[%s] CAGR %.2f%%  MDD %.2f%%  Sharpe %.2f  거래 %d회  승률 %.1f%%  PF %s",
                 name, m["cagr"] * 100, m["mdd"] * 100, m["sharpe"], m["num_trades"],
                 (m["win_rate"] or 0) * 100, f"{m['profit_factor']:.2f}" if m["profit_factor"] else "-")

    bench = engine.buy_and_hold(df, costs=costs)
    bm = bench.metrics
    log.info("[%s] CAGR %.2f%%  MDD %.2f%%  Sharpe %.2f", bench.name, bm["cagr"] * 100, bm["mdd"] * 100, bm["sharpe"])

    # Honest verdict vs benchmark.
    for res in results:
        diff = res.metrics["cagr"] - bm["cagr"]
        verdict = "벤치마크 상회" if diff > 0 else "벤치마크 하회"
        log.info("  → %s: CAGR 기준 %s (%.2f%%p), MDD는 %s",
                 res.name, verdict, diff * 100,
                 "개선" if res.metrics["mdd"] > bm["mdd"] else "악화")

    # ---- results JSON ----
    all_series = {r.name: r for r in results}
    all_series[bench.name] = bench
    yearly = {name: {int(k): v for k, v in yearly_returns(r.equity).items()}
              for name, r in all_series.items()}

    results_json = {
        "instrument": INSTRUMENT_NAME,
        "code": INSTRUMENT_CODE,
        "data_source": source,
        "period": {"start": str(df.index[0].date()), "end": str(df.index[-1].date()), "trading_days": len(df)},
        "costs": {"commission": costs.commission, "sell_tax": costs.sell_tax, "slippage": costs.slippage,
                  "note": "ETF는 증권거래세 면제; 개별 주식은 매도세 0.15% 적용"},
        "execution": "익일 시가 체결 (next-bar-open), 룩어헤드 없음",
        "strategies": {r.name: r.metrics for r in results},
        "benchmark": {bench.name: bench.metrics},
        "yearly_returns": {name: {str(k): v for k, v in yr.items()} for name, yr in yearly.items()},
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    json_path = OUT / "results_part1.json"
    json_path.write_text(json.dumps(results_json, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("결과 JSON 저장: %s", json_path.name)

    # ---- equity curves CSV (for image rendering) ----
    eq_df = pd.DataFrame({name: r.equity for name, r in all_series.items()})
    eq_df.index.name = "Date"
    eq_df.to_csv(OUT / "equity_curves.csv", encoding="utf-8")
    log.info("자산곡선 CSV 저장: equity_curves.csv")

    # ---- trades CSV (all strategies) ----
    trades_path = OUT / "trades_part1.csv"
    with trades_path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["strategy", "no", "entry_date", "exit_date", "entry_price", "exit_price",
                    "shares", "pnl_krw", "return", "holding_days", "cost_krw"])
        for res in results:
            for i, t in enumerate(res.trades, start=1):
                w.writerow([res.name, i, t.entry_date.date(), t.exit_date.date(),
                            round(t.entry_price), round(t.exit_price), t.shares,
                            round(t.pnl), f"{t.ret:.6f}", t.holding_days, round(t.cost)])
    log.info("거래내역 CSV 저장: %s (%d건)", trades_path.name, sum(len(r.trades) for r in results))

    # ---- Excel report ----
    xlsx_path = OUT / "backtest_report.xlsx"
    report.build(xlsx_path, INSTRUMENT_NAME, results, bench, yearly, costs)
    log.info("엑셀 리포트 저장: %s", xlsx_path.name)

    log.info("=== Part 1 완료 ===")


if __name__ == "__main__":
    main()
