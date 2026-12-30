# backtest — 전략 백테스트 엔진 · 과최적화 점검

실제 한국 ETF 과거 가격으로 돌리는 롱온리 단일종목 백테스트 엔진과 과최적화 점검 도구입니다.
전체 소개·결과·고지는 [저장소 루트 README](../README.md)를 참고하세요.

## 데이터
- 종목: KODEX 200 (069500) — 코스피200 추종 ETF
- 소스 우선순위: FinanceDataReader → pykrx → yfinance (실행 시 수집, `data/`에 CSV 캐시)
- 수정주가(배당·분할 반영) 일봉 OHLCV. 어떤 소스에서도 못 받으면 합성 데이터를 만들지 않고 중단합니다.

## 비용·체결 가정
- 수수료 0.015%/편도, 슬리피지 0.10%/편도
- 매도세 0% — 상장 ETF는 증권거래세 면제. 개별 주식은 0.15%(2025)로 파라미터화
- 익일 시가 체결(next-bar-open): 종가에 판단 → 다음 날 시가 체결. 룩어헤드 없음

## 구성
| 파일 | 설명 |
|---|---|
| `data_loader.py` | 데이터 수집·CSV 캐시 (소스 3종 폴백) |
| `engine.py` | 롱온리 단일종목 엔진 + 지표(CAGR/MDD/Sharpe/승률/손익비 등) |
| `strategies.py` | 이동평균 교차 / 변동성 돌파 / RSI 평균회귀 |
| `report.py` | openpyxl 엑셀 리포트(요약·연도별·거래내역) |
| `run_part1.py` | 전략 2종 + 벤치마크 실행 → JSON/CSV/엑셀/로그 |
| `run_part2.py` | 그리드 스윕 · IS/OOS · 워크포워드 → JSON |

> 변동성 돌파(`volatility_breakout`)도 구현돼 있으나, 장중 돌파 진입을 익일 시가 체결 모델로는
> 공정하게 재현하기 어려워(한 바 지연으로 불리) `run_part1.py`의 대표 전략에서는 제외했습니다.

## 실행
```bash
# 루트에서 가상환경·의존성 설치 후:
cd backtest
python run_part1.py      # output/results_part1.json, trades_part1.csv, backtest_report.xlsx, run_part1.log
python run_part2.py      # output/results_part2.json, walkforward_equity.csv, run_part2.log
```
데이터를 새로 받으려면 `data_loader.load(code, refresh=True)`.

## 테스트
```bash
pytest backtest/tests     # 엔진 불변식(익일 시가 체결·비용 모델), 네트워크 불필요
```
