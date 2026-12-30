"""Historical price data loading with CSV caching.

Source priority: FinanceDataReader -> pykrx -> yfinance. Real daily bars only.
If none of them yield data, the caller is expected to stop and report, never
to fall back to synthetic data.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import pandas as pd


@dataclass(frozen=True)
class Bar:
    """A single daily OHLCV bar for one symbol."""

    date: str          # YYYY-MM-DD
    open: float
    high: float
    low: float
    close: float
    volume: int


def _csv_path(data_dir: Path, symbol: str) -> Path:
    return data_dir / f"{symbol}.csv"


def _fetch_one(symbol: str, start: str, end: str) -> pd.DataFrame:
    """Fetch one symbol's daily bars from the first source that works."""
    errors: list[str] = []

    # 1) FinanceDataReader
    try:
        import FinanceDataReader as fdr

        df = fdr.DataReader(symbol, start, end)
        if df is not None and not df.empty:
            return _normalise(df)
    except Exception as exc:  # pragma: no cover - network dependent
        errors.append(f"FinanceDataReader: {exc}")

    # 2) pykrx
    try:  # pragma: no cover - fallback path
        from pykrx import stock

        df = stock.get_market_ohlcv(start.replace("-", ""), end.replace("-", ""), symbol)
        if df is not None and not df.empty:
            df = df.rename(
                columns={"시가": "Open", "고가": "High", "저가": "Low", "종가": "Close", "거래량": "Volume"}
            )
            return _normalise(df)
    except Exception as exc:  # pragma: no cover
        errors.append(f"pykrx: {exc}")

    # 3) yfinance (KRX suffix)
    try:  # pragma: no cover - fallback path
        import yfinance as yf

        yf_symbol = f"{symbol}.KS"
        df = yf.download(yf_symbol, start=start, end=end, progress=False, auto_adjust=False)
        if df is not None and not df.empty:
            return _normalise(df)
    except Exception as exc:  # pragma: no cover
        errors.append(f"yfinance: {exc}")

    raise RuntimeError(f"{symbol} 가격 데이터를 어떤 소스에서도 받지 못했습니다: {'; '.join(errors)}")


def _normalise(df: pd.DataFrame) -> pd.DataFrame:
    """Return a clean frame indexed by date string with OHLCV columns."""
    # yfinance can return a column MultiIndex; flatten it.
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0] for c in df.columns]
    df = df.rename(columns=str.title)
    cols = ["Open", "High", "Low", "Close", "Volume"]
    df = df[[c for c in cols if c in df.columns]].copy()
    df = df.dropna()
    df.index = pd.to_datetime(df.index).strftime("%Y-%m-%d")
    df.index.name = "Date"
    return df


def load_prices(
    symbols: list[str],
    start: str,
    end: str,
    data_dir: Path,
    *,
    polite_delay: float = 0.6,
    log=print,
) -> dict[str, list[Bar]]:
    """Load daily bars for each symbol, caching to CSV in ``data_dir``.

    Already-cached symbols are read from disk; missing ones are fetched with a
    polite delay between requests.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, list[Bar]] = {}
    for i, symbol in enumerate(symbols):
        path = _csv_path(data_dir, symbol)
        if path.exists():
            df = pd.read_csv(path, dtype={"Date": str}).set_index("Date")
            log(f"[데이터] {symbol} 캐시 사용 ({len(df)}일) -> {path.name}")
        else:
            if i > 0:
                time.sleep(polite_delay)  # space out requests
            log(f"[데이터] {symbol} 실데이터 수신 중 ({start} ~ {end}) ...")
            df = _fetch_one(symbol, start, end)
            df.to_csv(path, encoding="utf-8")
            log(f"[데이터] {symbol} 저장 완료 ({len(df)}일) -> {path.name}")
        out[symbol] = [
            Bar(
                date=str(idx),
                open=float(r.Open),
                high=float(r.High),
                low=float(r.Low),
                close=float(r.Close),
                volume=int(r.Volume),
            )
            for idx, r in df.iterrows()
        ]
    return out


def trading_calendar(prices: dict[str, list[Bar]]) -> list[str]:
    """Union of all dates across symbols, sorted ascending."""
    dates: set[str] = set()
    for bars in prices.values():
        dates.update(b.date for b in bars)
    return sorted(dates)
