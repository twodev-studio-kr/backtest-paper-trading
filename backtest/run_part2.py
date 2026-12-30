"""Part 2 - overfitting check (case study B: "과최적화 점검").

Three honest tests on the MA-crossover strategy / KODEX 200:
1. Parameter grid sweep over (short, long) windows -> Sharpe & CAGR heatmaps.
2. In-sample vs out-of-sample split: optimise on the first part, apply the
   winning parameters to the untouched second part, measure the drop.
3. Walk-forward: roll a train/test window forward, re-optimising on each train
   window and trading the next test window out of sample. Stitch the real OOS
   results together.

Every number is produced by an actual backtest run; nothing is hand-set.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

import data_loader
import engine
import numpy as np
import pandas as pd
import strategies as st

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"
OUT.mkdir(exist_ok=True)

INSTRUMENT_CODE = "069500"
INSTRUMENT_NAME = "KODEX 200 (069500)"

SHORTS = [5, 10, 15, 20, 25, 30, 40, 50]
LONGS = [40, 60, 80, 100, 120, 150, 180, 200]

log = logging.getLogger("overfit")


def _setup_log() -> Path:
    log_path = OUT / "run_part2.log"
    log.setLevel(logging.INFO)
    log.handlers.clear()
    fmt = logging.Formatter("%(asctime)s  %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    for h in (logging.FileHandler(log_path, mode="w", encoding="utf-8"), logging.StreamHandler()):
        h.setFormatter(fmt)
        log.addHandler(h)
    return log_path


def _metric_on(prices: pd.DataFrame, signal: pd.Series, costs: engine.Costs, key: str) -> float:
    """Run a backtest restricted to ``prices`` using a precomputed ``signal``."""
    sig = signal.reindex(prices.index).fillna(0)
    res = engine.run(prices, sig, costs=costs)
    return res.metrics[key]


def grid_sweep(prices: pd.DataFrame, costs: engine.Costs) -> dict:
    """Full-period Sharpe & CAGR for every (short, long) with short < long."""
    sharpe = np.full((len(SHORTS), len(LONGS)), np.nan)
    cagr = np.full((len(SHORTS), len(LONGS)), np.nan)
    for si, s in enumerate(SHORTS):
        for li, long_w in enumerate(LONGS):
            if s >= long_w:
                continue
            sig = st.ma_crossover(prices, short=s, long=long_w)
            res = engine.run(prices, sig, costs=costs)
            sharpe[si, li] = res.metrics["sharpe"]
            cagr[si, li] = res.metrics["cagr"]
    best = np.unravel_index(np.nanargmax(sharpe), sharpe.shape)
    best_params = (SHORTS[best[0]], LONGS[best[1]])
    log.info("그리드 스윕: %d개 조합 · 전체기간 샤프 최고 = %s (short=%d, long=%d, Sharpe=%.2f)",
             int(np.isfinite(sharpe).sum()), best_params, best_params[0], best_params[1],
             sharpe[best])
    return {
        "shorts": SHORTS, "longs": LONGS,
        "sharpe": [[None if np.isnan(v) else round(float(v), 3) for v in row] for row in sharpe],
        "cagr": [[None if np.isnan(v) else round(float(v), 4) for v in row] for row in cagr],
        "best_by_sharpe": {"short": best_params[0], "long": best_params[1],
                           "sharpe": round(float(sharpe[best]), 3),
                           "cagr": round(float(cagr[best]), 4)},
    }


def _optimise(prices: pd.DataFrame, costs: engine.Costs, key: str = "sharpe") -> tuple[int, int, float]:
    """Return the (short, long) that maximises ``key`` on ``prices``."""
    best_val, best = -np.inf, (SHORTS[0], LONGS[0])
    for s in SHORTS:
        for long_w in LONGS:
            if s >= long_w:
                continue
            sig = st.ma_crossover(prices, short=s, long=long_w)
            val = engine.run(prices, sig, costs=costs).metrics[key]
            if val is not None and np.isfinite(val) and val > best_val:
                best_val, best = val, (s, long_w)
    return best[0], best[1], best_val


def in_out_sample(prices: pd.DataFrame, costs: engine.Costs, split: float = 0.6) -> dict:
    """Optimise on the first ``split`` of the data, test on the rest untouched."""
    n = len(prices)
    cut = int(n * split)
    is_px, oos_px = prices.iloc[:cut], prices.iloc[cut:]
    s, long_w, is_sharpe = _optimise(is_px, costs, key="sharpe")

    # Signal computed on the full series (rolling, no look-ahead), then sliced.
    full_sig = st.ma_crossover(prices, short=s, long=long_w)
    is_res = engine.run(is_px, full_sig.reindex(is_px.index).fillna(0), costs=costs)
    oos_res = engine.run(oos_px, full_sig.reindex(oos_px.index).fillna(0), costs=costs)
    log.info("IS/OOS 분할: IS=%s~%s, OOS=%s~%s · 최적 파라미터(IS 샤프 기준)=short %d/long %d",
             is_px.index[0].date(), is_px.index[-1].date(),
             oos_px.index[0].date(), oos_px.index[-1].date(), s, long_w)
    log.info("  IS  CAGR %.2f%%  Sharpe %.2f  MDD %.2f%%",
             is_res.metrics["cagr"] * 100, is_res.metrics["sharpe"], is_res.metrics["mdd"] * 100)
    log.info("  OOS CAGR %.2f%%  Sharpe %.2f  MDD %.2f%%  (성과 하락폭 Sharpe %.2f)",
             oos_res.metrics["cagr"] * 100, oos_res.metrics["sharpe"], oos_res.metrics["mdd"] * 100,
             oos_res.metrics["sharpe"] - is_res.metrics["sharpe"])
    return {
        "split_ratio": split,
        "optimised_params": {"short": s, "long": long_w},
        "in_sample": {"period": [str(is_px.index[0].date()), str(is_px.index[-1].date())], **is_res.metrics},
        "out_of_sample": {"period": [str(oos_px.index[0].date()), str(oos_px.index[-1].date())], **oos_res.metrics},
        "degradation": {
            "sharpe_drop": round(is_res.metrics["sharpe"] - oos_res.metrics["sharpe"], 3),
            "cagr_drop_pct_points": round((is_res.metrics["cagr"] - oos_res.metrics["cagr"]) * 100, 2),
        },
    }


def walk_forward(prices: pd.DataFrame, costs: engine.Costs,
                 train_years: int = 3, test_years: int = 1) -> dict:
    """Rolling re-optimisation. Each step optimises (short,long) on the train
    window and trades the next test window out of sample. OOS returns are
    chained to measure true walk-forward performance."""
    start = prices.index[0]
    end = prices.index[-1]
    steps = []
    oos_equity_parts = []
    cursor = start
    base_cash = 10_000_000.0
    equity_level = base_cash

    while True:
        train_start = cursor
        train_end = train_start + pd.DateOffset(years=train_years)
        test_end = train_end + pd.DateOffset(years=test_years)
        if train_end >= end:
            break
        train_px = prices.loc[train_start:train_end]
        test_px = prices.loc[train_end:min(test_end, end)]
        if len(test_px) < 20 or len(train_px) < 200:
            break
        s, long_w, _ = _optimise(train_px, costs, key="sharpe")
        # Signal from full history (no look-ahead), executed only on the test window.
        full_sig = st.ma_crossover(prices, short=s, long=long_w)
        test_res = engine.run(test_px, full_sig.reindex(test_px.index).fillna(0),
                              costs=costs, initial_cash=equity_level)
        # Chain equity so the stitched curve compounds across windows.
        chained = test_res.equity
        oos_equity_parts.append(chained)
        equity_level = float(chained.iloc[-1])
        steps.append({
            "train": [str(train_px.index[0].date()), str(train_px.index[-1].date())],
            "test": [str(test_px.index[0].date()), str(test_px.index[-1].date())],
            "params": {"short": s, "long": long_w},
            "test_cagr": round(test_res.metrics["cagr"], 4),
            "test_sharpe": round(test_res.metrics["sharpe"], 3),
            "test_mdd": round(test_res.metrics["mdd"], 4),
            "test_return": round(test_res.metrics["total_return"], 4),
            "num_trades": test_res.metrics["num_trades"],
        })
        cursor = cursor + pd.DateOffset(years=test_years)

    # Stitch OOS windows into one equity curve and compute overall OOS metrics.
    stitched = pd.concat([p[~p.index.duplicated(keep="first")] for p in oos_equity_parts])
    stitched = stitched[~stitched.index.duplicated(keep="first")].sort_index()
    oos_metrics = engine.compute_metrics(stitched, [], base_cash)

    # Benchmark on the same stitched OOS span for comparison.
    span = prices.loc[stitched.index[0]:stitched.index[-1]]
    bh = engine.buy_and_hold(span, costs=costs)

    log.info("워크포워드: %d개 구간 (학습 %d년 / 검증 %d년, 1년씩 전진)", len(steps), train_years, test_years)
    for stp in steps:
        log.info("  학습 %s~%s → 최적 short %d/long %d → 검증 %s~%s: 수익률 %.1f%%  Sharpe %.2f",
                 stp["train"][0], stp["train"][1], stp["params"]["short"], stp["params"]["long"],
                 stp["test"][0], stp["test"][1], stp["test_return"] * 100, stp["test_sharpe"])
    log.info("  누적 OOS: CAGR %.2f%%  Sharpe %.2f  MDD %.2f%%  (동기간 매수후보유 CAGR %.2f%%  Sharpe %.2f)",
             oos_metrics["cagr"] * 100, oos_metrics["sharpe"], oos_metrics["mdd"] * 100,
             bh.metrics["cagr"] * 100, bh.metrics["sharpe"])

    # Save stitched walk-forward equity for the image.
    pd.DataFrame({"walkforward_oos": stitched, "buy_and_hold": bh.equity}).to_csv(
        OUT / "walkforward_equity.csv", encoding="utf-8")

    return {
        "train_years": train_years, "test_years": test_years,
        "steps": steps,
        "stitched_oos": {k: oos_metrics[k] for k in
                         ("cagr", "sharpe", "mdd", "total_return", "start", "end", "years")},
        "benchmark_same_span": {k: bh.metrics[k] for k in ("cagr", "sharpe", "mdd", "total_return")},
    }


def main() -> None:
    _setup_log()
    log.info("=== Part 2: 과최적화 점검 시작 ===")
    costs = engine.Costs()
    df, source = data_loader.load(INSTRUMENT_CODE)
    log.info("데이터: %s  소스=%s  %d개 거래일  %s~%s",
             INSTRUMENT_NAME, source, len(df), df.index[0].date(), df.index[-1].date())

    grid = grid_sweep(df, costs)
    ios = in_out_sample(df, costs, split=0.6)
    wf = walk_forward(df, costs, train_years=3, test_years=1)

    out = {
        "instrument": INSTRUMENT_NAME, "code": INSTRUMENT_CODE, "data_source": source,
        "strategy": "이동평균 교차 (MA crossover)",
        "period": {"start": str(df.index[0].date()), "end": str(df.index[-1].date()), "trading_days": len(df)},
        "grid_sweep": grid,
        "in_out_sample": ios,
        "walk_forward": wf,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    path = OUT / "results_part2.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info("결과 JSON 저장: %s", path.name)
    log.info("=== Part 2 완료 ===")


if __name__ == "__main__":
    main()
