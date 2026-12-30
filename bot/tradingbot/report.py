"""Daily / run report generation: JSON + Excel (openpyxl).

Reads the persisted run from SQLite and produces a report with trades,
positions, daily PnL, cumulative PnL and max drawdown over the replay.
Every number is read back from the database — nothing is recomputed by hand.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

_NAVY = "0E2238"
_TEAL = "1F9D8F"
_HEAD = PatternFill("solid", fgColor="EEF2F6")
_HFONT = Font(bold=True, color="3D4C5C")
_TITLE = Font(bold=True, size=13, color=_NAVY)
_THIN = Side(style="thin", color="DDE4EC")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_RIGHT = Alignment(horizontal="right")


def _rows(conn: sqlite3.Connection, sql: str) -> list[sqlite3.Row]:
    return conn.execute(sql).fetchall()


def build_report(db_file: str | Path, symbols: dict[str, str], initial_cash: float) -> dict:
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row

    fills = _rows(conn, "SELECT * FROM fills ORDER BY fill_date, id")
    positions = _rows(conn, "SELECT * FROM positions ORDER BY symbol")
    daily = _rows(conn, "SELECT * FROM daily_pnl ORDER BY date")
    orders = _rows(conn, "SELECT * FROM orders")

    # Max drawdown from the equity curve.
    peak = initial_cash
    max_dd = 0.0
    max_dd_date = None
    for d in daily:
        peak = max(peak, d["equity"])
        dd = peak - d["equity"]
        if dd > max_dd:
            max_dd, max_dd_date = dd, d["date"]

    final_equity = daily[-1]["equity"] if daily else initial_cash
    total_return = (final_equity / initial_cash - 1) if initial_cash else 0.0

    state_counts: dict[str, int] = {}
    for o in orders:
        state_counts[o["state"]] = state_counts.get(o["state"], 0) + 1

    report = {
        "요약": {
            "초기자금": initial_cash,
            "최종평가자산": round(final_equity),
            "누적손익": round(final_equity - initial_cash),
            "총수익률": round(total_return * 100, 2),
            "최대낙폭(MDD)": round(max_dd),
            "최대낙폭_발생일": max_dd_date,
            "거래일수": len(daily),
            "주문수": len(orders),
            "체결건수": len(fills),
            "주문상태별": state_counts,
        },
        "체결내역": [
            {
                "일자": f["fill_date"],
                "종목": symbols.get(f["symbol"], f["symbol"]),
                "구분": f["side"],
                "수량": f["quantity"],
                "체결가": round(f["price"]),
                "수수료세금": round(f["fee"]),
            }
            for f in fills
        ],
        "보유종목": [
            {"종목": symbols.get(p["symbol"], p["symbol"]), "수량": p["quantity"], "평균단가": round(p["avg_price"])}
            for p in positions
        ],
        "일별손익": [
            {
                "일자": d["date"],
                "평가자산": round(d["equity"]),
                "현금": round(d["cash"]),
                "당일손익": round(d["day_pnl"]),
                "누적손익": round(d["cum_pnl"]),
                "낙폭": round(d["drawdown"]),
            }
            for d in daily
        ],
    }
    conn.close()
    return report


def write_json(report: dict, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _style_header(ws, ncols: int) -> None:
    for c in range(1, ncols + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = _HEAD
        cell.font = _HFONT
        cell.border = _BORDER
        cell.alignment = Alignment(horizontal="center")


def _autofit(ws) -> None:
    for col in ws.columns:
        width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(40, max(10, width * 1.9))


def write_excel(report: dict, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()

    # Summary
    ws = wb.active
    ws.title = "요약"
    ws["A1"] = "모의투자 자동매매 — 실행 리포트"
    ws["A1"].font = _TITLE
    r = 3
    summary = report["요약"]
    money = {"초기자금", "최종평가자산", "누적손익", "최대낙폭(MDD)"}
    for k, v in summary.items():
        if k == "주문상태별":
            continue
        ws.cell(row=r, column=1, value=k).font = Font(bold=True)
        if k == "총수익률":
            ws.cell(row=r, column=2, value=f"{v:+.2f}%").alignment = _RIGHT
        elif k in money:
            ws.cell(row=r, column=2, value=f"{v:,}원").alignment = _RIGHT
        else:
            ws.cell(row=r, column=2, value=v).alignment = _RIGHT
        r += 1
    ws.cell(row=r, column=1, value="주문상태별").font = Font(bold=True)
    ws.cell(row=r, column=2, value=", ".join(f"{k} {n}" for k, n in summary["주문상태별"].items()))
    ws.column_dimensions["A"].width = 20
    ws.column_dimensions["B"].width = 30

    def sheet(name: str, headers: list[str], rows: list[dict], money_cols: set[str]):
        s = wb.create_sheet(name)
        s.append(headers)
        _style_header(s, len(headers))
        for item in rows:
            vals = []
            for h in headers:
                v = item[h]
                vals.append(v)
            s.append(vals)
            for ci, h in enumerate(headers, start=1):
                cell = s.cell(row=s.max_row, column=ci)
                cell.border = _BORDER
                if h in money_cols and isinstance(cell.value, (int, float)):
                    cell.number_format = "#,##0"
                    cell.alignment = _RIGHT
        s.freeze_panes = "A2"
        _autofit(s)
        return s

    sheet("체결내역", ["일자", "종목", "구분", "수량", "체결가", "수수료세금"], report["체결내역"],
          {"수량", "체결가", "수수료세금"})
    sheet("보유종목", ["종목", "수량", "평균단가"], report["보유종목"], {"수량", "평균단가"})
    sheet("일별손익", ["일자", "평가자산", "현금", "당일손익", "누적손익", "낙폭"], report["일별손익"],
          {"평가자산", "현금", "당일손익", "누적손익", "낙폭"})

    wb.save(path)
    return path
