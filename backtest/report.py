"""Write a formatted Excel report from real backtest results (openpyxl)."""
from __future__ import annotations

from pathlib import Path

from engine import Result
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

NAVY = "0E2238"
TEAL = "1F9D8F"
HEAD = PatternFill("solid", fgColor=NAVY)
SUBHEAD = PatternFill("solid", fgColor="17314D")
GREY = PatternFill("solid", fgColor="EEF2F6")
WHITE_BOLD = Font(bold=True, color="FFFFFF", size=11)
TITLE_FONT = Font(bold=True, color="FFFFFF", size=16)
BOLD = Font(bold=True)
THIN = Side(style="thin", color="D9E0E7")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
CENTER = Alignment(horizontal="center", vertical="center")
RIGHT = Alignment(horizontal="right")

PCT = '0.00%'
WON = '#,##0'


def _safe_title(name: str) -> str:
    """Excel forbids \\ / ? * [ ] : in sheet names (max 31 chars)."""
    for ch in '\\/?*[]:':
        name = name.replace(ch, "-")
    return name[:31]


def _autosize(ws, widths: dict[int, int]):
    for col, w in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = w


def _metric_rows(m: dict) -> list[tuple[str, object, str]]:
    return [
        ("기간", f"{m['start']} ~ {m['end']} ({m['years']}년)", "text"),
        ("최종 평가금액", m["final_equity"], WON),
        ("누적 수익률", m["total_return"], PCT),
        ("연평균 수익률 (CAGR)", m["cagr"], PCT),
        ("최대 낙폭 (MDD)", m["mdd"], PCT),
        ("샤프 지수", round(m["sharpe"], 3), "num"),
        ("연변동성", m["volatility"], PCT),
        ("거래 횟수", m["num_trades"], "int"),
        ("승률", m["win_rate"], PCT),
        ("손익비 (Profit Factor)", round(m["profit_factor"], 3) if m["profit_factor"] else "-", "num"),
        ("평균 보유일", round(m["avg_holding_days"], 1) if m["avg_holding_days"] else "-", "num"),
        ("총 거래비용", m["total_cost"], WON),
    ]


def build(path: Path, instrument: str, results: list[Result], bench: Result,
          yearly: dict, costs) -> None:
    wb = Workbook()

    # ---- Summary sheet ----
    ws = wb.active
    ws.title = "요약"
    ws.sheet_view.showGridLines = False
    ws.merge_cells("A1:F1")
    c = ws["A1"]
    c.value = f"전략 백테스트 리포트 · {instrument}"
    c.fill = HEAD
    c.font = TITLE_FONT
    c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 34
    ws.merge_cells("A2:F2")
    sub = ws["A2"]
    sub.value = (f"수수료 {costs.commission*100:.3f}% · 매도세 {costs.sell_tax*100:.3f}% · "
                 f"슬리피지 {costs.slippage*100:.2f}% · 익일 시가 체결 · 과거 데이터 검증 결과")
    sub.font = Font(italic=True, color="5A6A7A")

    # column headers: metric + each strategy + benchmark
    cols = [r.name for r in results] + [bench.name]
    ws.cell(4, 1, "지표").fill = GREY
    ws.cell(4, 1).font = BOLD
    ws.cell(4, 1).border = BORDER
    for j, name in enumerate(cols, start=2):
        cell = ws.cell(4, j, name)
        cell.fill = SUBHEAD
        cell.font = WHITE_BOLD
        cell.alignment = CENTER
        cell.border = BORDER

    labels = [r[0] for r in _metric_rows(results[0].metrics)]
    all_rows = [_metric_rows(r.metrics) for r in results] + [_metric_rows(bench.metrics)]
    for i, label in enumerate(labels, start=5):
        lc = ws.cell(i, 1, label)
        lc.font = BOLD
        lc.fill = GREY
        lc.border = BORDER
        for j, rows in enumerate(all_rows, start=2):
            _, val, fmt = rows[i - 5]
            cell = ws.cell(i, j, val)
            cell.border = BORDER
            cell.alignment = RIGHT if fmt != "text" else Alignment(horizontal="left")
            if fmt in (PCT, WON):
                cell.number_format = fmt
    _autosize(ws, {1: 22, 2: 18, 3: 18, 4: 18})
    ws.freeze_panes = "B5"

    # ---- Yearly returns sheet ----
    yw = wb.create_sheet("연도별 수익률")
    yw.sheet_view.showGridLines = False
    headers = ["연도"] + cols
    for j, h in enumerate(headers, start=1):
        cell = yw.cell(1, j, h)
        cell.fill = HEAD if j == 1 else SUBHEAD
        cell.font = WHITE_BOLD
        cell.alignment = CENTER
        cell.border = BORDER
    years_sorted = sorted(yearly[cols[0]].keys())
    for i, year in enumerate(years_sorted, start=2):
        yw.cell(i, 1, year).font = BOLD
        yw.cell(i, 1).border = BORDER
        for j, name in enumerate(cols, start=2):
            v = yearly[name].get(year)
            cell = yw.cell(i, j, v)
            cell.number_format = PCT
            cell.border = BORDER
            cell.alignment = RIGHT
            if v is not None and v < 0:
                cell.font = Font(color="C2410C")
    _autosize(yw, {1: 10, 2: 18, 3: 18, 4: 18})
    yw.freeze_panes = "B2"

    # ---- Trade list sheets (one per strategy) ----
    for r in results:
        tw = wb.create_sheet(_safe_title(f"거래내역·{r.name}"))
        tw.sheet_view.showGridLines = False
        th = ["#", "진입일", "청산일", "진입가", "청산가", "수량", "손익(원)", "수익률", "보유일", "비용(원)"]
        for j, h in enumerate(th, start=1):
            cell = tw.cell(1, j, h)
            cell.fill = SUBHEAD
            cell.font = WHITE_BOLD
            cell.alignment = CENTER
            cell.border = BORDER
        for i, t in enumerate(r.trades, start=2):
            vals = [i - 1, t.entry_date.strftime("%Y-%m-%d"), t.exit_date.strftime("%Y-%m-%d"),
                    round(t.entry_price), round(t.exit_price), t.shares, round(t.pnl),
                    t.ret, t.holding_days, round(t.cost)]
            for j, v in enumerate(vals, start=1):
                cell = tw.cell(i, j, v)
                cell.border = BORDER
                if j in (4, 5, 6, 7, 10):
                    cell.number_format = WON
                    cell.alignment = RIGHT
                if j == 8:
                    cell.number_format = PCT
                    cell.alignment = RIGHT
                    if t.ret < 0:
                        cell.font = Font(color="C2410C")
                    elif t.ret > 0:
                        cell.font = Font(color="0F766E")
        _autosize(tw, {1: 5, 2: 12, 3: 12, 4: 11, 5: 11, 6: 9, 7: 14, 8: 10, 9: 8, 10: 11})
        tw.freeze_panes = "A2"

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
