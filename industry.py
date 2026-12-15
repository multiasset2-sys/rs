"""업종 분석 탭 자료.

업종 지도 HTML(Claude 대화에서 만든 것)과 종목별 서술형 분석(마크다운)을 사이트에 싣는다.
저장소가 공개라 원본은 커밋하지 않는다.

  industry/src/<slug>.html   업종 지도 원본 (커밋 안 함)
  analysis/<종목코드>.md      서술형 분석 원본 (커밋 안 함)
  industry/pack.enc          위 둘을 콘텐츠 키로 암호화한 묶음 (커밋함)
  industry/universe.enc      주간 종목 변경분(상장폐지 제외·신규 편입). universe.py가 매주 토요일 만든다 (커밋함)

콘텐츠 키는 이 Mac의 ~/.config/rs-dashboard/content.key 와 GitHub Secret RS_CONTENT_KEY 에 같은 값으로 둔다.
빌드(build.py)는 묶음을 풀어 사이트 비밀번호로 다시 암호화해 ind/ 폴더에 쓴다.

  python industry.py import ~/Downloads/산업\\ 맵   지도 원본을 industry/src 로 복사
  python industry.py pack                          원본과 분석 글을 industry/pack.enc 로 묶기
  python industry.py check                         지도마다 기업 수·분석 글 수 확인
"""
from __future__ import annotations

import base64
import gzip
import json
import os
import re
import shutil
import sys
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent
SRC_DIR = ROOT / "industry" / "src"
ANA_DIR = ROOT / "analysis"
PACK = ROOT / "industry" / "pack.enc"
KEY_FILE = Path.home() / ".config" / "rs-dashboard" / "content.key"

# (slug, 지도 파일 제목, 탭에 쓰는 짧은 이름) — 이 순서대로 탭에 놓인다
MAPS = [
    ("semi", "반도체", "반도체"),
    ("battery", "2차전지", "2차전지"),
    ("auto", "자동차", "자동차"),
    ("ship", "조선", "조선"),
    ("defense", "방산과 우주항공", "방산·우주"),
    ("machine", "기계와 로봇", "기계·로봇"),
    ("power", "전력과 에너지", "전력·에너지"),
    ("constr", "건설과 건자재", "건설·건자재"),
    ("reit", "리츠와 부동산", "리츠·부동산"),
    ("steel", "철강", "철강"),
    ("chem", "화학", "화학"),
    ("energy", "석유와 가스", "석유·가스"),
    ("display", "디스플레이", "디스플레이"),
    ("elec", "전자부품과 가전", "전자부품·가전"),
    ("security", "보안", "보안"),
    ("internet", "인터넷과 소프트웨어", "인터넷·SW"),
    ("dc", "AI 데이터센터", "AI 데이터센터"),
    ("game", "게임", "게임"),
    ("telecom", "통신", "통신"),
    ("media", "엔터테인먼트와 미디어", "엔터·미디어"),
    ("pharma", "제약바이오", "제약바이오"),
    ("medical", "의료기기와 헬스케어", "의료기기·헬스케어"),
    ("cosmetic", "화장품", "화장품"),
    ("food", "음식료", "음식료"),
    ("fashion", "의류와 패션", "의류·패션"),
    ("retail", "유통", "유통"),
    ("travel", "여행과 레저", "여행·레저"),
    ("transport", "운송", "운송"),
    ("finance", "금융", "금융"),
    ("holding", "지주회사와 종합상사", "지주·상사"),
    ("etc", "교육 환경 제지와 그 밖의 업종", "교육·환경·기타"),
]


# ---------- 콘텐츠 키 ----------
def content_key() -> bytes | None:
    v = os.environ.get("RS_CONTENT_KEY", "").strip()
    if not v and KEY_FILE.exists():
        v = KEY_FILE.read_text().strip()
    return base64.b64decode(v) if v else None


def _seal(key: bytes, raw: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, gzip.compress(raw, 9), None)


def _open(key: bytes, blob: bytes) -> bytes:
    return gzip.decompress(AESGCM(key).decrypt(blob[:12], blob[12:], None))


# ---------- 원본 모으기 ----------
def read_sources(overlay: bool = True) -> dict | None:
    """지도 원본과 분석 글. 로컬 원본이 있으면 그것을, 없으면 암호화 묶음을 푼다.
    overlay=True면 주간 갱신(universe.py)이 정한 상장폐지 제거·신규 편입을 덧씌운다."""
    src = None
    if SRC_DIR.exists() and any(SRC_DIR.glob("*.html")):
        maps = {p.stem: p.read_text(encoding="utf-8") for p in SRC_DIR.glob("*.html")}
        ana = {p.stem: p.read_text(encoding="utf-8") for p in ANA_DIR.glob("*.md")} if ANA_DIR.exists() else {}
        src = {"maps": maps, "ana": ana}
    else:
        key = content_key()
        if PACK.exists() and key:
            src = json.loads(_open(key, PACK.read_bytes()))
    if src and overlay:
        src = apply_overlay(src, load_overlay())
    return src


# ---------- 주간 종목 변경분 ----------
# universe.py가 매주 토요일 정한 변경을 지도 원본 위에 덧씌운다. 원본(pack.enc)은 그대로 두므로
# 이 Mac에서 지도를 고쳐 다시 묶어도 주간 변경이 사라지지 않는다.
#   remove: {열쇠: {...}}  열쇠는 국내 종목코드, 해외는 Yahoo 티커
#   add:    [{"map": slug, "e": 지도 기업 항목, "p": 주가 항목(_d = 날짜 목록)}]
OVERLAY = ROOT / "industry" / "universe.enc"


def load_overlay(key: bytes | None = None) -> dict:
    key = key or content_key()
    if not key or not OVERLAY.exists():
        return {}
    try:
        return json.loads(_open(key, OVERLAY.read_bytes()))
    except Exception as e:
        print(f"주간 변경분을 열지 못해 원본 지도만 씁니다: {e}", file=sys.stderr)
        return {}


def save_overlay(ov: dict, key: bytes | None = None) -> None:
    key = key or content_key()
    OVERLAY.write_bytes(_seal(key, json.dumps(ov, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))


def co_key(e: dict) -> str:
    """지도 기업의 상장 식별자: 해외는 Yahoo 티커, 국내는 종목코드(비상장은 id)."""
    return e["id"] if _is_foreign(e) else (e.get("code") or e["id"])


def apply_overlay(src: dict, ov: dict) -> dict:
    rm, adds = set(ov.get("remove") or {}), ov.get("add") or []
    if not rm and not adds:
        return src
    dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))
    maps = {}
    for slug, html in src["maps"].items():
        sd, sp, st = _span(html, "D"), _span(html, "P"), _span(html, "DT")
        if not sd or not sp or not st:
            maps[slug] = html
            continue
        D, P, DT = sd[2], sp[2], st[2]
        keep = [e for e in D if co_key(e) not in rm]
        ids = {e["id"] for e in keep}
        mine = [a for a in adds if a.get("map") == slug and a["e"]["id"] not in ids and co_key(a["e"]) not in rm]
        if len(keep) == len(D) and not mine:
            maps[slug] = html
            continue
        for i in {e["id"] for e in D} - ids:
            P.pop(i, None)
        flat = bool(DT) and not isinstance(DT[0], list)
        for a in mine:
            keep.append(a["e"])
            p = dict(a.get("p") or {})
            d = p.pop("_d", None) or []
            if not p.get("c") or len(d) != len(p["c"]):
                continue  # 주가가 없으면 지도에 이름만 둔다
            if flat:
                # 날짜 목록이 하나뿐인 지도: 그 목록에 맞춰 빈 날은 앞 값으로 채운다
                m, c, last = dict(zip(d, p["c"])), [], None
                for day in DT:
                    last = m.get(day, last)
                    if last is not None:
                        c.append(last)
                if not c:
                    continue
                p["c"] = c
            else:
                k = next((i for i, L in enumerate(DT) if len(L) >= len(d) and L[-len(d):] == d), None)
                if k is None:
                    DT.append(d)
                    k = len(DT) - 1
                p["k"] = k
            P[a["e"]["id"]] = p
        for start, end, val in sorted([(sd[0], sd[1], dump(keep)), (sp[0], sp[1], dump(P)), (st[0], st[1], dump(DT))],
                                      reverse=True):
            html = html[:start] + val + html[end:]
        maps[slug] = html
    return {**src, "maps": maps}


def import_maps(folder: Path) -> None:
    SRC_DIR.mkdir(parents=True, exist_ok=True)
    for slug, title, _ in MAPS:
        f = folder / f"{title} 기업 지도.html"
        if f.exists():
            shutil.copyfile(f, SRC_DIR / f"{slug}.html")
            print(f"복사 {title} → {slug}.html")
        else:
            print(f"없음 {f.name}")


def pack() -> None:
    key = content_key()
    if not key:
        raise SystemExit(f"콘텐츠 키가 없습니다: {KEY_FILE}")
    src = read_sources(overlay=False)  # 주간 변경분은 universe.enc에 따로 둔다
    if not src or not src["maps"]:
        raise SystemExit("industry/src 에 지도 원본이 없습니다")
    raw = json.dumps(src, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    PACK.write_bytes(_seal(key, raw))
    print(f"묶음 저장: 지도 {len(src['maps'])}개, 분석 글 {len(src['ana'])}개, {PACK.stat().st_size/1e6:.1f}MB")


# ---------- 지도에서 기업 자료 뽑기 ----------
_dec = json.JSONDecoder()


def _js_value(html: str, name: str):
    i = html.find(f"const {name}=")
    if i < 0:
        return None
    return _dec.raw_decode(html, i + len(name) + 7)[0]


MKT = {"Y": "코스피", "K": "코스닥", "N": "비상장"}


# ---------- 지도 주가 매일 갱신 ----------
# 지도 원본의 P(종목별 1년 종가·52주 고저·시가총액)와 DT(날짜 목록)를 빌드 때 받은 최신 시세로 바꿔 쓴다.
# 해외 기업의 시가총액은 원화 환산값이라 주가 변화율과 환율 변화율을 함께 곱한다.
UNIT_FX = {"달러": "USD", "엔": "JPY", "유로": "EUR", "위안": "CNY", "홍콩달러": "HKD", "대만달러": "TWD",
           "스위스프랑": "CHF", "펜스": "GBP", "스웨덴크로나": "SEK", "루피": "INR", "덴마크크로네": "DKK",
           "싱가포르달러": "SGD", "호주달러": "AUD", "리얄": "SAR", "노르웨이크로네": "NOK", "즈워티": "PLN",
           "헤알": "BRL"}


FIN_FIELDS = ("r", "o", "p", "qr", "qo", "qp")


def _span(html: str, name: str):
    i = html.find(f"const {name}=")
    if i < 0:
        return None
    start = i + len(name) + 7
    obj, end = _dec.raw_decode(html, start)
    return start, end, obj


def _is_foreign(e: dict) -> bool:
    return e.get("kr") == 0


def price_targets(src: dict | None = None) -> tuple[set[str], set[str]]:
    """지도에 주가가 있는 (국내 종목코드, 해외 Yahoo 티커)."""
    src = src or read_sources() or {"maps": {}}
    kr, intl = set(), set()
    for html in src["maps"].values():
        d, p = _span(html, "D"), _span(html, "P")
        if not d or not p:
            continue
        for e in d[2]:
            if not p[2].get(e["id"]):
                continue
            if _is_foreign(e):
                intl.add(e["id"])
            else:
                kr.add(e.get("code") or e["id"])
    return kr, intl


def _rnd(v: float):
    r = round(float(v), 2)
    return int(r) if r == int(r) else r


def _fx_at(s, day: str):
    """day(YYYYMMDD) 또는 그 전 가장 가까운 날의 환율."""
    import pandas as pd
    s = s[s.index <= pd.Timestamp(day)]
    return float(s.iloc[-1]) if len(s) else None


def refresh_prices(html: str, px: dict) -> tuple[str, int]:
    """px = {"kr": 코드→OHLC, "krcap": 코드→시총(억원), "intl": 티커→OHLC, "fx": 통화→원화 환율 시계열}."""
    import pandas as pd
    sd, sp, st = _span(html, "D"), _span(html, "P"), _span(html, "DT")
    if not sd or not sp or not st or not st[2]:
        return html, 0
    D, P, DT = sd[2], sp[2], st[2]
    flat = not isinstance(DT[0], list)  # 보안 지도는 모든 종목이 날짜 목록 하나를 같이 쓴다
    if flat:
        DT = [DT]
        for p in P.values():
            p["k"] = 0
    n, done, latest, scaled = 0, set(), "", False
    old_cap = {k: v.get("cap") for k, v in P.items()}  # 요약 문장 숫자를 맞추는 데 쓴다
    for e in D:
        p = P.get(e["id"])
        if not p or not p.get("c") or e["id"] in done:  # 같은 기업이 지도에 두 번 나올 수 있다
            continue
        done.add(e["id"])
        foreign = _is_foreign(e)
        code = e["id"] if foreign else (e.get("code") or e["id"])
        d = (px.get("intl" if foreign else "kr") or {}).get(code)
        if d is None or len(d) < 2:
            continue
        old_dates = DT[p.get("k", 0)]
        last = d.index[-1]
        if last.strftime("%Y%m%d") < old_dates[-1]:
            continue  # 받은 시세가 지도보다 오래됐으면 그대로 둔다
        w = d[d.index > last - pd.DateOffset(years=1)]
        new = {"c": [_rnd(v) for v in w["Close"]]}
        # 고저가 없는 원본 항목은 1년 내내 거래정지였던 종목이다. 그 사이 값이 움직였으면 거래가 다시 된 것이다
        if p.get("hi") or w["High"].max() > w["Low"].min():
            new.update(hi=_rnd(w["High"].max()), hd=w["High"].idxmax().strftime("%Y%m%d"),
                       lo=_rnd(w["Low"].min()), ld=w["Low"].idxmin().strftime("%Y%m%d"))
        cap = None if foreign else (px.get("krcap") or {}).get(code)
        if not cap and p.get("cap") and p["c"][-1]:
            cap = p["cap"] * new["c"][-1] / p["c"][-1]
            fx = (px.get("fx") or {}).get(UNIT_FX.get(p.get("u") or "", ""))
            if foreign and fx is not None:
                a, b = _fx_at(fx, old_dates[-1]), _fx_at(fx, last.strftime("%Y%m%d"))
                if a and b:
                    cap *= b / a
        if foreign:
            # 실적(억원)도 시가총액과 같은 날 환율로 맞춘다. 원본 실적은 원본 날짜의 환율로 환산돼 있다
            ffx = (px.get("fx") or {}).get(e.get("fx") or "")
            if ffx is not None:
                a, b = _fx_at(ffx, old_dates[-1]), _fx_at(ffx, last.strftime("%Y%m%d"))
                if a and b and abs(b / a - 1) > 1e-6:
                    for f in FIN_FIELDS:
                        if isinstance(e.get(f), list):
                            e[f] = [None if v is None else round(v * b / a, 1) for v in e[f]]
                    scaled = True
        if cap:
            new["cap"] = round(cap)
        if p.get("u"):
            new["u"] = p["u"]
        new["_d"] = [x.strftime("%Y%m%d") for x in w.index]
        P[e["id"]] = new
        n += 1
        latest = max(latest, new["_d"][-1])
    if not n:
        return html, 0
    # 날짜 목록을 다시 모은다. 지도는 주가 길이가 날짜 목록보다 짧으면 1년 안에 상장한 종목으로 보므로,
    # 상장한 지 얼마 안 된 종목은 같은 시장의 더 긴 날짜 목록(끝부분이 같은 것)에 붙인다
    own = {k: tuple(p.pop("_d", None) or (DT[0][-len(p.get("c") or [0]):] if flat else DT[p.get("k", 0)]))
           for k, p in P.items()}
    longest = sorted(set(own.values()), key=len, reverse=True)
    if flat:
        # 날짜 목록이 하나뿐이라, 가장 긴 목록에 맞춰 중간에 빠진 날은 앞 값으로 채운다
        # 해외 종목은 거래일이 달라서, 날짜 목록은 국내 종목 중 가장 긴 것을 기준으로 삼는다
        kr_lists = [own[k] for k, p in P.items() if not p.get("u")]
        master = max(kr_lists, key=len) if kr_lists else longest[0]
        for k, p in P.items():
            t = own[k]
            if t and master[-len(t):] != t and p.get("c"):
                m = dict(zip(t, p["c"]))
                c, last = [], None
                for day in master:
                    last = m.get(day, last)
                    if last is not None:
                        c.append(last)
                p["c"] = c
            p.pop("k", None)
        dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))
        parts = [(sp[0], sp[1], dump(P)), (st[0], st[1], dump(list(master)))] + ([(sd[0], sd[1], dump(D))] if scaled else [])
        for start, end, val in sorted(parts, reverse=True):
            html = html[:start] + val + html[end:]
        return resum(restamp(html, latest), D, old_cap, P), n
    dts, idx = [], {}
    for k, p in P.items():
        t = own[k]
        key = next((L for L in longest if len(L) >= len(t) and L[-len(t):] == t), t) if t else t
        if key not in idx:
            idx[key] = len(dts)
            dts.append(list(key))
        p["k"] = idx[key]
    dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))
    parts = [(sp[0], sp[1], dump(P)), (st[0], st[1], dump(dts))] + ([(sd[0], sd[1], dump(D))] if scaled else [])
    for start, end, val in sorted(parts, reverse=True):
        html = html[:start] + val + html[end:]
    return resum(restamp(html, latest), D, old_cap, P), n


# 요약 문장의 '국내 상장사 시가총액 합계'에서 지도를 만들 때 직접 뺀 기업 (지도 slug 대신 문장 속 표현으로 찾는다)
SUM_EXCLUDE = {
    "함정을 짓는 조선사와 다른 사업이 본업인 회사를 빼면": ["HD현대중공업", "한화오션", "HJ중공업", "대한항공", "SNT모티브", "풍산"],
}


def _eok_text(v: float, whole: bool = False) -> str:
    """억원 값을 지도 요약 문장 표기로: 10조 이상·합계는 정수 조, 1조~10조는 소수 한 자리, 1조 미만은 억."""
    if v >= 1e5 or (whole and v >= 1e4):
        return f"{round(v / 1e4):,}조원"
    if v >= 1e4:
        return f"{v / 1e4:.1f}조원"
    return f"{round(v):,}억원"


def _num(txt: str, unit: str) -> float:
    x = float(txt.replace(",", ""))
    return x * 1e4 if unit == "조" else x


def resum(html: str, D: list, old_cap: dict, P: dict) -> str:
    """<p id="sum"> 요약 문장 속 시가총액·합계·비중을 새 시세로 바꾼다.
    원래 숫자가 지도 원본 시가총액으로 다시 계산되는 경우에만 바꾸고, 아니면 그대로 둔다."""
    import html as H
    m = re.search(r'(<p id="sum">)(.*?)(</p>)', html, re.S)
    if not m or not m.group(2).strip() or "<" in m.group(2):
        return html
    t = H.unescape(m.group(2))
    new_cap = {k: (v.get("cap") if isinstance(v, dict) else None) for k, v in P.items()}
    byname = {}
    for e in D:
        if old_cap.get(e["id"]) and new_cap.get(e["id"]):
            byname.setdefault(e["n"], e)

    # 1) 기업명(56조원), 기업명이 78조원, 기업명은 …
    def one(mo):
        e = byname.get(mo.group(1))
        if not e:
            return mo.group(0)
        old = old_cap[e["id"]]
        stated = _num(mo.group(3), mo.group(4))
        if abs(stated - old) > max(old * 0.06, 50):  # 원래 숫자가 원본 시총과 다르면 손대지 않는다
            return mo.group(0)
        return f"{mo.group(1)}{mo.group(2)}{_eok_text(new_cap[e['id']])}"

    names = sorted(byname, key=len, reverse=True)
    if names:
        pat = "(" + "|".join(re.escape(x) for x in names) + r")(\(|이 |가 |은 |는 )(\d[\d,]*(?:\.\d+)?)(조|억)원"
        t = re.sub(pat, one, t)

    # 2) 국내 상장사 시가총액은 모두 98조원이고 A, B, C 세 곳이 46%를 차지
    mo = re.search(r"시가총액은 모두 ([\d,]+)조원이고 (.+?) (두|세|네|다섯) 곳이 (\d+)%", t)
    if mo:
        stated_tot, stated_pct = int(mo.group(1).replace(",", "")), int(mo.group(4))
        top_names = mo.group(2).split(", ")
        seen, dom = set(), []
        for e in D:
            if e.get("kr") == 0 or e.get("m") in ("비상장", "N") or e["id"] in seen or not old_cap.get(e["id"]):
                continue
            seen.add(e["id"])
            dom.append(e)
        excl = set(re.findall(r"(\S+?)[을를] 뺀", t))
        for phrase, lst in SUM_EXCLUDE.items():
            if phrase in t:
                excl |= set(lst)
        for group in ([e for e in dom if e["n"] not in excl], dom):
            ids = {e["n"]: e["id"] for e in group}
            if not all(n in ids for n in top_names):
                continue
            o_tot = sum(old_cap[e["id"]] for e in group)
            o_top = sum(old_cap[ids[n]] for n in top_names)
            if round(o_tot / 1e4) != stated_tot or abs(round(o_top / o_tot * 100) - stated_pct) > 1:
                continue
            cap = lambda i: new_cap.get(i) or old_cap[i]
            n_tot = sum(cap(e["id"]) for e in group)
            n_top = sum(cap(ids[n]) for n in top_names)
            t = (t[:mo.start()] + f"시가총액은 모두 {round(n_tot / 1e4):,}조원이고 {mo.group(2)} {mo.group(3)} 곳이 "
                 f"{round(n_top / n_tot * 100)}%" + t[mo.end():])
            break
    return html[:m.start(2)] + t.replace("<", "&lt;").replace(">", "&gt;") + html[m.end(2):]


def restamp(html: str, day: str) -> str:
    """지도 안의 '언제 시세' 문구를 매일 갱신에 맞게 고친다. day = YYYYMMDD."""
    if not day:
        return html
    d = f"{int(day[:4])}년 {int(day[4:6])}월 {int(day[6:])}일"
    subs = [
        (r"(국내 )?주가와 시가총액은 네이버 금융의 [^.<]*?(종가|시세)입니다\.",
         lambda m: f"{m.group(1) or ''}주가와 시가총액은 네이버 금융의 {d} 종가이고 매일 장 마감 후 갱신합니다."),
        (r"해외는 야후 파이낸스[^.<]*?입니다\.",
         "해외는 야후 파이낸스의 거래소별 최근 종가입니다. 해외 시가총액은 지도를 만든 날 값에 그 뒤 주가와 환율 변화를 곱해 고칩니다."),
        (r"환율은 (1달러|1유로|100엔)", r"지도를 만든 날 환율은 \1"),
        (r"차트는 20\d\d년 \d{1,2}월 \d{1,2}일부터의 일별 종가", "차트는 최근 1년 일별 종가"),
        (r"고정된 값이라 자동으로 갱신되지 않습니다\.", "실적과 기업 설명은 작성일 기준입니다."),
        (r"시가총액입니다\(20\d\d년 [^)]*\)", f"시가총액입니다({d} 종가)"),
    ]
    for pat, rep in subs:
        html = re.sub(pat, rep, html)
    return html


def extract(slug: str, title: str, label: str, html: str) -> dict:
    zones = dict(re.findall(r'data-z="(\w+)"[^>]*>\s*<h3>([^<]+)</h3>', html))
    D = _js_value(html, "D") or []
    P = _js_value(html, "P") or {}
    DT = _js_value(html, "DT") or []
    key = re.search(r'<p class="key">(.*?)</p>', html, re.S)
    cos = []
    for e in D:
        m = MKT.get(e.get("m"), e.get("m") or "")
        kr = e.get("kr")
        if kr is None:
            kr = 1
        code = e.get("code") or ""
        c = {k: e.get(k) for k in ("id", "n", "z", "al", "k", "ceo", "est", "hq", "web", "d", "t", "st", "mix",
                                   "r", "o", "p", "qr", "qo", "qp", "hf") if e.get(k) not in (None, "", [])}
        c.update(code=code, m=m, kr=1 if kr else 0,
                 yl=e.get("yl") or ["2025", "2024", "2023"], ql=e.get("ql") or ["26.3분기", "25.3분기"])
        p = P.get(e["id"])
        if p and p.get("c"):
            s = p["c"]
            dts = DT[p.get("k", 0)] if DT and isinstance(DT[0], list) else DT
            px = {"cap": p.get("cap"), "now": s[-1], "u": p.get("u") or "원", "asof": dts[-1] if dts else None}
            if p.get("hi"):
                px.update(hi=p["hi"], lo=p["lo"], ret=round((s[-1] / s[0] - 1) * 100, 1) if s[0] else None)
            c["px"] = px
        cos.append(c)
    return {"slug": slug, "name": f"{title} 기업 지도", "label": label, "zones": zones, "cos": cos,
            "note": re.sub(r"<[^>]+>", "", key.group(1)) if key else ""}


# 지도 안에 넣는 코드: 기업 버튼을 누르면 바깥 페이지에 알리고, 높이를 맞추며, 지도 자체의 하단 상세 칸은 숨긴다
INJECT = """<style>#dock,.dock{display:none!important}body{padding-bottom:8px}</style>
<script>(()=>{const send=m=>parent.postMessage(Object.assign({rsind:1},m),'*');
addEventListener('click',e=>{const b=e.target.closest('button[data-id]');if(b)send({id:b.dataset.id})},true);
const h=()=>send({h:Math.ceil(document.documentElement.scrollHeight)});
addEventListener('load',h);new ResizeObserver(h).observe(document.documentElement);})()</script>"""


def build_outputs(px: dict | None = None, src: dict | None = None) -> tuple[list[dict], dict[str, bytes], bytes | None] | None:
    """(탭 목록, slug→지도 묶음 JSON, 분석 글 JSON). px가 있으면 지도 주가를 그 시세로 갱신한다."""
    src = src or read_sources()
    if not src:
        return None
    index, files = [], {}
    for slug, title, label in MAPS:
        html = src["maps"].get(slug)
        if not html:
            continue
        if px:
            try:
                html, _ = refresh_prices(html, px)
            except Exception as e:  # 시세 갱신이 안 되면 지도 원본 값을 그대로 쓴다
                print(f"{slug} 주가 갱신 실패: {e}", file=sys.stderr)
        meta = extract(slug, title, label, html)
        page = html.replace("</body>", INJECT + "</body>") if "</body>" in html else html + INJECT
        meta["html"] = page
        files[slug] = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        index.append({"slug": slug, "label": label, "name": meta["name"], "n": len(meta["cos"]),
                      "a": sum(1 for c in meta["cos"] if (c.get("code") if c.get("kr") else c.get("id")) in src["ana"]),
                      # 업종 분석 탭 검색용: [id, 이름, 종목코드, 시장]
                      "co": [[c["id"], c["n"], c.get("code") or "", c.get("m") or ""] for c in meta["cos"]]})
    ana = json.dumps(src["ana"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return index, files, ana


def check() -> None:
    out = build_outputs()
    if not out:
        raise SystemExit("원본도 묶음도 없습니다")
    index, files, _ = out
    for it in index:
        m = json.loads(files[it["slug"]])
        nz = sum(1 for c in m["cos"] if c["z"] not in m["zones"])
        print(f"{it['label']:<12} 기업 {it['n']:>4}  분석 글 {it['a']:>3}  분야 {len(m['zones'])}  분야 이름 못 찾음 {nz}")
    missing = [t for s, t, _ in MAPS if s not in {i["slug"] for i in index}]
    if missing:
        print("빠진 지도:", ", ".join(missing))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "import":
        import_maps(Path(sys.argv[2]).expanduser())
    elif cmd == "pack":
        pack()
    elif cmd == "check":
        check()
    else:
        print(__doc__)
