"""주간 종목 목록 갱신. 매주 토요일 GitHub Actions가 실행한다. 규칙만 쓰고 AI는 쓰지 않는다.

1. 국내 상장폐지: 거래소(KIND) 상장폐지 목록에 오른 종목과 지난주 네이버 목록에 있다가 사라진 종목을
   RS 현황 목록(weekly.json)과 업종 지도에서 뺀다. 코스닥→코스피 같은 이전상장은 빼지 않는다.
2. 국내 신규상장: 지난주 목록에 없던 종목을 업종 지도에 넣는다. 지도는 네이버 업종이 같은 국내 기업이
   가장 많은 지도, 분야는 그 지도 안에서 같은 업종 기업이 가장 많은 분야로 정한다.
3. S&P500: 편입·편출을 반영해 예비 목록(sp500.csv)을 새로 쓴다. RS 현황은 매일 받는 S&P500 목록을 쓴다.
   새로 편입된 종목이 업종 지도에 없으면 GICS 세부 업종이 같은 기업이 가장 많은 지도·분야에 넣는다.
4. 해외 상장폐지: 업종 지도의 해외 기업 중 2주 연속 최근 한 달 시세가 없는 종목을 뺀다.

변경은 industry/universe.enc(암호화)에 쌓이고, industry.read_sources()가 지도 원본 위에 덧씌운다.
처음 실행할 때는 이번 주 목록을 기준으로 기록만 한다.

  python universe.py            갱신 실행
  python universe.py --dry      바꾸지 않고 무엇이 바뀔지 보기
"""
from __future__ import annotations

import collections
import json
import logging
import re
import sys
from datetime import date, timedelta

import pandas as pd
import requests

import build
import industry

log = logging.getLogger("rs")
TODAY = date.today()
MAX_KR_REMOVE = 40      # 한 주에 이보다 많이 빠지면 자료 오류로 보고 멈춘다
MAX_INTL_REMOVE = 15
UA = build.UA


# ---------------------------------------------------------------- 국내
def kind_delisted(days: int = 90) -> dict[str, list]:
    """거래소 KIND 상장폐지 현황. 종목코드 → [이름, 폐지일, 사유]. 이전상장은 뺀다."""
    out, page = {}, 1
    while page <= 10:
        r = requests.post("https://kind.krx.co.kr/investwarn/delcompany.do", headers=UA, timeout=30, data={
            "method": "searchDelCompanySub", "currentPageSize": "100", "pageIndex": str(page), "orderMode": "1",
            "orderStat": "D", "searchMode": "", "marketType": "",
            "fromDate": (TODAY - timedelta(days=days)).isoformat(), "toDate": TODAY.isoformat()})
        rows = []
        for tr in re.findall(r"<tr[ >].*?</tr>", r.text, re.S):  # 한 줄(종목) 안에서만 읽는다
            m = re.search(r"companysummary_open\('(\w+)'\).*?title='([^']*)'.*?<td class=\"txc\">([\d-]+)</td>\s*<td>([^<]*)</td>",
                          tr, re.S)
            if m:
                rows.append(m.groups())
        for code, name, day, why in rows:
            if "이전상장" in why or day > TODAY.isoformat():
                continue
            out[code + "0" if len(code) == 5 else code] = [name.strip(), day, why.strip()]
        if len(rows) < 100:
            break
        page += 1
    return out


def kr_new_entry(r: dict, slug_zone: tuple, yl, ql) -> tuple[dict, dict | None]:
    slug, z, k = slug_zone
    e = {"id": r["c"], "n": r["n"], "m": "코스피" if r["m"] == "KOSPI" else "코스닥", "kr": 1, "code": r["c"],
         "ceo": "", "est": "", "hq": "", "web": "", "yl": yl, "ql": ql,
         "r": [None] * len(yl), "o": [None] * len(yl), "p": [None] * len(yl),
         "qr": [None] * len(ql), "qo": [None] * len(ql), "qp": [None] * len(ql), "mix": None,
         "t": "", "st": "", "z": z, "al": [], "k": k,
         "d": f"{TODAY:%Y.%m} 신규 상장 종목입니다. 네이버 업종 '{r['sf']}' 기준으로 자동 배치했고, 실적 자료는 아직 넣지 않았습니다."}
    p = None
    try:
        d = build.naver_daily(r["c"], 260)
        p = price_item(d, r.get("cap"), None)
    except Exception as ex:
        log.warning("%s 주가를 받지 못했습니다: %s", r["n"], ex)
    return e, p


def price_item(d: pd.DataFrame, cap_eok: float | None, unit: str | None) -> dict | None:
    d = d[d["Close"] > 0]
    if d is None or len(d) < 1:
        return None
    w = d[d.index > d.index[-1] - pd.DateOffset(years=1)]
    p = {"c": [industry._rnd(v) for v in w["Close"]]}
    if w["High"].max() > w["Low"].min():
        p.update(hi=industry._rnd(w["High"].max()), hd=w["High"].idxmax().strftime("%Y%m%d"),
                 lo=industry._rnd(w["Low"].min()), ld=w["Low"].idxmin().strftime("%Y%m%d"))
    if cap_eok:
        p["cap"] = round(cap_eok)
    if unit:
        p["u"] = unit
    p["_d"] = [x.strftime("%Y%m%d") for x in w.index]
    return p


# ---------------------------------------------------------------- 지도 읽기
def map_entries(src: dict) -> dict[str, list[dict]]:
    out = {}
    for slug, html in src["maps"].items():
        d = industry._span(html, "D")
        if d:
            out[slug] = d[2]
    return out


def best_place(groups: dict, label: str) -> tuple | None:
    """groups[label] = Counter((slug, zone, k)). 지도 → 분야 → 유형 순서로 가장 많은 곳."""
    c = groups.get(label)
    if not c:
        return None
    by_map = collections.Counter()
    for (s, z, k), n in c.items():
        by_map[s] += n
    slug = by_map.most_common(1)[0][0]
    by_zone = collections.Counter()
    for (s, z, k), n in c.items():
        if s == slug:
            by_zone[z] += n
    zone = by_zone.most_common(1)[0][0]
    by_k = collections.Counter({k: n for (s, z, k), n in c.items() if s == slug and z == zone})
    return slug, zone, by_k.most_common(1)[0][0]


def labels_of(entries: dict, slug: str) -> tuple[list, list]:
    """그 지도에서 가장 흔한 연도·분기 표기(새 항목의 빈 실적 칸 머리글)."""
    yl = collections.Counter(tuple(e.get("yl") or ()) for e in entries[slug] if e.get("yl")).most_common(1)
    ql = collections.Counter(tuple(e.get("ql") or ()) for e in entries[slug] if e.get("ql")).most_common(1)
    return list(yl[0][0]) if yl else ["2025", "2024", "2023"], list(ql[0][0]) if ql else ["26.3분기", "25.3분기"]


# ---------------------------------------------------------------- 실행
def main(dry: bool = False) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    key = industry.content_key()
    if not key:
        raise SystemExit("콘텐츠 키(RS_CONTENT_KEY)가 없습니다")
    base = industry.read_sources(overlay=False)
    if not base:
        raise SystemExit("업종 지도 원본이 없습니다")
    ov = industry.load_overlay(key)
    ov.setdefault("remove", {})
    ov.setdefault("add", [])
    first = "kr_known" not in ov
    now = industry.apply_overlay(base, ov)
    entries = map_entries(now)
    on_map = {industry.co_key(e) for es in entries.values() for e in es}
    notes = []

    # --- 국내 목록
    kr = build.kr_universe()
    cur = {r["c"]: r for r in kr}
    known = set(ov.get("kr_known") or [])
    healthy = len(cur) >= 2000 and (not known or len(cur) >= 0.95 * len(known))
    if not healthy:
        notes.append(f"네이버 국내 목록이 {len(cur)}개뿐이라 국내 변경은 건너뜀")
    try:
        kind = kind_delisted()
    except Exception as ex:
        kind = {}
        notes.append(f"거래소 상장폐지 목록을 받지 못함: {str(ex)[:80]}")
    weekly = {}
    try:
        weekly = json.loads(build.WEEKLY.read_text(encoding="utf-8"))
    except Exception:
        pass
    gone_all = dict(weekly.get("kr_delisted") or {})
    gone_all.update(kind)
    cutoff = (TODAY - timedelta(days=400)).isoformat()
    gone_all = {c: v for c, v in gone_all.items() if v[1] >= cutoff}

    kr_remove = {}
    for c, v in kind.items():
        kr_remove[c] = {"n": v[0], "date": v[1], "why": "상장폐지: " + v[2]}
    if healthy and known:
        for c in known - cur.keys():
            kr_remove.setdefault(c, {"n": "", "date": TODAY.isoformat(), "why": "네이버 상장 목록에서 사라짐"})
    kr_remove = {c: v for c, v in kr_remove.items() if c in on_map and c not in ov["remove"]}
    if len(kr_remove) > MAX_KR_REMOVE:
        notes.append(f"국내 지도 제외 후보가 {len(kr_remove)}개로 너무 많아 건너뜀")
        kr_remove = {}

    # --- 국내 신규상장 → 지도
    kr_add = []
    if healthy and known and not first:
        groups = collections.defaultdict(collections.Counter)
        for slug, es in entries.items():
            for e in es:
                if industry._is_foreign(e):
                    continue
                r = cur.get(e.get("code") or "")
                if r and r.get("sf") and r["sf"] != "기타":
                    groups[r["sf"]][(slug, e["z"], e.get("k") or "")] += 1
        for c in sorted(cur.keys() - known - on_map - kr_remove.keys()):
            r = cur[c]
            place = best_place(groups, r.get("sf") or "")
            if not place:
                notes.append(f"신규상장 {r['n']}: 네이버 업종 '{r.get('sf')}'인 기업이 지도에 없어 넣지 않음")
                continue
            yl, ql = labels_of(entries, place[0])
            e, p = kr_new_entry(r, place, yl, ql)
            kr_add.append({"map": place[0], "e": e, "p": p, "date": TODAY.isoformat()})

    # --- S&P500
    sp_add, sp_new, sp_out = [], set(), set()
    sp = None
    try:
        import FinanceDataReader as fdr
        sp = fdr.StockListing("S&P500")
        if len(sp) < 480:
            raise ValueError(f"{len(sp)}개뿐")
    except Exception as ex:
        notes.append(f"S&P500 목록을 받지 못함: {str(ex)[:80]}")
        sp = None
    if sp is not None:
        sp = sp.fillna("")
        syms = {build.CLASS_SHARES.get(str(s).upper(), str(s).upper()) for s in sp["Symbol"]}
        sp_known = set(ov.get("sp_known") or [])
        if sp_known:
            sp_new, sp_out = syms - sp_known, sp_known - syms
        ov_sp = syms
        if not dry:
            cols = [c for c in ("Symbol", "Name", "Sector", "Industry") if c in sp.columns]
            sp[cols].to_csv(build.ROOT / "sp500.csv", index=False)
        # 지도에 없는 새 편입 종목 → GICS 세부 업종(없으면 섹터)이 같은 기업이 가장 많은 곳
        ind = {str(s).upper().replace(".", "-"): (str(i), str(sec)) for s, i, sec in
               zip(sp["Symbol"], sp.get("Industry", [""] * len(sp)), sp.get("Sector", [""] * len(sp)))}
        g_ind, g_sec = collections.defaultdict(collections.Counter), collections.defaultdict(collections.Counter)
        for slug, es in entries.items():
            for e in es:
                if industry._is_foreign(e) and e["id"] in ind:
                    i, sec = ind[e["id"]]
                    g_ind[i][(slug, e["z"], e.get("k") or "")] += 1
                    g_sec[sec][(slug, e["z"], e.get("k") or "")] += 1
        todo = [s for s in sorted(sp_new) if s.replace(".", "-") not in on_map]
        eng_name = {build.CLASS_SHARES.get(str(a).upper(), str(a).upper()): str(b) for a, b in zip(sp["Symbol"], sp["Name"])}
        if todo:
            names = build.naver_us_names()
            px = build.yahoo_prices([s.replace(".", "-") for s in todo] + ["KRW=X"])
            usd = px.get("KRW=X")
            usdkrw = float(usd["Close"].iloc[-1]) if usd is not None and len(usd) else None
            for s in todo:
                y = s.replace(".", "-")
                i, sec = ind.get(y, ("", ""))
                place = best_place(g_ind, i) or best_place(g_sec, sec)
                if not place:
                    notes.append(f"S&P500 편입 {s}: 같은 업종 기업이 지도에 없어 넣지 않음")
                    continue
                kname, cap, _ = names.get(s) or names.get(y) or ("", None, "")
                eng = eng_name.get(s) or s
                yl, ql = labels_of(entries, place[0])
                e = {"id": y, "n": kname or eng, "m": "미국", "kr": 0, "code": s, "ceo": "", "est": "", "web": "",
                     "st": "", "mix": None, "fx": "USD", "yl": yl, "ql": ql,
                     "r": [None] * len(yl), "o": [None] * len(yl), "p": [None] * len(yl),
                     "qr": [None] * len(ql), "qo": [None] * len(ql), "qp": [None] * len(ql), "t": "", "hf": 0,
                     "hq": "미국", "z": place[1], "al": [], "k": place[2],
                     "d": f"{TODAY:%Y.%m} S&P500에 새로 편입된 종목입니다. GICS 업종 '{i or sec}' 기준으로 자동 배치했고, 실적 자료는 아직 넣지 않았습니다."}
                d = px.get(y)
                p = price_item(d, cap * usdkrw / 1e8 if cap and usdkrw else None, "달러") if d is not None else None
                sp_add.append({"map": place[0], "e": e, "p": p, "date": TODAY.isoformat()})
    else:
        ov_sp = set(ov.get("sp_known") or [])

    # --- 해외 상장폐지 (2주 연속 최근 한 달 시세 없음)
    intl = sorted({e["id"] for es in entries.values() for e in es if industry._is_foreign(e)} - set(ov["remove"]))
    stale_prev = ov.get("intl_stale") or {}
    stale, intl_remove = {}, {}
    if intl:
        got = set()
        for j in range(0, len(intl), 200):
            chunk = intl[j:j + 200]
            try:
                df = build.yf.download(chunk, period="1mo", auto_adjust=True, progress=False, threads=True)
            except Exception as ex:
                notes.append(f"해외 시세 확인 실패: {str(ex)[:80]}")
                got = None
                break
            for t in chunk:
                try:
                    sub = df.xs(t, level=1, axis=1) if isinstance(df.columns, pd.MultiIndex) else df
                    if sub["Close"].dropna().size:
                        got.add(t)
                except KeyError:
                    pass
        if got is not None:
            missing = [t for t in intl if t not in got]
            if len(missing) > 0.1 * len(intl):
                notes.append(f"해외 시세 없는 종목이 {len(missing)}개로 너무 많아 해외 제외는 건너뜀")
            else:
                stale = {t: stale_prev.get(t, 0) + 1 for t in missing}
                intl_remove = {t: {"n": "", "date": TODAY.isoformat(), "why": "2주 연속 한 달 시세 없음"}
                               for t, n in stale.items() if n >= 2}
                if len(intl_remove) > MAX_INTL_REMOVE:
                    notes.append(f"해외 제외 후보가 {len(intl_remove)}개로 너무 많아 건너뜀")
                    intl_remove = {}
                for t in intl_remove:
                    stale.pop(t, None)
        else:
            stale = stale_prev

    # 지도 기업 이름 채우기
    names_on_map = {industry.co_key(e): e["n"] for es in entries.values() for e in es}
    for c, v in {**kr_remove, **intl_remove}.items():
        v["n"] = v["n"] or names_on_map.get(c, "")

    # --- 정리
    summary = [f"{TODAY} 주간 갱신" + (" (첫 실행: 기준 목록만 기록)" if first else ""),
               f"국내 지도 제외 {len(kr_remove)} · 신규상장 편입 {len(kr_add)} · 해외 지도 제외 {len(intl_remove)} · "
               f"S&P500 편입 {len(sp_new)} 편출 {len(sp_out)} (지도 추가 {len(sp_add)})",
               f"RS 현황 상장폐지 제외 목록 {len(gone_all)}개"] + notes
    # 공개 저장소의 실행 기록에는 개수만 남기고, 기업 이름은 암호화된 변경분에만 적는다
    for line in summary:
        print(line)
    detail = ([f"제외 {v['n'] or c}({c}): {v['why']}" for c, v in {**kr_remove, **intl_remove}.items()] +
              [f"편입 {a['e']['n']} → {a['map']}/{a['e']['z']}" for a in kr_add + sp_add] +
              [f"S&P500 편입 {s}" for s in sorted(sp_new)] + [f"S&P500 편출 {s}" for s in sorted(sp_out)])
    if dry:
        print("\n".join(detail) or "(바뀌는 기업 없음)")
        return

    ov["remove"].update(kr_remove)
    ov["remove"].update(intl_remove)
    ov["add"] = [a for a in ov["add"] if industry.co_key(a["e"]) not in ov["remove"]] + kr_add + sp_add
    if healthy:
        ov["kr_known"] = sorted(cur)
    ov["sp_known"] = sorted(ov_sp)
    ov["intl_stale"] = stale
    ov["log"] = ((ov.get("log") or []) + [{"date": TODAY.isoformat(), "summary": summary, "detail": detail}])[-60:]
    industry.save_overlay(ov, key)
    weekly = {"asof": TODAY.isoformat(),
              "note": "거래소(KIND) 상장폐지 종목. RS 현황 목록에서 뺀다. universe.py가 매주 토요일 갱신한다.",
              "kr_delisted": dict(sorted(gone_all.items()))}
    build.WEEKLY.write_text(json.dumps(weekly, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(dry="--dry" in sys.argv)
