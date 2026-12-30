"""Fetch and cache real daily OHLCV for Korean stocks/ETFs.

Source priority: FinanceDataReader -> pykrx -> yfinance. Data is cached to
CSV under ``data/`` so later runs are reproducible and do not re-hit the source.
All prices are KRW. No synthetic data is ever generated: if every source
fails, the caller gets an exception and must stop.
"""
from __future__ import annotations

import time
from pathlib import Path

import pandas as pd

DATA_DIR = Path(__file__).resolve().parent / "data"
DATA_DIR.mkdir(exist_ok=True)

# Columns the rest of the engine relies on.
OHLCV = ["Open", "High", "Low", "Close", "Volume"]


def _from_fdr(code: str, start: str, end: str) -> pd.DataFrame:
    import FinanceDataReader as fdr

    df = fdr.DataReader(code, start, end)
    return df[OHLCV].copy()


def _from_pykrx(code: str, start: str, end: str) -> pd.DataFrame:
    from pykrx import stock

    s = start.replace("-", "")
    e = end.replace("-", "")
    df = stock.get_market_ohlcv(s, e, code)  # 시가 고가 저가 종가 거래량 ...
    df = df.rename(
        columns={"시가": "Open", "고가": "High", "저가": "Low", "종가": "Close", "거래량": "Volume"}
    )
    df.index.name = "Date"
    return df[OHLCV].copy()


def _from_yfinance(code: str, start: str, end: str) -> pd.DataFrame:
    import yfinance as yf

    # KRX codes map to <code>.KS (KOSPI) on Yahoo; ETFs use the same suffix.
    ticker = code if "." in code else f"{code}.KS"
    df = yf.download(ticker, start=start, end=end, progress=False, auto_adjust=True)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.index.name = "Date"
    return df[OHLCV].copy()


_SOURCES = [("FinanceDataReader", _from_fdr), ("pykrx", _from_pykrx), ("yfinance", _from_yfinance)]


def load(code: str, start: str = "2015-01-01", end: str | None = None, *, refresh: bool = False):
    """Return (DataFrame, source_name). Uses CSV cache unless ``refresh``.

    Raises RuntimeError only if no source yields data at all.
    """
    end = end or pd.Timestamp.today().strftime("%Y-%m-%d")
    cache = DATA_DIR / f"{code}_{start}_{end}.csv"
    meta = DATA_DIR / f"{code}_{start}_{end}.source.txt"
    if cache.exists() and not refresh:
        df = pd.read_csv(cache, index_col="Date", parse_dates=True)
        src = meta.read_text(encoding="utf-8").strip() if meta.exists() else "cache"
        return df, src

    errors: list[str] = []
    for name, fn in _SOURCES:
        try:
            df = fn(code, start, end)
            df = df.dropna()
            df = df[(df[OHLCV] > 0).all(axis=1)]  # drop halted/blank bars
            if len(df) < 200:
                raise ValueError(f"only {len(df)} rows returned")
            df.to_csv(cache, encoding="utf-8")
            meta.write_text(name, encoding="utf-8")
            return df, name
        except Exception as exc:  # noqa: BLE001 - try the next source
            errors.append(f"{name}: {exc}")
            time.sleep(1.0)  # be polite between sources

    raise RuntimeError("모든 데이터 소스 실패 - 합성 데이터 생성 안 함:\n" + "\n".join(errors))


if __name__ == "__main__":
    frame, source = load("069500")
    print(f"source={source} rows={len(frame)} {frame.index[0].date()}~{frame.index[-1].date()}")
