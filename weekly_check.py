"""주간 점검: 업종 지도에서 사람이 손봐야 할 일을 찾아 Mac 알림으로 알린다.

점검 항목
  1. 새로 편입된 기업: 주간 자동 갱신(universe.enc)으로 들어왔지만 실적 표나 분석 글이 비어 있다.
  2. 새 실적이 나온 기업: 회사가 새 분기 실적을 냈는데 지도에는 예전 분기가 실려 있다.
     국내는 네이버 분기 실적, 해외는 Yahoo 분기 손익계산서의 최신 기간과 지도 표기를 비교한다.
  3. 거래정지 종목: 지도에 있는 국내 기업 중 거래가 멈춘 종목(합병 대기 등).

결과는 logs/weekly_check.md 에 쓰고(공개 저장소에 올라가지 않는다), 건수만 알림으로 띄운다.
토큰은 쓰지 않는다. 처리할 때 Claude에게 "주간 알림 처리해 줘"라고 요청한다.

  .venv/bin/python weekly_check.py            # 점검 + 알림
  .venv/bin/python weekly_check.py --no-notify
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import industry  # noqa: E402

REPORT = ROOT / "logs" / "weekly_check.md"
UA = {"User-Agent": "Mozilla/5.0"}


def ym_of_label(lab: str | None) -> int | None:
    """지도 분기 표기 → YYYYMM. '26.3분기' → 202609, '26.09' → 202609."""
    if not lab:
        return None
    m = re.match(r"(\d{2})\.(\d)분기", lab)
    if m:
        return (2000 + int(m[1])) * 100 + int(m[2]) * 3
    m = re.match(r"(\d{2})\.(\d{2})", lab)
    if m:
        return (2000 + int(m[1])) * 100 + int(m[2])
    return None


def naver_latest_quarter(code: str) -> int | None:
    r = requests.get(f"https://m.stock.naver.com/api/stock/{code}/finance/quarter", headers=UA, timeout=10)
    info = (r.json() or {}).get("financeInfo") or {}
    keys = [int(t["key"]) for t in info.get("trTitleList") or [] if t.get("isConsensus") == "N" and t.get("key", "").isdigit()]
    return max(keys) if keys else None


def yahoo_latest_quarter(ticker: str) -> int | None:
    import yfinance as yf
    df = yf.Ticker(ticker).quarterly_income_stmt
    if df is None or df.empty:
        return None
    cols = [c for c in df.columns if df[c].notna().sum() > 3]
    return max(c.year * 100 + c.month for c in cols) if cols else None


def kr_halted() -> dict[str, str]:
    out = {}
    for mkt in ("KOSPI", "KOSDAQ"):
        page = 1
        while True:
            r = requests.get(f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page={page}&pageSize=100",
                             headers=UA, timeout=15).json()
            items = r.get("stocks") or []
            for s in items:
                stop = (s.get("tradeStopType") or {})
                if stop.get("name") and stop.get("name") != "TRADING":
                    out[s.get("itemCode", "")] = stop.get("text") or stop.get("name")
            if len(items) < 100:
                break
            page += 1
    return out


def main(notify: bool = True) -> None:
    subprocess.run(["git", "-C", str(ROOT), "pull", "--ff-only", "-q"], capture_output=True)
    key = industry.content_key()
    if not key:
        raise SystemExit("콘텐츠 키가 없어 지도를 열 수 없습니다.")
    ov = industry.load_overlay(key)
    src = industry.read_sources(overlay=True)
    titles = {s: t for s, t, _ in industry.MAPS}
    have_md = {p.stem for p in (ROOT / "analysis").glob("*.md")}

    cos: dict[str, dict] = {}
    for slug, html in src["maps"].items():
        for e in industry._span(html, "D")[2]:
            c = cos.setdefault(industry.co_key(e), dict(e, maps=[]))
            c["maps"].append(titles.get(slug, slug))

    # 1. 새로 편입된 기업
    added = {industry.co_key(a["e"]) for a in ov.get("add") or []}
    new_rows = []
    for k in sorted(added):
        c = cos.get(k)
        if not c:
            continue
        empty = not any(v is not None for v in (c.get("r") or []))
        no_md = c["id"] not in have_md and k not in have_md
        if empty or no_md:
            miss = "실적·분석 글" if empty and no_md else ("실적" if empty else "분석 글")
            new_rows.append(f"- {c['n']} ({k}) · {', '.join(c['maps'])} · 비어 있음: {miss}")

    # 2. 새 실적
    earn_rows, fails = [], 0
    for k, c in cos.items():
        if k in added:
            continue
        lab = (c.get("ql") or [None])[0] or ("26.3분기" if c.get("kr") != 0 else None)  # 국내 지도 기본 표기
        cur = ym_of_label(lab)
        try:
            if c.get("kr") == 0:
                latest = yahoo_latest_quarter(c["id"])
                time.sleep(0.3)
            elif re.fullmatch(r"\d{5}[0-9A-Z]", c.get("code") or ""):
                latest = naver_latest_quarter(c["code"])
                time.sleep(0.1)
            else:
                continue
        except Exception:
            fails += 1
            continue
        if latest and (cur is None or latest > cur):
            shown = lab or "없음"
            earn_rows.append((c["n"], k, shown, f"{latest // 100 % 100:02d}.{latest % 100:02d}"))

    # 3. 거래정지 (지난 점검 이후 새로 멈춘 종목만 알림 건수에 넣는다)
    state_p = ROOT / "logs" / "weekly_check_state.json"
    seen = set(json.loads(state_p.read_text()).get("halted", [])) if state_p.exists() else set()
    halt_rows, halt_old, now_halted = [], [], set()
    try:
        halted = kr_halted()
        for k, c in cos.items():
            if c.get("kr") != 0 and k in halted:
                now_halted.add(k)
                row = f"- {c['n']} ({k}) · {', '.join(c['maps'])} · {halted[k]}"
                (halt_old if k in seen else halt_rows).append(row)
        state_p.parent.mkdir(exist_ok=True)
        state_p.write_text(json.dumps({"halted": sorted(now_halted)}, ensure_ascii=False))
    except Exception as ex:
        halt_rows.append(f"- 거래정지 목록을 받지 못했습니다: {ex}")

    today = dt.date.today().isoformat()
    lines = [f"# 업종 지도 주간 점검 {today}", "",
             "처리하려면 Claude에게 \"주간 알림 처리해 줘\"라고 요청하세요.", "",
             f"## 1. 새로 편입된 기업 ({len(new_rows)}곳)", *(new_rows or ["- 없음"]), "",
             f"## 2. 새 실적이 나온 기업 ({len(earn_rows)}곳)",
             *([f"- {n} ({k}) · 지도 {a} → 최신 {b}" for n, k, a, b in sorted(earn_rows, key=lambda x: x[1])] or ["- 없음"]),
             *([f"- (조회 실패 {fails}곳)"] if fails else []), "",
             f"## 3. 새로 거래정지된 종목 ({len(halt_rows)}곳)", *(halt_rows or ["- 없음"]), "",
             f"## 참고: 지난주부터 계속 거래정지 ({len(halt_old)}곳)", *(halt_old or ["- 없음"]), ""]
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))

    total = len(new_rows) + len(earn_rows) + len(halt_rows)
    if notify and total:
        msg = f"새 기업 {len(new_rows)} · 새 실적 {len(earn_rows)} · 거래정지 {len(halt_rows)}"
        sub = "Claude에게 '주간 알림 처리해 줘'라고 요청하세요"
        subprocess.run(["osascript", "-e",
                        f'display notification "{msg}" with title "RS 업종 지도 주간 점검" subtitle "{sub}" sound name "Glass"'])


if __name__ == "__main__":
    main(notify="--no-notify" not in sys.argv)
