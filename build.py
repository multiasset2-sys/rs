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

import base64
from fractions import Fraction
import csv
import gzip
import hashlib
import os
import json
import logging
import math
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

import FinanceDataReader as fdr
import numpy as np
import pandas as pd
import requests
import yfinance as yf

ROOT = Path(__file__).resolve().parent
OUT_HTML = ROOT / "dashboard.html"
OUT_JSON = ROOT / "data" / "rs_data.json"
CHART_DIR = ROOT / "chart"
IND_DIR = ROOT / "ind"
TG_DIR = ROOT / "tg"
ST_DIR = ROOT / "st"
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
# 네이버 목록에 아직 남아 있어도 대시보드에서 뺄 한국 종목 (코드: 사유)
KR_EXCLUDE = {
    "041590": "플래스크: 2026-05-19 코스닥시장위원회 상장폐지 결정, 정리매매 개시. 2026-05-20 효력정지 가처분 신청으로 정리매매 보류",
    "412540": "제일엠앤에스: 2026-09-17 기업심사위원회 상장폐지 의결, 정리매매 개시. 2026-09-18 가처분 신청으로 정리매매 보류된 채 거래",
    "012340": "뉴인텍: 주가 1,000원 미달(동전주) 기준으로 상장폐지 결정, 2026-10-22 거래정지. 2026-10-23 가처분 신청으로 정",
    "182400": "엔케이젠바이오텍코리아: 2026-01-06 코스닥시장위원회 상장폐지 결정, 정리매매 개시. 2026-01-07 가처분 신청으로 정리매매 보류된 채 거",
    "245620": "EDGC: 2025-11-19 기업심사위원회 상장폐지 의결, 정리매매 개시. 2025-11-20 가처분 신청으로 정리매매 보류된 채 거래",
    "016790": "현대사료: 2026-06-11 코스닥시장위원회 상장폐지 결정, 정리매매 개시. 2026-06-12 가처분 신청으로 정리매매 보류된 채 거",
    "291810": "핀텔: 시가총액 미달로 2026-09-30 상장폐지 사유가 발생해 거래정지. 2026-10-01 가처분 신청으로 정리매매 보류",
    "019490": "엑시큐어하이트론: 상장적격성 실질심사 후 이의신청을 거쳐 2026-03-18 상장공시위원회가 상장폐지 결정. 이후 거래정지가 이어지고 있음(가처",
    "069460": "대호에이엘: 이의신청을 거쳐 2026-08-04 상장공시위원회가 상장폐지 결정. 이후 거래정지가 이어지고 있음(가처분 진행으로 추정)",
    "080420": "모다이노칩: 2026년 12월 로젠에 흡수합병되어 상장 소멸",
}
# 매주 토요일 universe.py가 거래소(KIND) 상장폐지 목록으로 채운다. 네이버 목록에 남아 있어도 뺀다
WEEKLY = ROOT / "weekly.json"


def kr_delisted() -> dict[str, list]:
    try:
        return json.loads(WEEKLY.read_text(encoding="utf-8")).get("kr_delisted") or {}
    except Exception:
        return {}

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


# 네이버 업종(WICS 기반) 이름 → 화면 표시명. 없으면 원래 이름을 그대로 쓴다.
KR_SECTOR_SHORT = {
    "반도체와반도체장비": "반도체", "디스플레이장비및부품": "디스플레이장비", "디스플레이패널": "디스플레이패널",
    "전자장비와기기": "전자부품", "핸드셋": "휴대폰부품", "컴퓨터와주변기기": "컴퓨터·주변기기", "통신장비": "통신장비",
    "전자제품": "전자제품", "사무용전자제품": "사무기기", "가정용기기와용품": "가전",
    "전기제품": "2차전지·전기제품", "전기장비": "전력기기·전선",
    "제약": "제약", "생물공학": "바이오", "생명과학도구및서비스": "바이오서비스·장비", "건강관리장비와용품": "의료기기",
    "건강관리업체및서비스": "헬스케어서비스", "건강관리기술": "의료IT",
    "IT서비스": "IT서비스", "소프트웨어": "소프트웨어", "양방향미디어와서비스": "인터넷플랫폼", "게임엔터테인먼트": "게임",
    "방송과엔터테인먼트": "방송·엔터", "광고": "광고", "출판": "출판", "교육서비스": "교육",
    "자동차": "자동차", "자동차부품": "자동차부품", "조선": "조선", "우주항공과국방": "방산·우주", "기계": "기계",
    "건설": "건설", "건축자재": "건축자재", "건축제품": "건축제품", "에너지장비및서비스": "에너지장비",
    "화학": "화학", "철강": "철강", "비철금속": "비철금속", "석유와가스": "정유·가스", "포장재": "포장재", "종이와목재": "제지·목재",
    "전기유틸리티": "전력", "가스유틸리티": "가스", "복합유틸리티": "유틸리티",
    "은행": "은행", "증권": "증권", "손해보험": "손해보험", "생명보험": "생명보험", "카드": "카드",
    "창업투자": "창투사", "기타금융": "기타금융", "부동산": "부동산", "복합기업": "지주사",
    "화장품": "화장품", "식품": "음식료", "음료": "음료", "담배": "담배", "섬유,의류,신발,호화품": "의류·패션",
    "호텔,레스토랑,레저": "호텔·레저", "레저용장비와제품": "레저용품", "가정용품": "생활용품", "가구": "가구", "문구류": "문구",
    "백화점과일반상점": "백화점·유통", "식품과기본식료품소매": "식품유통", "인터넷과카탈로그소매": "이커머스",
    "전문소매": "전문소매", "판매업체": "도매", "무역회사와판매업체": "상사",
    "항공사": "항공", "해운사": "해운", "항공화물운송과물류": "물류", "도로와철도운송": "육상운송", "운송인프라": "운송인프라",
    "무선통신서비스": "통신", "다각화된통신서비스": "통신", "상업서비스와공급품": "상업서비스", "다각화된소비자서비스": "소비자서비스",
}


# 네이버 미국 업종 중 긴 이름 → 화면 표시명
US_SECTOR_SHORT = {
    "의료 장비, 물품 및 유통": "의료기기·유통", "첨단 의료 장비 및 기술": "의료기기", "전화 및 소형 장치": "스마트폰·기기",
    "오일, 가스 탐사 및 생산": "원유·가스 개발", "금융, 상품 시장 운영 및 서비스 제공": "거래소·금융데이터",
    "호텔, 모텔 및 크루즈 라인": "호텔·크루즈", "투자 관리 및 펀드 운영": "자산운용", "투자 은행 및 중개 서비스": "투자은행·증권",
    "IT 서비스 및 컨설팅": "IT서비스", "항공우주 및 방위": "방산·우주", "산업용 기계 및 장비": "산업기계",
    "전기 부품 및 장비": "전기장비", "반도체 장비 및 테스트": "반도체장비", "전력 유틸리티": "전력",
    "Multi-Sector Holdings": "복합지주",
}


def kr_sectors() -> dict[str, str]:
    """종목코드 → 네이버 업종명."""
    groups = requests.get("https://m.stock.naver.com/api/stocks/industry?page=1&pageSize=100", headers=UA, timeout=20).json()["groups"]

    def members(g):
        try:
            items = naver_pages(f"https://m.stock.naver.com/api/stocks/industry/{g['no']}?page={{page}}&pageSize={{size}}")
        except Exception as e:
            log.warning("업종 %s 실패: %s", g["name"], e)
            return []
        return [(s["itemCode"], g["name"]) for s in items]

    with ThreadPoolExecutor(8) as ex:
        out = dict(x for part in ex.map(members, groups) for x in part)
    log.info("한국 업종 %d개 그룹, %d종목", len(groups), len(out))
    return out


def kr_universe() -> list[dict]:
    sectors = kr_sectors()
    gone = kr_delisted()
    rows = []
    for mkt in ("KOSPI", "KOSDAQ"):
        items = naver_pages(
            f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page={{page}}&pageSize={{size}}"
        )
        for s in items:
            code, name = s.get("itemCode", ""), s.get("stockName", "")
            if s.get("stockEndType") != "stock":
                continue  # ETF·ETN 제외
            if not code.endswith("0") or "스팩" in name or "X클래스" in name:
                continue  # 우선주·스팩·펀드형 클래스 제외
            if code in KR_EXCLUDE or code in gone:
                continue  # 합병·상장폐지 등으로 뺀 종목
            full = sectors.get(code, "기타")
            rows.append({"c": code, "n": name, "m": mkt, "cap": to_num(s.get("marketValue")),  # 억원
                         "s": KR_SECTOR_SHORT.get(full, full), "sf": full, "nv": code})
    # 장중에는 페이지를 넘기는 사이 시총 순위가 바뀌어 같은 종목이 두 번 올 수 있다
    rows = list({r["c"]: r for r in rows}.values())
    log.info("한국 종목 %d개", len(rows))
    return rows


def naver_us_names() -> dict[str, tuple[str, float | None, str]]:
    """심볼 → (한글명, 시총[USD], 네이버 reutersCode)."""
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
            out[sym] = (s.get("stockName") or "", cap * 1000 if cap else None, s.get("reutersCode") or sym)  # 천 USD → USD
    log.info("네이버 미국 종목명 %d개", len(out))
    return out


def naver_us_basic(candidates: list[str]) -> dict | None:
    """네이버 해외주식 기본정보. 후보 코드(NVDA.O, SPY 등)를 차례로 시도한다."""
    for code in candidates:
        try:
            r = requests.get(f"https://api.stock.naver.com/stock/{code}/basic", headers=UA, timeout=15)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
    return None


def us_universe() -> list[dict]:
    names = naver_us_names()
    # 위키백과가 자동 요청을 막을 때(429 등)가 있어, 실패하면 저장소에 둔 예비 목록(sp500.csv)을 쓴다
    try:
        sp = fdr.StockListing("S&P500")
        if len(sp) < 450:
            raise ValueError(f"S&P500 목록이 {len(sp)}개뿐")
    except Exception as e:
        import pandas as pd
        sp = pd.read_csv(ROOT / "sp500.csv", dtype=str).fillna("")
        log.warning("S&P500 목록을 받지 못해 예비 목록(sp500.csv, %d개)을 씁니다: %s", len(sp), str(e)[:120])
    rows = []
    for sym, eng, ind in zip(sp["Symbol"], sp["Name"], sp["Industry"]):
        sym = str(sym).upper()
        sym = CLASS_SHARES.get(sym, sym)
        kname, cap, rc = names.get(sym) or names.get(sym.replace(".", "-")) or names.get(sym.replace(".", "")) or ("", None, "")
        rows.append({"c": sym, "n": kname or eng, "m": "S&P500", "cap": cap, "y": sym.replace(".", "-"),
                     "rc": rc, "gics": str(ind or "")})
    with open(ROOT / "us_etfs.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            sym = r["ticker"].strip().upper()
            _, cap, rc = names.get(sym, ("", None, ""))
            theme = r["theme"].strip()
            rows.append({"c": sym, "n": r["name"].strip(), "m": "US ETF", "cap": cap, "y": sym, "rc": rc,
                         "s": theme, "sf": theme})

    # 네이버 업종(한글)과 종목 페이지 주소
    def meta(r):
        cands = [c for c in dict.fromkeys([r["rc"], r["c"], r["c"] + ".O", r["c"] + ".K", r["c"].replace(".", "")]) if c]
        return naver_us_basic(cands)

    with ThreadPoolExecutor(8) as ex:
        infos = list(ex.map(meta, rows))
    got = 0
    for r, info in zip(rows, infos):
        if info:
            got += 1
            kind = "etf" if info.get("stockEndType") == "etf" else "stock"
            r["nv"] = f"{kind}/{info.get('reutersCode') or r['c']}"
            if r["m"] == "S&P500":
                kor = ((info.get("industryCodeType") or {}).get("industryGroupKor") or "").strip()
                r["sf"] = kor or r["gics"]
                r["s"] = US_SECTOR_SHORT.get(r["sf"], r["sf"])
        else:
            r["nv"] = ""
            r.setdefault("sf", r.get("gics", ""))
            r.setdefault("s", US_SECTOR_SHORT.get(r["sf"], r["sf"]))
        r.pop("rc", None)
        r.pop("gics", None)
    log.info("미국 종목 %d개 (S&P500 %d + ETF %d), 네이버 정보 %d개", len(rows), len(sp), len(rows) - len(sp), got)
    return rows


# ---------------------------------------------------------------- 주가
def kr_prices(codes: list[str]) -> dict[str, pd.DataFrame]:
    def one(code):
        for attempt in range(3):
            try:
                d = naver_daily(code)
                if len(d):
                    return code, ohlc(d)
                return code, None
            except Exception:
                time.sleep(1 + attempt)
        return code, None

    out = {}
    with ThreadPoolExecutor(10) as ex:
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


def kr_adjust(kr: list[dict], krp: dict[str, pd.DataFrame]) -> None:
    """액면분할·병합·무상증자·감자를 네이버가 아직 반영하지 않은 경우를 찾아 수정주가로 고친다.
    가격은 네이버 값을 그대로 쓰고, 가격제한폭을 넘는 불가능한 하루 등락이 있을 때만 Yahoo 수정주가와 비교해 이전 가격을 고친다."""
    # 하루 등락이 가격제한폭을 넘은 날이 있는 종목만 Yahoo와 비교한다(요청 수를 줄여 Yahoo 차단을 피함)
    sus = {c for c, d in krp.items() if d is not None and len(d) > 1 and (d["Close"].pct_change().abs() > 0.305).any()}
    tick = {r["c"]: r["c"] + (".KS" if r["m"] == "KOSPI" else ".KQ") for r in kr if r["c"] in sus}
    if not tick:
        return
    log.info("가격제한폭을 넘는 하루 등락이 있는 한국 종목 %d개를 Yahoo 수정주가와 비교", len(tick))
    try:
        yp = yahoo_prices(list(tick.values()))
    except Exception as e:
        log.warning("수정주가 비교용 Yahoo 시세를 받지 못해 거래정지 뒤 시가로만 맞춥니다: %s", e)
        yp = {}
    fixed, odd = [], []

    def halted(d, dt):
        """그 전날이 거래정지(시가·고가·저가가 비어 종가로 채워져 하루 내내 같은 값)였는지"""
        i = d.index.get_loc(dt)
        return i >= 1 and float(d["High"].iloc[i - 1]) == float(d["Low"].iloc[i - 1])

    def nice_of(jump):
        nice = float(Fraction(1 / jump).limit_denominator(20))
        return 1 / nice if nice > 0 and abs(nice * jump - 1) < 0.02 else jump

    def apply(c, d, events):
        f = pd.Series(1.0, index=d.index)
        for dt, sv in events:
            f[f.index < dt] /= sv          # 이전 가격 × (이전 비율 ÷ 이후 비율)
        for col in ("Open", "High", "Low", "Close"):
            d[col] = d[col] * f
        fixed.append(f"{c}({', '.join(dt.strftime('%m/%d') + f' ×{1/sv:.3g}' for dt, sv in events)})")

    def fix_glitch(c, d, yc, dt):
        """네이버 일봉에 하루 종가가 잘못 찍혀 생긴 30% 넘는 등락(권리 변동 아님)을 Yahoo 종가로 고친다.
        그날과 전날 중 네이버와 Yahoo가 3% 넘게 다른 날만 바꾸고, 고친 뒤 등락이 가격제한폭 안일 때만 남긴다."""
        i = d.index.get_loc(dt)
        if i < 2:                          # 상장 첫날·둘째 날은 원래 크게 움직일 수 있다
            return False
        days = [x for x in d.index[i - 1:i + 1] if x in yc.index and yc[x] > 0 and abs(d.at[x, "Close"] / yc[x] - 1) > 0.03]
        if not days:
            return False
        old = {x: d.loc[x].copy() for x in days}
        for x in days:
            v = float(yc[x])
            d.at[x, "Close"] = v
            d.at[x, "High"] = max(float(d.at[x, "High"]), v)
            d.at[x, "Low"] = min(float(d.at[x, "Low"]), v)
        if abs(d["Close"].iloc[i] / d["Close"].iloc[i - 1] - 1) > 0.32:
            for x, row in old.items():
                d.loc[x] = row
            return False
        fixed.append(f"{c}({'·'.join(f'{x:%m/%d}' for x in days)} 종가)")
        return True

    def by_open(c, d):
        """Yahoo 값이 없을 때: 거래정지 뒤 재개일의 시가를 기준가로 보고 이전 가격을 맞춘다(감자·병합 재상장)"""
        rr = d["Close"].pct_change()
        ev = []
        for dt, r in rr[rr.abs() > 0.305].items():
            if not halted(d, dt):
                continue
            i = d.index.get_loc(dt)
            m = float(d["Open"].iloc[i]) / float(d["Close"].iloc[i - 1])
            if m > 0 and abs(m - 1) > 0.15:
                ev.append((dt, nice_of(1 / m)))
        if ev:
            apply(c, d, ev)

    for c, t in tick.items():
        y, d = yp.get(t), krp[c]
        if d is None or len(d) < 2:
            continue
        if y is None or len(y) < 30:
            by_open(c, d)
            continue
        yc = y["Close"].copy()
        yc.index = (yc.index.tz_localize(None) if yc.index.tz is not None else yc.index).normalize()
        yc = yc[~yc.index.duplicated(keep="last")]
        nc = d["Close"]
        common = nc.index.intersection(yc.index)
        if len(common) < 30:
            continue
        ratio = (yc[common] / nc[common]).replace([np.inf, -np.inf], np.nan).dropna()
        ratio = ratio[ratio > 0]
        # 네이버는 보통 수정주가를 반영해 두지만, 권리 변동 당일 등 아직 안 고친 때가 있다.
        # 그런 날은 하루 등락이 가격제한폭(±30%)을 넘어 정상 거래로는 나올 수 없는 값이 된다.
        # 그런 날만 골라, Yahoo가 그날 정상 범위로 움직였으면 Yahoo÷네이버 비율의 변화만큼 이전 가격을 고친다.
        # (Yahoo 한국 종가는 날마다 몇 % 흔들리므로 앞뒤 5거래일 중간값끼리 비교한다)
        lr = np.log(ratio.to_numpy())
        pos = {dt: i for i, dt in enumerate(ratio.index)}
        rr = nc.pct_change()
        events = []
        for dt, r in rr[rr.abs() > 0.305].items():
            i = pos.get(dt)
            if i is None or i < 1:
                continue
            jump = float(np.exp(np.median(lr[i:i + 5]) - np.median(lr[max(0, i - 5):i])))
            adj = (1 + r) * jump - 1          # 고친 뒤 그날 등락
            # 보통은 고친 뒤 등락이 가격제한폭(±30%) 안이어야 한다. 다만 감자·병합으로 거래정지됐다가 재상장한 날은
            # 시초가를 경매로 정해(기준가의 50~200%) 그날 등락이 30%를 넘을 수 있다(예: 루멘스바이오스 5:1 감자 뒤 +57%)
            lim = (-0.55, 1.05) if halted(d, dt) else (-0.32, 0.32)
            if abs(jump - 1) > 0.15 and lim[0] <= adj <= lim[1]:
                # 병합 4:1, 무증 1:1처럼 딱 떨어지는 비율에 2% 안으로 가까우면 그 값을 쓴다
                events.append((dt, nice_of(jump)))
            elif abs(jump - 1) <= 0.15 and not halted(d, dt) and fix_glitch(c, d, yc, dt):
                pass
            else:
                # 앞에서 고친 날 덕분에 이미 정상이 됐으면 빼고, 31~35%는 기준가 조정(배당락 등)으로 흔하니 그보다 큰 것만 남긴다
                j = d.index.get_loc(dt)
                cur = float(d["Close"].iloc[j] / d["Close"].iloc[j - 1] - 1)
                if abs(cur) > 0.35:
                    odd.append(f"{c}({dt:%m/%d} {cur:+.0%})")
        if events:
            apply(c, d, events)
    log.info("수정주가 반영 %d종목: %s", len(fixed), " ".join(fixed[:40]) + (" …" if len(fixed) > 40 else ""))
    if odd:
        log.info("하루 35%%를 넘게 움직였지만 Yahoo로도 권리 변동·오류가 확인되지 않아 그대로 둔 날(재상장·정리매매·신규상장 등) %d건: %s",
                 len(odd), " ".join(odd[:40]) + (" …" if len(odd) > 40 else ""))


def naver_us_fill(us: list[dict], px: dict[str, pd.DataFrame], days: int = 20) -> None:
    """Yahoo 일봉은 미국 장 마감 뒤 몇 시간 동안 마지막 날 값이 비어 있을 때가 있다.
    최근 며칠은 네이버 해외 일봉으로 비어 있는 날을 채운다(긴 기간은 Yahoo 수정주가 그대로)."""
    end = pd.Timestamp.now(tz="Asia/Seoul").strftime("%Y%m%d") + "2359"
    start = (pd.Timestamp.now() - pd.Timedelta(days=days)).strftime("%Y%m%d") + "0000"

    def one(r):
        code = (r.get("nv") or "").split("/")[-1]
        if not code or r["y"] not in px:
            return r["y"], None
        try:
            js = requests.get(f"https://api.stock.naver.com/chart/foreign/item/{code}/day?startDateTime={start}&endDateTime={end}",
                              headers=UA, timeout=15).json()
            d = pd.DataFrame([[x["openPrice"], x["highPrice"], x["lowPrice"], x["closePrice"]] for x in js if x.get("closePrice")],
                             columns=["Open", "High", "Low", "Close"],
                             index=pd.to_datetime([x["localDate"] for x in js if x.get("closePrice")], format="%Y%m%d"))
            return r["y"], d
        except Exception:
            return r["y"], None

    filled = 0
    with ThreadPoolExecutor(12) as ex:
        for y, d in ex.map(one, us):
            if d is None or not len(d):
                continue
            cur = px[y]
            add = d[d.index > cur.index[-1]]
            if len(add):
                px[y] = ohlc(pd.concat([cur, add.astype(float)]))
                filled += 1
    log.info("네이버로 최근 일봉을 채운 미국 종목 %d개", filled)


def closed_only(df: pd.DataFrame, tz: str, close_hm: tuple[int, int]) -> pd.DataFrame:
    """종가 기준만 쓴다: 그 시장이 아직 마감 전이면 오늘 봉(장중 값)은 뺀다."""
    now = pd.Timestamp.now(tz=tz)
    if (now.hour, now.minute) >= close_hm or df is None or not len(df):
        return df
    idx = df.index.tz_localize(None) if df.index.tz is not None else df.index
    return df[idx.normalize() < pd.Timestamp(now.date())]


US_CLOSE = ("America/New_York", (16, 20))   # 미국 16:00 마감 + 여유
KR_CLOSE = ("Asia/Seoul", (15, 40))          # 한국 15:30 마감 + 여유


NAVER_INDEX = {"^KS11": "KOSPI", "^KQ11": "KOSDAQ"}


def naver_daily(symbol: str, count: int = 320) -> pd.DataFrame:
    """네이버 일봉 (date|open|high|low|close|volume). 장중에는 오늘 봉이 현재가로 들어온다."""
    txt = requests.get(f"https://fchart.stock.naver.com/sise.nhn?symbol={symbol}&timeframe=day&count={count}&requestType=0",
                       headers=UA, timeout=20).text
    rows = [x.split("|") for x in re.findall(r'data="([^"]+)"', txt)]
    d = pd.DataFrame([[float(v) for v in r[1:5]] for r in rows], columns=["Open", "High", "Low", "Close"],
                     index=pd.to_datetime([r[0] for r in rows], format="%Y%m%d"))
    return d[d.index >= pd.Timestamp(HIST_START)]


def naver_index(t: str) -> pd.DataFrame:
    return naver_daily(NAVER_INDEX[t])


def index_prices(tickers: list[str]) -> dict[str, pd.DataFrame]:
    """지수 시세. 코스피·코스닥은 종목 시세와 같은 네이버에서 먼저 받고(장중 현재가 포함), S&P500은 Yahoo에서 받는다.
    실패하면 몇 번 다시 시도하고, 그래도 없으면 다른 출처(Yahoo ↔ 네이버, S&P500은 FDR)로 받는다."""
    def yahoo(t):
        d = yf.Ticker(t).history(start=HIST_START, auto_adjust=True)
        d = ohlc(d.dropna(subset=["Close"])) if len(d) else d
        if len(d) and d.index.tz is not None:
            d.index = d.index.tz_localize(None)
        return d

    def alt(t):
        return yahoo(t) if t in NAVER_INDEX else ohlc(fdr.DataReader("US500", HIST_START).dropna(subset=["Close"]))

    def first(t):
        return ohlc(naver_index(t)) if t in NAVER_INDEX else yahoo(t)

    out: dict[str, pd.DataFrame] = {}
    for attempt in range(4):
        miss = [t for t in tickers if t not in out]
        if not miss:
            break
        if attempt:
            time.sleep(5 * attempt)
            log.info("지수 다시 받기 (%d회차): %s", attempt + 1, ", ".join(miss))
        for t in miss:
            try:
                d = first(t)
                if len(d):
                    out[t] = d
            except Exception as e:
                log.warning("지수 %s 실패: %s", t, e)
    for t in [t for t in tickers if t not in out]:
        try:
            d = alt(t)
            if len(d):
                out[t] = d
                log.info("지수 %s는 대체 경로로 받음", t)
        except Exception as e:
            log.warning("지수 %s 대체 경로도 실패: %s", t, e)
    if len(out) < len(tickers):
        raise RuntimeError("지수 데이터를 받지 못했습니다: " + ", ".join(t for t in tickers if t not in out))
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


# ---------------------------------------------------------------- 업종 지도
# 표의 국면과 같은 기준: 단기 = 1·3개월 RS 점수 평균, 장기 = 6·12개월 RS 점수 평균.
# 점수는 같은 탭 안에서 지수 대비 수익률을 1~99로 매긴 것(화면 계산과 같음). 업종 값은 소속 종목 점수의 평균.
# 최근 1달 움직임을 보려고 20·15·10·5·0 거래일 전 시점마다 같은 계산을 한다.
MAP_LAGS = [20, 15, 10, 5, 0]
MAP_PERIODS = [("m1", 21), ("m3", 63), ("m6", 126), ("m12", 252)]


def _ret_at(c: np.ndarray, lag: int, n: int) -> float | None:
    i, j = len(c) - 1 - lag, len(c) - 1 - lag - n
    return c[i] / c[j] - 1 if j >= 0 and c[j] > 0 else None


def _map_pts(data: list, lags) -> dict[str, dict[int, list]]:
    """업종(테마)별 [장기, 단기] 점수 평균을 lag(며칠 전)마다 계산한다. 반환 {업종: {lag: [장기, 단기]}}"""
    out_pts: dict[str, dict] = {}
    for lag in lags:
        sc = {}
        for k, n in MAP_PERIODS:
            vals = []
            for i, (_, c, b) in enumerate(data):
                r, br = _ret_at(c, lag, n), _ret_at(b, lag, n)
                if r is not None and br is not None:
                    vals.append((((1 + r) / (1 + br)) - 1, i))
            vals.sort()
            m = len(vals)
            sc[k] = {i: (99 if m < 2 else round(1 + 98 * rank / (m - 1))) for rank, (_, i) in enumerate(vals)}

        def avg(a, b):
            return (a + b) / 2 if a is not None and b is not None else (a if a is not None else b)

        acc: dict[str, list] = {}
        for i, (sec, _, _) in enumerate(data):
            if not sec:
                continue
            s_ = avg(sc["m1"].get(i), sc["m3"].get(i))
            l_ = avg(sc["m6"].get(i), sc["m12"].get(i))
            if s_ is not None and l_ is not None:
                acc.setdefault(sec, []).append((l_, s_))
        for sec, v in acc.items():
            out_pts.setdefault(sec, {})[lag] = [round(sum(x for x, _ in v) / len(v), 1), round(sum(y for _, y in v) / len(v), 1)]
    return out_pts


def _map_data(members):
    return [(sec, c[c > 0].to_numpy(float), b.to_numpy(float)) for sec, c, b in members]


def sector_map(members: list[tuple[str, pd.Series, pd.Series]]) -> dict:
    """members: (업종명, 종목 종가, 기준 지수 종가). 반환 {"d": 시점 날짜, "g": {업종: {"n": 종목 수, "p": [[장기, 단기], ...]}}}
    업종명이 빈 종목은 순위 점수 계산에만 쓰고 묶음에는 넣지 않는다(테마 지도: 테마 없는 종목도 같은 시장 순위에 넣는다)."""
    if not members:
        return {}
    data = _map_data(members)
    ref = members[0][2]
    out_pts = _map_pts(data, MAP_LAGS)
    count: dict[str, int] = {}
    for sec, _, _ in data:
        if sec:
            count[sec] = count.get(sec, 0) + 1
    groups = {sec: {"n": count[sec], "p": [pts.get(l) for l in MAP_LAGS]} for sec, pts in out_pts.items() if 0 in pts}
    dates = [ref.index[-1 - l].strftime("%m/%d") if len(ref) > l else "" for l in MAP_LAGS]
    return {"d": dates, "g": groups}


MV_DAYS = 30      # 날마다 다시 계산하는 최근 거래일 수(12개월 점수에 필요한 주가 기간 안). 그보다 오래된 날은 사이트에 쌓인 기록을 쓴다
MV_KEEP = 400     # 쌓아 두는 최대 거래일 수


def weekly_moves(members: list[tuple[str, pd.Series, pd.Series]], days: int = MV_DAYS) -> dict[str, list]:
    """날짜마다, 5거래일 전보다 지도에서 오른쪽 위로(장기·단기 점수 모두 상승) 움직인 업종(테마) 목록.
    반환 {"YYYY-MM-DD": [[이름, 종목 수, 5거래일 전 장기, 단기, 그날 장기, 단기], ...]} (움직인 거리 큰 순)"""
    if not members:
        return {}
    data = _map_data(members)
    ref = members[0][2]
    days = min(days, len(ref) - 6)
    pts = _map_pts(data, range(days + 5))
    count: dict[str, int] = {}
    for sec, _, _ in data:
        if sec:
            count[sec] = count.get(sec, 0) + 1
    out = {}
    for lag in range(days):
        lst = []
        for sec, p in pts.items():
            a, b = p.get(lag + 5), p.get(lag)
            if a and b and b[0] > a[0] and b[1] > a[1]:
                lst.append([sec, count.get(sec, 0), a[0], a[1], b[0], b[1]])
        lst.sort(key=lambda e: -((e[4] - e[2]) ** 2 + (e[5] - e[3]) ** 2))
        out[ref.index[-1 - lag].strftime("%Y-%m-%d")] = lst
    return out


def previous_moves(key: bytes | None) -> dict:
    """사이트에 쌓여 있는 1주 상승 순위 기록(chart/_mv.bin)"""
    if not key:
        return {}
    try:
        r = requests.get(f"{SITE_URL}chart/_mv.bin?t={int(time.time())}", headers=UA, timeout=20)
        if r.status_code == 404:
            return {}
        r.raise_for_status()
        return json.loads(unseal(key, r.content))
    except Exception as e:
        log.warning("사이트의 1주 상승 순위 기록을 읽지 못해 최근 %d거래일만 씁니다: %s", MV_DAYS, e)
        return {}


def merge_moves(old: dict, new: dict) -> dict:
    """{"sec"|"thm": {시장: {날짜: 목록}}}. 이번에 계산한 날짜는 새 값으로, 나머지는 쌓인 기록을 그대로 둔다"""
    out = {}
    for src in ("sec", "thm"):
        o, n = old.get(src) or {}, new.get(src) or {}
        out[src] = {}
        for mk in set(o) | set(n):
            d = dict(o.get(mk) or {})
            d.update(n.get(mk) or {})
            out[src][mk] = {k: d[k] for k in sorted(d)[-MV_KEEP:]}
    return out


SITE_URL = os.environ.get("RS_SITE_URL", "https://multiasset2-sys.github.io/rs/")
US_MARKETS = ("S&P500", "US ETF")


def unseal(key: bytes, blob: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return gzip.decompress(AESGCM(key).decrypt(blob[:12], blob[12:], None))


def previous_us(key: bytes) -> tuple[list[dict], dict, str, dict[str, bytes], dict]:
    """지금 사이트에 올라가 있는 미국 데이터를 비밀번호로 풀어 그대로 다시 쓴다.
    반환: (미국 종목 행, S&P500 수익률, 미국 기준일, 종목코드 → 암호화된 일봉 파일 바이트)."""
    bust = f"?t={int(time.time())}"  # GitHub Pages 캐시를 피한다
    html = requests.get(SITE_URL + bust, headers=UA, timeout=30).text
    m = re.search(r"const ENC=(\{.*?\});", html)
    if not m:
        raise RuntimeError("사이트에서 암호화된 데이터를 찾지 못했습니다")
    enc = json.loads(m.group(1))
    if base64.b64decode(enc["salt"]) != ENC_SALT or enc["iter"] != ENC_ITER:
        raise RuntimeError("사이트의 암호화 설정이 다릅니다")
    prev = json.loads(unseal(key, base64.b64decode(enc["data"])))  # 비밀번호가 바뀌었으면 여기서 실패
    rows = [r for r in prev["rows"] if r["m"] in US_MARKETS]
    if len(rows) < 400:
        raise RuntimeError(f"사이트의 미국 종목이 너무 적습니다 ({len(rows)}개)")

    def one(code):
        r = requests.get(f"{SITE_URL}chart/{code}.bin{bust}", headers=UA, timeout=20)
        r.raise_for_status()
        unseal(key, r.content)  # 깨진 파일이 아닌지 확인
        return code, r.content

    with ThreadPoolExecutor(12) as ex:
        bins = dict(ex.map(one, [r["c"] for r in rows]))
    sec = prev.get("sec") or {}
    thm = prev.get("thm") or {}
    if "spx" not in sec or "usetf" not in sec:
        raise RuntimeError("사이트에 미국 업종 지도 데이터가 없습니다")
    log.info("미국 데이터는 사이트의 %s 기준을 그대로 씀 (%d종목)", prev["asof"]["us"], len(rows))
    return rows, prev["bm"]["SPX"], prev["asof"]["us"], bins, {"spx": sec["spx"], "usetf": sec["usetf"]}, thm.get("spx")


def build() -> tuple[dict, dict, dict[str, bytes], dict | None]:
    """RS_MODE=kr 이면 한국 종목만 다시 계산하고 미국은 사이트에 있는 값을 쓴다(장중·장 마감 후).
    그 밖에는 한국·미국을 모두 다시 계산한다(미국 장 마감 후)."""
    t0 = time.time()
    mode = os.environ.get("RS_MODE", "full")
    prev = None
    if mode == "kr":
        key = enc_key()
        try:
            if not key:
                raise RuntimeError("비밀번호가 없어 사이트 데이터를 풀 수 없습니다")
            prev = previous_us(key)
        except Exception as e:
            log.warning("미국 데이터를 재사용하지 못해 전체를 다시 계산합니다: %s", e)
        # GitHub 예약 실행은 늦거나 빠질 때가 있다. 사이트의 미국 데이터보다 새 종가가 있으면
        # 이번 실행에서 미국까지 다시 계산해 스스로 따라잡는다
        if prev:
            try:
                spx = closed_only(index_prices(["^GSPC"])["^GSPC"], *US_CLOSE)
                latest = spx.index[-1].strftime("%m/%d")
                if latest != prev[2]:
                    log.info("미국 새 종가(%s)가 있어 미국까지 다시 계산합니다 (사이트는 %s 기준)", latest, prev[2])
                    prev = None
            except Exception as e:
                log.warning("미국 최신 종가 날짜를 확인하지 못해 미국은 재사용합니다: %s", e)
    log.info("계산 범위: %s", "한국만 (미국은 재사용)" if prev else "한국 + 미국 전체")

    kr = kr_universe()
    us = [] if prev else us_universe()
    idx = index_prices(["^KS11", "^KQ11"] + ([] if prev else ["^GSPC"]))
    for t in idx:
        idx[t] = closed_only(idx[t], *(US_CLOSE if t == "^GSPC" else KR_CLOSE))
    bm = {"KOSPI": returns(idx["^KS11"]["Close"]), "KOSDAQ": returns(idx["^KQ11"]["Close"])}
    bm["SPX"] = prev[1] if prev else returns(idx["^GSPC"]["Close"])
    last_kr = idx["^KS11"].index[-1]
    last_us = None if prev else idx["^GSPC"].index[-1]

    krp = {c: closed_only(d, *KR_CLOSE) for c, d in kr_prices([r["c"] for r in kr]).items()}
    kr_adjust(kr, krp)
    usp = {} if prev else yahoo_prices([r["y"] for r in us])
    if usp:
        naver_us_fill(us, usp)
        usp = {y: closed_only(d, *US_CLOSE) for y, d in usp.items()}
    if len(krp) < len(kr) * 0.8 or (not prev and len(usp) < len(us) * 0.8):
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
        rows.append({"c": r["c"], "n": r["n"], "m": r["m"], "s": r.get("s", ""), "sf": r.get("sf", ""), "nv": r.get("nv", ""),
                     "cap": r["cap"] or 0, "capS": fmt_cap(r["cap"], r["m"]), **m})
    # 업종 지도(최근 1달 위치). 표에 들어간 종목만 쓴다
    kept = {r["c"] for r in rows}
    ks, kq = idx["^KS11"]["Close"], idx["^KQ11"]["Close"]
    mv: dict = {"sec": {}, "thm": {}}   # 1주 상승 순위(날짜별)

    def smap(src, tid, members):
        try:
            mv[src][tid] = weekly_moves(members)
        except Exception as e:  # 순위 계산 문제로 RS 갱신을 멈추지 않는다
            log.warning("1주 상승 순위(%s %s)를 만들지 못했습니다: %s", src, tid, e)
        return sector_map(members)

    sec = {"kr": smap("sec", "kr", [(r["s"], krp[r["c"]]["Close"], ks if r["m"] == "KOSPI" else kq)
                                    for r in kr if r["c"] in kept and r.get("s")])}
    if prev:
        sec.update(prev[4])
    else:
        sp = idx["^GSPC"]["Close"]
        for tid, mk in (("spx", "S&P500"), ("usetf", "US ETF")):
            sec[tid] = smap("sec", tid, [(r["s"], usp[r["y"]]["Close"], sp) for r in us
                                         if r["m"] == mk and r["c"] in kept and r.get("s")])
    log.info("업종 지도: " + ", ".join(f"{k} {len(v.get('g', {}))}개" for k, v in sec.items()))

    extra = {}
    if prev:
        rows += prev[0]
        extra = prev[3]
    # 테마 지도: 업종 분석 지도의 세부 분야(테마)별로 같은 방식의 점수 평균. 테마 없는 종목도 순위 계산에는 넣는다
    thm: dict = {}
    try:
        load_zones()
        add_subsectors(rows)
        th = {r["c"]: r.get("th") for r in rows}
        thm["kr"] = smap("thm", "kr", [(th.get(r["c"]), krp[r["c"]]["Close"], ks if r["m"] == "KOSPI" else kq)
                                       for r in kr if r["c"] in kept])
        if prev:
            if prev[5]:
                thm["spx"] = prev[5]
        else:
            thm["spx"] = smap("thm", "spx", [(th.get(r["c"]), usp[r["y"]]["Close"], idx["^GSPC"]["Close"]) for r in us
                                            if r["m"] == "S&P500" and r["c"] in kept])
        for k, v in thm.items():
            if v:
                v["full"] = {r["th"]: r["thf"] for r in rows if r.get("th")}
                v["full"] = {n: f for n, f in v["full"].items() if n in v.get("g", {})}
        log.info("테마 지도: " + ", ".join(f"{k} {len(v.get('g', {}))}개" for k, v in thm.items()))
    except Exception as e:  # 테마 지도 문제로 RS 갱신 전체를 멈추지 않는다
        log.warning("테마 지도를 만들지 못했습니다: %s", e)
    mv = merge_moves(previous_moves(enc_key()), mv)
    charts["_mv"] = mv   # chart/_mv.bin: RS 현황의 1주 상승 순위 탭이 열 때 받는다
    log.info("1주 상승 순위: " + ", ".join(f"{s} {k} {len(v)}일" for s, d in mv.items() for k, v in d.items()))
    ind_px = industry_prices(krp, {r["c"]: r["cap"] for r in kr if r.get("cap")})
    log.info("최종 %d개 종목 (오래된 시세 %d개 제외), %.0f초", len(rows), stale, time.time() - t0)

    now = datetime.now()
    # 오늘 한국장이 아직 끝나지 않았으면 장중 값이다
    intraday = last_kr.date() == now.date() and now.strftime("%H%M") < "1530"
    return charts, {
        "asof": {"kr": last_kr.strftime("%m/%d"), "us": prev[2] if prev else last_us.strftime("%m/%d"),
                 "krt": now.strftime("%H:%M") + " 장중" if intraday else "종가"},
        "generated": now.strftime("%Y-%m-%d %H:%M"),
        "bm": bm,
        "sec": sec,
        "thm": thm,
        "rows": rows,
    }, extra, ind_px


# 업종 지도 해외 기업 시가총액(원화 환산)을 맞추는 환율. 지도 주가 단위 → Yahoo 환율 티커
FX_TICKERS = {c: f"{c}KRW=X" for c in ("USD", "JPY", "EUR", "CNY", "HKD", "TWD", "CHF", "GBP", "SEK", "INR",
                                         "DKK", "SGD", "AUD", "SAR", "NOK", "PLN", "BRL", "CAD")}
# 해외 거래소별 (시간대, 마감 시각 + 여유). 아직 마감 전인 시장의 오늘 봉은 장중 값이라 뺀다
_EU = ("Europe/Paris", (17, 50))
EXCH_CLOSE = {
    "T": ("Asia/Tokyo", (15, 40)), "TW": ("Asia/Taipei", (13, 50)), "TWO": ("Asia/Taipei", (13, 50)),
    "SS": ("Asia/Shanghai", (15, 10)), "SZ": ("Asia/Shanghai", (15, 10)), "HK": ("Asia/Hong_Kong", (16, 20)),
    "NS": ("Asia/Kolkata", (15, 40)), "BO": ("Asia/Kolkata", (15, 40)), "SI": ("Asia/Singapore", (17, 20)),
    "AX": ("Australia/Sydney", (16, 20)), "SR": ("Asia/Riyadh", (15, 20)), "L": ("Europe/London", (16, 50)),
    "PA": _EU, "DE": _EU, "SW": _EU, "AS": _EU, "ST": _EU, "MI": _EU, "CO": _EU, "HE": ("Europe/Helsinki", (18, 50)),
    "MC": _EU, "BR": _EU, "WA": ("Europe/Warsaw", (17, 15)), "OL": ("Europe/Oslo", (16, 35)),
    "SA": ("America/Sao_Paulo", (17, 20)), "TO": ("America/Toronto", (16, 20)),
}


def exch_close(ticker: str) -> tuple[str, tuple[int, int]]:
    suf = ticker.rsplit(".", 1)[1] if "." in ticker else ""
    return EXCH_CLOSE.get(suf, US_CLOSE if not suf else ("UTC", (23, 59)))


def industry_prices(krp: dict[str, pd.DataFrame], krcap: dict[str, float]) -> dict | None:
    """업종 지도 주가를 매일 갱신할 시세. 국내는 이미 받은 시세를 쓰고, 해외 기업과 환율만 더 받는다."""
    import industry
    try:
        src = industry.read_sources()
        if not src:
            return None
        _, intl = industry.price_targets(src)
        ip = yahoo_prices(sorted(intl)) if intl else {}
        ip = {t: closed_only(d, *exch_close(t)) for t, d in ip.items()}
        fxp = yahoo_prices(list(FX_TICKERS.values()))
        # 야후가 하루치만 주는 직접 환율(예: CNYKRW=X)은 버리고 달러를 거쳐 계산한다
        fx = {c: fxp[t]["Close"] for c, t in FX_TICKERS.items() if t in fxp and len(fxp[t]) >= 20}
        # 원화 직접 환율이 없는 통화(리얄·즈워티·크로네 등)는 달러를 거쳐 계산한다
        miss = [c for c in FX_TICKERS if c not in fx]
        if miss and "USD" in fx:
            usd = yahoo_prices([f"USD{c}=X" for c in miss])
            for c in miss:
                s = usd.get(f"USD{c}=X")
                if s is not None:
                    x = (fx["USD"] / s["Close"]).dropna()
                    if len(x):
                        fx[c] = x
        log.info("업종 지도 시세: 해외 %d/%d종목, 환율 %d/%d개", len(ip), len(intl), len(fx), len(FX_TICKERS))
        return {"kr": krp, "krcap": krcap, "intl": ip, "fx": fx, "src": src}
    except Exception as e:  # 지도 주가 갱신이 안 돼도 RS 갱신은 계속한다
        log.warning("업종 지도 시세를 받지 못해 지도 원본 주가를 씁니다: %s", e)
        return None


# ---------------------------------------------------------------- 암호화
# RS_PASSWORD 환경변수가 있으면 표 데이터와 일봉 파일을 AES-256-GCM으로 암호화한다.
# 키 = PBKDF2-SHA256(비밀번호, 사이트 고정 salt, 60만 회). 브라우저가 같은 방식으로 키를 만들어 푼다.
ENC_SALT = base64.b64decode("veVD2yEq771MNZOhLbVyuQ==")
ENC_ITER = 600_000


def enc_key() -> bytes | None:
    pw = os.environ.get("RS_PASSWORD", "")
    if not pw:
        if os.environ.get("RS_REQUIRE_PASSWORD") == "1":
            raise RuntimeError("RS_PASSWORD가 비어 있어 공개 배포를 막습니다 (GitHub Secret 확인)")
        return None
    if len(pw) < 10:
        raise RuntimeError("비밀번호는 10자 이상이어야 합니다")
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), ENC_SALT, ENC_ITER, 32)


def seal(key: bytes, raw: bytes) -> bytes:
    """gzip으로 줄인 뒤 암호화. 결과 = IV(12바이트) + 암호문 + 태그."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    iv = os.urandom(12)
    return iv + AESGCM(key).encrypt(iv, gzip.compress(raw, 6, mtime=0), None)


def write_industry(key: bytes | None, px: dict | None = None) -> list[dict]:
    """업종 분석 탭: 지도마다 ind/<slug>, 분석 글은 ind/ana. 비밀번호가 있으면 .bin으로 암호화한다."""
    import industry
    try:
        out = industry.build_outputs(px, src=(px or {}).get("src"))
    except Exception as e:  # 업종 탭 문제로 RS 갱신 전체를 멈추지 않는다
        log.warning("업종 분석 자료를 만들지 못했습니다: %s", e)
        out = None
    if not out:
        log.info("업종 분석 자료 없음 (industry/pack.enc 또는 RS_CONTENT_KEY 확인)")
        return []
    index, files, ana = out
    tmpdir = IND_DIR.with_name(IND_DIR.name + ".tmp")
    shutil.rmtree(tmpdir, ignore_errors=True)
    tmpdir.mkdir()
    for name, raw in [*files.items(), ("ana", ana)]:
        if key:
            (tmpdir / f"{name}.bin").write_bytes(seal(key, raw))
        else:
            (tmpdir / f"{name}.json").write_bytes(raw)
    shutil.rmtree(IND_DIR, ignore_errors=True)
    tmpdir.rename(IND_DIR)
    log.info("업종 지도 %d개, 분석 글 %d개: %s", len(files), sum(i["a"] for i in index), IND_DIR)
    global IND_ZONES
    IND_ZONES = industry_zones(files)
    return index


IND_ZONES: dict[str, list[tuple[str, str]]] = {}  # 종목코드(국내) 또는 티커(해외) → [(지도 slug, 세부 분야), ...]


def industry_zones(files: dict[str, bytes]) -> dict[str, list[tuple[str, str]]]:
    """업종 지도에서 기업마다 놓인 세부 분야(지도 칸 이름)를 모은다. 칸 앞 공정 번호('3 식각')는 뗀다."""
    out: dict[str, list[tuple[str, str]]] = {}
    for slug, raw in files.items():
        m = json.loads(raw)
        for c in m.get("cos") or []:
            key = c.get("code") if c.get("kr") else c.get("id")
            name = (m.get("zones") or {}).get(c.get("z"))
            if key and name:
                z = re.sub(r"^(\d+\s+|해외\s+)", "", name)
                if (slug, z) not in out.setdefault(key, []):
                    out[key].append((slug, z))
    return out


# 같은 회사의 다른 주식 종류: 업종 지도에는 한쪽만 있다
SHARE_CLASS = {"GOOG": "GOOGL", "FOX": "FOXA", "NWS": "NWSA"}


def load_zones() -> None:
    """업종 분석 지도에서 기업별 세부 분야를 읽어 둔다(주가 갱신 없이)."""
    global IND_ZONES
    if IND_ZONES:
        return
    import industry
    out = industry.build_outputs()
    if out:
        IND_ZONES = industry_zones(out[1])


def add_subsectors(rows: list[dict]) -> None:
    """RS 표 행에 세부 분야(zs)를 붙인다. 지도 여러 곳에 나오는 기업은 같은 업종 종목이 가장 많이 놓인 지도를 고른다.
    ETF와 업종 지도에 없는 종목은 비워 둔다."""
    if not IND_ZONES:
        return
    from collections import Counter
    pref: dict[str, Counter] = {}
    for r in rows:
        z = IND_ZONES.get(r["c"]) if r.get("m") != "US ETF" else None
        if z and len({s for s, _ in z}) == 1 and r.get("s"):
            pref.setdefault(r["s"], Counter())[z[0][0]] += 1
    import industry
    label = {s: l for s, _, l in industry.MAPS}
    # 테마 이름: 칸 이름이 여러 지도에 겹치면('부품', '장비') 지도 이름을 앞에 붙인다
    slugs_of: dict[str, set] = {}
    for v in IND_ZONES.values():
        for s, z in v:
            slugs_of.setdefault(z, set()).add(s)
    for r in rows:
        for k in ("zs", "th", "thf"):
            r.pop(k, None)
        if r.get("m") == "US ETF":
            continue
        z = (IND_ZONES.get(r["c"]) or IND_ZONES.get(r["c"].replace(".", "-"))  # 지도는 야후 티커(BRK-B)
             or IND_ZONES.get(SHARE_CLASS.get(r["c"], "")))
        if not z:
            continue
        cnt = pref.get(r.get("s") or "", Counter())
        best = max(z, key=lambda x: cnt.get(x[0], 0))  # 동률이면 지도 순서상 앞의 것
        r["zs"] = best[1]
        lb = label.get(best[0], best[0])
        r["th"] = best[1] if len(slugs_of.get(best[1], ())) == 1 else f"{lb} {best[1]}"
        r["thf"] = f"{lb} › {best[1]}"


def write_telegram(key: bytes | None) -> list[dict]:
    """텔레그램 탭: 정리마다 tg/<id>. 비밀번호가 있으면 .bin으로 암호화한다. 반환값은 정리 목록(최근 것부터)."""
    import telegram
    try:
        out = telegram.build_outputs()
    except Exception as e:  # 텔레그램 탭 문제로 RS 갱신 전체를 멈추지 않는다
        log.warning("텔레그램 정리를 만들지 못했습니다: %s", e)
        out = None
    if not out:
        log.info("텔레그램 정리 없음 (telegram/pack.enc 또는 RS_CONTENT_KEY 확인)")
        shutil.rmtree(TG_DIR, ignore_errors=True)
        return []
    index, files = out
    tmpdir = TG_DIR.with_name(TG_DIR.name + ".tmp")
    shutil.rmtree(tmpdir, ignore_errors=True)
    tmpdir.mkdir()
    for name, raw in files.items():
        if key:
            (tmpdir / f"{name}.bin").write_bytes(seal(key, raw))
        else:
            (tmpdir / f"{name}.json").write_bytes(raw)
    shutil.rmtree(TG_DIR, ignore_errors=True)
    tmpdir.rename(TG_DIR)
    log.info("텔레그램 정리 %d건: %s", len(files), TG_DIR)
    return index


def site_stock_file(name: str) -> bytes:
    r = requests.get(f"{SITE_URL}st/{name}.bin?t={int(time.time())}", headers=UA, timeout=30)
    r.raise_for_status()
    return r.content


def previous_stocks(key: bytes) -> dict[str, bytes]:
    """지금 사이트에 올라가 있는 종목정리 파일(암호화된 그대로). 새로 받지 못했을 때 쓴다."""
    import stocks
    listing = site_stock_file(stocks.LIST_FILE)
    names = [s["symbol"] for s in json.loads(unseal(key, listing))["stocks"] if s.get("hasData")]  # 비밀번호가 바뀌었으면 여기서 실패
    with ThreadPoolExecutor(8) as ex:
        return {stocks.LIST_FILE: listing, **dict(zip(names, ex.map(site_stock_file, names)))}


def write_stocks(key: bytes | None) -> dict | None:
    """종목정리 탭: st/_list(종목 표·실적 일정)와 종목마다 st/<심볼>, 다음 실행이 이어 쓸 누적 자료 st/_state.
    종목 목록과 글은 stocks/pack.enc 에 있고, 재무·시세·공시는 수집기(stocks/)가 받아 온다."""
    import stocks
    ckey = stocks.content_key()
    state_raw, state = None, None
    try:  # 지난 실행이 사이트에 올려 둔 누적 자료(콘텐츠 키로 암호화돼 있다)
        state_raw = site_stock_file(stocks.STATE_FILE)
        state = stocks.open_state(state_raw, ckey) if ckey else None
    except Exception as e:
        log.info("종목정리: 사이트의 누적 자료를 읽지 못함 (%s)", type(e).__name__)
    files, sealed, pending = None, None, None
    try:
        got = stocks.collect(state, ckey)
        if got is None:
            log.info("종목정리: 묶음이나 키가 없어 만들지 않음 (stocks/pack.enc, RS_CONTENT_KEY)")
        else:
            files, state_raw, pending = got
    except Exception as e:  # 종목정리 탭 문제로 RS 갱신 전체를 멈추지 않는다
        log.warning("종목정리 자료를 만들지 못했습니다: %s", e)
        if key:
            try:
                sealed = previous_stocks(key)
                log.info("종목정리: 사이트에 올라가 있는 지난 자료를 그대로 씀 (%d종목)", len(sealed) - 1)
            except Exception as e2:
                log.warning("종목정리: 지난 자료도 가져오지 못했습니다: %s", e2)
    if not files and not sealed:
        shutil.rmtree(ST_DIR, ignore_errors=True)
        return None
    tmpdir = ST_DIR.with_name(ST_DIR.name + ".tmp")
    shutil.rmtree(tmpdir, ignore_errors=True)
    tmpdir.mkdir()
    for name, raw in (files or {}).items():
        if key:
            (tmpdir / f"{name}.bin").write_bytes(seal(key, raw))
        else:
            (tmpdir / f"{name}.json").write_bytes(raw)
    for name, blob in (sealed or {}).items():
        (tmpdir / f"{name}.bin").write_bytes(blob)
    if state_raw:
        (tmpdir / f"{stocks.STATE_FILE}.bin").write_bytes(state_raw)
    import stock_calls
    calls_key = stock_calls.calls_key()
    if calls_key:  # 콜 정리 예약 작업이 읽는 목록. 수집에 실패한 날은 빈 목록을 둔다
        (tmpdir / f"{stocks.PENDING_FILE}.bin").write_bytes(stock_calls.seal(calls_key, json.dumps(pending or {"pending": [], "watch": []}, ensure_ascii=False).encode("utf-8")))
        log.info("종목정리: 정리가 비어 있는 최근 콜 %d건", len((pending or {}).get("pending", [])))
    shutil.rmtree(ST_DIR, ignore_errors=True)
    tmpdir.rename(ST_DIR)
    n = len(files or sealed) - 1
    log.info("종목정리 %d종목: %s", n, ST_DIR)
    return {"n": n}


def write(charts: dict, data: dict, extra_bins: dict[str, bytes] | None = None, ind_px: dict | None = None) -> None:
    # 종목별 일봉 파일: 새 폴더에 다 쓴 뒤 한 번에 바꿔 끼운다
    tmpdir = CHART_DIR.with_name(CHART_DIR.name + ".tmp")
    shutil.rmtree(tmpdir, ignore_errors=True)
    tmpdir.mkdir()
    key = enc_key()
    for code, c in charts.items():
        raw = json.dumps(c, separators=(",", ":")).encode("utf-8")
        if key:
            (tmpdir / f"{code}.bin").write_bytes(seal(key, raw))
        else:
            (tmpdir / f"{code}.json").write_bytes(raw)
    for code, blob in (extra_bins or {}).items():
        (tmpdir / f"{code}.bin").write_bytes(blob)
    shutil.rmtree(CHART_DIR, ignore_errors=True)
    tmpdir.rename(CHART_DIR)
    log.info("일봉 파일 %d개: %s", len(charts) + len(extra_bins or {}), CHART_DIR)
    data["ind"] = write_industry(key, ind_px)
    add_subsectors(data.get("rows") or [])
    data["tg"] = write_telegram(key)
    data["st"] = write_stocks(key)
    OUT_JSON.parent.mkdir(exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    tmp = OUT_JSON.with_suffix(".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(OUT_JSON)
    html = TEMPLATE.read_text(encoding="utf-8")
    if key:
        enc = {"salt": base64.b64encode(ENC_SALT).decode(), "iter": ENC_ITER,
               "data": base64.b64encode(seal(key, payload.encode("utf-8"))).decode()}
        html = html.replace("/*__ENC__*/null", json.dumps(enc))
        log.info("비밀번호 암호화 적용 (표 데이터 + 일봉 %d개)", len(charts))
    else:
        html = html.replace("/*__DATA__*/null", payload.replace("</", "<\\/"))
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
        enc_key()  # 비밀번호 설정이 잘못됐으면 오래 걸리는 수집 전에 멈춘다
        charts, data, extra, ind_px = build()
        write(charts, clean(data), extra, ind_px)
    except Exception:
        log.exception("빌드 실패 — 기존 dashboard.html은 그대로 둡니다")
        sys.exit(1)
