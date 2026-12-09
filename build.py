"""RS 대시보드 빌드 스크립트.

한국(코스피·코스닥 전 종목), S&P500 구성종목, 미국 주요 ETF의 주가를 받아
기간별 수익률과 시장 지수 대비 상대강도(RS)를 계산하고 dashboard.html을 만든다.

  한국 종목 목록·시총 : 네이버 증권
  한국 주가(수정주가) : FinanceDataReader (네이버)
  미국 주가·지수     : yfinance (Yahoo Finance)
  미국 한글명·시총    : 네이버 증권 (없으면 영문명)
  S&P500 구성종목    : FinanceDataReader (위키백과)

실행: .venv/bin/python build.py
"""
from __future__ import annotations

import csv
import json
import logging
import math
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

import FinanceDataReader as fdr
import pandas as pd
import requests
import yfinance as yf

ROOT = Path(__file__).resolve().parent
OUT_HTML = ROOT / "dashboard.html"
OUT_JSON = ROOT / "data" / "rs_data.json"
CHART_DIR = ROOT / "chart"
TEMPLATE = ROOT / "template.html"
UA = {"User-Agent": "Mozilla/5.0"}

# 수익률 기간(거래일 수)
PERIODS = {"d1": 1, "w1": 5, "m1": 21, "m3": 63, "m6": 126, "m12": 252}
HIST_START = (date.today() - timedelta(days=430)).isoformat()  # 252거래일 + 여유
SPARK_N = 63  # 3개월 스파크라인 점 수
CHART_N = 126  # 큰 차트: 6개월 일봉
INDEX = {"KOSPI": "^KS11", "KOSDAQ": "^KQ11", "SPX": "^GSPC"}
# 구성종목 목록에 점 없이 들어오는 클래스 주식
CLASS_SHARES = {"BRKB": "BRK.B", "BFB": "BF.B"}

log = logging.getLogger("rs")


# ---------------------------------------------------------------- 종목 목록
def naver_pages(url_fmt: str, total_key="totalCount", page_size=100) -> list[dict]:
    out, page = [], 1
    while True:
        r = requests.get(url_fmt.format(page=page, size=page_size), headers=UA, timeout=20)
        r.raise_for_status()
        j = r.json()
        stocks = j.get("stocks") or []
        out.extend(stocks)
        total = int(j.get(total_key) or 0)
        if not stocks or page * page_size >= total:
            return out
        page += 1
        time.sleep(0.1)


def to_num(s) -> float | None:
    try:
        return float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None


def kr_universe() -> list[dict]:
    rows = []
    for mkt in ("KOSPI", "KOSDAQ"):
        items = naver_pages(
            f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page={{page}}&pageSize={{size}}"
        )
        for s in items:
            code, name = s.get("itemCode", ""), s.get("stockName", "")
            if s.get("stockEndType") != "stock":
                continue  # ETF·ETN 제외
            if not code.endswith("0") or "스팩" in name:
                continue  # 우선주·스팩 제외
            rows.append({"c": code, "n": name, "m": mkt, "cap": to_num(s.get("marketValue"))})  # 억원
    # 장중에는 페이지를 넘기는 사이 시총 순위가 바뀌어 같은 종목이 두 번 올 수 있다
    rows = list({r["c"]: r for r in rows}.values())
    log.info("한국 종목 %d개", len(rows))
    return rows


def naver_us_names() -> dict[str, tuple[str, float | None]]:
    """심볼 → (한글명, 시총[USD])."""
    out = {}
    for ex in ("NASDAQ", "NYSE", "AMEX"):
        try:
            items = naver_pages(
                f"https://api.stock.naver.com/stock/exchange/{ex}/marketValue?page={{page}}&pageSize={{size}}"
            )
        except Exception as e:  # 이름은 없어도 동작
            log.warning("네이버 %s 목록 실패: %s", ex, e)
            continue
        for s in items:
            sym = (s.get("symbolCode") or "").upper()
            if not sym:
                continue
            cap = to_num(s.get("marketValue"))
            out[sym] = (s.get("stockName") or "", cap * 1000 if cap else None)  # 천 USD → USD
    log.info("네이버 미국 종목명 %d개", len(out))
    return out


def us_universe() -> list[dict]:
    names = naver_us_names()
    sp = fdr.StockListing("S&P500")
    rows = []
    for sym, eng in zip(sp["Symbol"], sp["Name"]):
        sym = str(sym).upper()
        sym = CLASS_SHARES.get(sym, sym)
        kname, cap = names.get(sym) or names.get(sym.replace(".", "-")) or names.get(sym.replace(".", "")) or ("", None)
        rows.append({"c": sym, "n": kname or eng, "m": "S&P500", "cap": cap, "y": sym.replace(".", "-")})
    with open(ROOT / "us_etfs.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            sym = r["ticker"].strip().upper()
            _, cap = names.get(sym, ("", None))
            rows.append({"c": sym, "n": r["name"].strip(), "m": "US ETF", "cap": cap, "y": sym})
    log.info("미국 종목 %d개 (S&P500 %d + ETF %d)", len(rows), len(sp), len(rows) - len(sp))
    return rows


# ---------------------------------------------------------------- 주가
def kr_prices(codes: list[str]) -> dict[str, pd.DataFrame]:
    def one(code):
        for attempt in range(3):
            try:
                d = fdr.DataReader(code, HIST_START)
                if len(d):
                    return code, ohlc(d)
                return code, None
            except Exception:
                time.sleep(1 + attempt)
        return code, None

    out = {}
    with ThreadPoolExecutor(8) as ex:
        for i, (code, s) in enumerate(ex.map(one, codes), 1):
            if s is not None:
                out[code] = s
            if i % 500 == 0:
                log.info("  한국 주가 %d/%d", i, len(codes))
    log.info("한국 주가 %d/%d 종목 수신", len(out), len(codes))
    return out


def ohlc(d: pd.DataFrame) -> pd.DataFrame:
    """Open/High/Low/Close만 남기고, 종가 없는 날을 빼고, 0·빈 값은 종가로 채운다."""
    d = d[["Open", "High", "Low", "Close"]].astype(float)
    d = d[d["Close"] > 0]
    for k in ("Open", "High", "Low"):
        d[k] = d[k].where(d[k] > 0, d["Close"])
    return d


def yahoo_prices(tickers: list[str]) -> dict[str, pd.DataFrame]:
    out = {}
    for i in range(0, len(tickers), 200):
        chunk = tickers[i : i + 200]
        df = yf.download(chunk, start=HIST_START, auto_adjust=True, progress=False, threads=True)
        for t in chunk:
            try:
                sub = df.xs(t, level=1, axis=1) if isinstance(df.columns, pd.MultiIndex) else df
            except KeyError:
                continue
            sub = ohlc(sub.dropna(subset=["Close"]))
            if len(sub):
                out[t] = sub
    log.info("Yahoo 주가 %d/%d 종목 수신", len(out), len(tickers))
    return out


# ---------------------------------------------------------------- 계산
def returns(s: pd.Series) -> dict[str, float | None]:
    last = s.iloc[-1]
    out = {}
    for k, n in PERIODS.items():
        out[k] = round((last / s.iloc[-1 - n] - 1) * 100, 2) if len(s) > n and s.iloc[-1 - n] > 0 else None
    return out


def metrics(s: pd.Series) -> dict:
    s = s[s > 0]
    r = returns(s)
    if len(s) >= 200:
        ma = s.iloc[-200:].mean()
        r["ma"] = 1 if s.iloc[-1] > ma else 0
        r["gap"] = round((s.iloc[-1] / ma - 1) * 100, 1)
    else:
        r["ma"], r["gap"] = None, None
    tail = s.iloc[-SPARK_N:]
    lo, hi = tail.min(), tail.max()
    r["sp"] = [round((v - lo) / (hi - lo) * 99) if hi > lo else 50 for v in tail]
    return r


def chart_json(d: pd.DataFrame, market: str) -> dict:
    """큰 차트용 최근 CHART_N거래일 일봉. 날짜는 YYMMDD 정수."""
    d = d.iloc[-CHART_N:]
    nd = 0 if market in ("KOSPI", "KOSDAQ") else 2
    r = lambda col: [round(float(v), nd) if nd else int(round(v)) for v in d[col]]
    return {"d": [int(x.strftime("%y%m%d")) for x in d.index], "o": r("Open"), "h": r("High"), "l": r("Low"), "c": r("Close")}


def fmt_cap(cap: float | None, market: str) -> str:
    if not cap:
        return ""
    if market in ("KOSPI", "KOSDAQ"):  # 억원
        if cap >= 10000:
            jo = cap / 10000
            return f"{jo:,.1f}조" if jo < 10 else f"{jo:,.0f}조"
        return f"{cap:,.0f}억"
    b = cap / 1e9
    return f"$ {b:,.1f} B" if b < 10 else f"$ {b:,.0f} B"


def build() -> dict:
    t0 = time.time()
    kr = kr_universe()
    us = us_universe()

    idx = yahoo_prices(list(INDEX.values()))
    if len(idx) < 3:
        raise RuntimeError("지수 데이터를 받지 못했습니다")
    bm = {k: returns(idx[v]["Close"]) for k, v in INDEX.items()}
    last_kr = idx["^KS11"].index[-1]
    last_us = idx["^GSPC"].index[-1]

    krp = kr_prices([r["c"] for r in kr])
    usp = yahoo_prices([r["y"] for r in us])
    if len(krp) < len(kr) * 0.8 or len(usp) < len(us) * 0.8:
        raise RuntimeError(f"주가 수신이 너무 적습니다 (한국 {len(krp)}/{len(kr)}, 미국 {len(usp)}/{len(us)})")

    rows, charts, stale = [], {}, 0
    for r, prices, ref in [(r, krp.get(r["c"]), last_kr) for r in kr] + [(r, usp.get(r["y"]), last_us) for r in us]:
        if prices is None or len(prices) < 22:
            continue
        if (ref - prices.index[-1]).days > 7:  # 거래정지 등
            stale += 1
            continue
        m = metrics(prices["Close"])
        charts[r["c"]] = chart_json(prices, r["m"])
        rows.append({"c": r["c"], "n": r["n"], "m": r["m"], "cap": r["cap"] or 0, "capS": fmt_cap(r["cap"], r["m"]), **m})
    log.info("최종 %d개 종목 (오래된 시세 %d개 제외), %.0f초", len(rows), stale, time.time() - t0)

    return charts, {
        "asof": {"kr": last_kr.strftime("%m/%d"), "us": last_us.strftime("%m/%d")},
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "bm": bm,
        "rows": rows,
    }


def write(charts: dict, data: dict) -> None:
    # 종목별 일봉 파일: 새 폴더에 다 쓴 뒤 한 번에 바꿔 끼운다
    tmpdir = CHART_DIR.with_name(CHART_DIR.name + ".tmp")
    shutil.rmtree(tmpdir, ignore_errors=True)
    tmpdir.mkdir()
    for code, c in charts.items():
        (tmpdir / f"{code}.json").write_text(json.dumps(c, separators=(",", ":")), encoding="utf-8")
    shutil.rmtree(CHART_DIR, ignore_errors=True)
    tmpdir.rename(CHART_DIR)
    log.info("일봉 파일 %d개: %s", len(charts), CHART_DIR)
    OUT_JSON.parent.mkdir(exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    tmp = OUT_JSON.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(OUT_JSON)
    html = TEMPLATE.read_text(encoding="utf-8").replace("/*__DATA__*/null", payload.replace("</", "<\\/"))
    tmp = OUT_HTML.with_suffix(".tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(OUT_HTML)
    log.info("저장: %s", OUT_HTML)


def clean(o):
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [clean(v) for v in o]
    return o


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    try:
        charts, data = build()
        write(charts, clean(data))
    except Exception:
        log.exception("빌드 실패 — 기존 dashboard.html은 그대로 둡니다")
        sys.exit(1)
