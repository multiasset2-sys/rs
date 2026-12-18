"""종목정리 탭: 종목 목록과 글(종목 분석·콜 정리)을 이 저장소가 갖고, 재무·시세·공시는 직접 받아 온다.

2026-12-13까지는 종목 트래커(별도 사이트)에서 받아 왔다. 그날 자료를 한 번 복사해 온 뒤로는 따로 간다.

  stocks/pack.enc   종목 목록, 종목 분석, 콜 정리, 직접 입력한 값 (콘텐츠 키로 암호화, 커밋함)
  stocks/seed.enc   처음 복사해 온 재무 자료(사이트에 올려 둔 누적 자료를 못 읽을 때만 쓴다)
  stocks/           수집기(Node). 트래커의 수집·계산 코드를 복사한 것이라 숫자 기준이 같다
  st/_state.bin     받아서 쌓아 둔 재무·공시 자료. 사이트에만 올리고(콘텐츠 키로 암호화) 다음 실행 때 이어 쓴다

저장소가 공개라 글과 목록을 평문으로 올리지 않는다. 키: RS_CONTENT_KEY 또는 ~/.config/rs-dashboard/content.key
수집에 쓰는 값(DART_API_KEY, SEC_USER_AGENT): 환경변수 또는 ~/.config/rs-dashboard/stocks.env

  python stocks.py list                              등록 종목
  python stocks.py probe NVDA                        등록 전에 자료가 받아지는지 확인
  python stocks.py add NVDA --name 엔비디아 --path "반도체>GPU"
  python stocks.py remove NVDA
  python stocks.py move NVDA --path "반도체>AI" [--name 새이름]
  python stocks.py analysis NVDA 글.md               종목 분석 글 넣기(파일 대신 - 면 지운다)
  python stocks.py calls NVDA                        콜 목록과 정리 여부(마지막으로 받아 둔 자료 기준)
  python stocks.py call NVDA "FY2027 Q2" --management 경영진.md --qa 질의.md [--source-url 주소 --source-name 이름]
  python stocks.py ingest                            예약 작업이 올린 콜 정리(stocks/inbox)를 묶음에 합친다
  python stocks.py collect [폴더]                    받아서 화면 값 만들기(확인용. 폴더를 주면 거기에 쓴다)
  python stocks.py import-tracker                    종목 트래커에서 자료를 통째로 복사해 온다(처음 한 번)
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote

from industry import KEY_FILE, _open, _seal, content_key

log = logging.getLogger("stocks")

ROOT = Path(__file__).resolve().parent
APP = ROOT / "stocks"
PACK = APP / "pack.enc"
SEED = APP / "seed.enc"
ENV_FILE = KEY_FILE.with_name("stocks.env")
ENV_KEYS = ("DART_API_KEY", "SEC_USER_AGENT")
SYMBOL = re.compile(r"^[A-Z0-9.\-]{1,15}$")
LIST_FILE = "_list"    # 종목 표와 실적 일정
STATE_FILE = "_state"  # 누적 자료(사이트에만 둔다)
CONTENT = ("stocks", "analysis:", "callnotes:", "manual:")   # 묶음(pack.enc)에 두는 문서
STATE = ("snapshot:", "filings:", "sec:", "dart:", "earnings:")  # 받아서 쌓는 문서
TIMEOUT = 15 * 60
INBOX = APP / "inbox"
PENDING_FILE = "_pending"  # 정리가 비어 있는 최근 콜(예약 작업이 읽는다. stock_calls.py)
PENDING_DAYS = 21
QKEY = "quarter:"      # Yahoo 목록에 오르기 전에 정리한 콜은 주소 대신 "quarter:FY2027 Q1" 로 둔다


# ---------------------------------------------------------------- 묶음
def _key() -> bytes:
    key = content_key()
    if not key:
        raise SystemExit(f"콘텐츠 키가 없습니다: RS_CONTENT_KEY 또는 {KEY_FILE}")
    return key


def _dump(docs: dict) -> bytes:
    return json.dumps({"v": 1, "docs": docs}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def read_docs(path: Path, key: bytes | None = None) -> dict[str, object]:
    key = key or content_key()
    if not key or not path.exists():
        return {}
    return json.loads(_open(key, path.read_bytes()))["docs"]


def write_pack(docs: dict, key: bytes | None = None) -> None:
    docs = {k: v for k, v in sorted(docs.items()) if k.startswith(CONTENT)}
    PACK.write_bytes(_seal(key or _key(), _dump(docs)))


def state_blob(docs: dict, key: bytes) -> bytes:
    return _seal(key, _dump({k: v for k, v in docs.items() if k.startswith(STATE)}))


def open_state(blob: bytes, key: bytes) -> dict:
    return json.loads(_open(key, blob))["docs"]


# ---------------------------------------------------------------- 수집기 실행
_name = lambda key: quote(key, safe="-_.!~*'()") + ".json"   # 수집기 store.ts 의 encodeURIComponent 와 같다


def _env() -> dict[str, str]:
    env = dict(os.environ)
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() in ENV_KEYS and v.strip() and not env.get(k.strip()):
                env[k.strip()] = v.strip()
    return env


def _node(args: list[str], data_dir: Path | None = None, timeout: int = TIMEOUT) -> str:
    if not (APP / "node_modules").exists():
        raise RuntimeError("수집기가 설치되지 않았습니다: (cd stocks && npm ci)")
    env = _env()
    if data_dir:
        env["STOCKS_DATA_DIR"] = str(data_dir)
    res = subprocess.run(["npx", "--no-install", "tsx", "run.ts", *args], cwd=APP, env=env, capture_output=True, text=True, timeout=timeout)
    for line in res.stderr.strip().splitlines()[-40:]:
        log.info("  %s", line[:200])
    if res.returncode != 0:
        raise RuntimeError("수집기가 실패했습니다")
    return res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ""


def pending_calls(docs: dict, state: dict) -> list[dict]:
    """최근에 열렸는데 정리가 없는 콜."""
    since = time.time() - PENDING_DAYS * 86400
    out = []
    for s in docs.get("stocks", []):
        notes = docs.get(f"callnotes:{s['symbol']}") or {}
        for c in (state.get(f"snapshot:{s['symbol']}") or {}).get("calls", []):
            if c["url"] not in notes and QKEY + c["quarter"] not in notes and datetime.fromisoformat(c["date"].replace("Z", "+00:00")).timestamp() >= since:
                out.append({"symbol": s["symbol"], "name": s["name"], "quarter": c["quarter"], "date": c["date"], "url": c["url"]})
    return sorted(out, key=lambda c: c["date"])


def watch_calls(docs: dict, state: dict) -> list[dict]:
    """종목마다 이미 아는 콜(분기, 날짜). 예약 작업이 원문 출처에서 이보다 새 콜을 직접 찾는 데 쓴다."""
    out = []
    for s in docs.get("stocks", []):
        known = {c["quarter"]: c["date"] for c in (state.get(f"snapshot:{s['symbol']}") or {}).get("calls", [])}
        for k, n in (docs.get(f"callnotes:{s['symbol']}") or {}).items():
            if k.startswith(QKEY) and n.get("date"):
                known.setdefault(k[len(QKEY):], n["date"])
        out.append({"symbol": s["symbol"], "name": s["name"], "known": sorted(known.items(), key=lambda x: x[1], reverse=True)[:6]})
    return out


def collect(state: dict | None = None, key: bytes | None = None) -> tuple[dict[str, bytes], bytes, dict] | None:
    """(화면 파일 이름 → JSON 바이트, 다음에 이어 쓸 누적 자료 묶음, 예약 작업이 읽을 콜 목록). 묶음이나 키가 없으면 None.
    state: 지난 실행의 누적 자료. 없으면 처음 복사해 둔 자료(seed.enc)에서 시작한다."""
    key = key or content_key()
    docs = read_docs(PACK, key)
    if not key or not docs.get("stocks"):
        return None
    if state is None:
        state = read_docs(SEED, key)
        log.info("종목정리: 누적 자료가 없어 처음 복사해 둔 자료에서 시작 (%d개)", len(state))
    with tempfile.TemporaryDirectory(prefix="rs-stocks-") as tmp:
        data, out = Path(tmp) / "data", Path(tmp) / "out"
        data.mkdir()
        for k, v in {**state, **docs}.items():
            if k.startswith(CONTENT + STATE):
                (data / _name(k)).write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
        summary = json.loads(_node(["collect", str(out)], data))
        log.info("종목정리 수집: %d종목, 새로 받지 못함 %s, 상세 없음 %s, 일정 %s", summary["stocks"],
                 summary["refreshFailed"] or "없음", summary["noDetail"] or "없음", "갱신" if summary["calendar"] else "지난 것")
        if len(summary["refreshFailed"]) > summary["stocks"] // 2:
            raise RuntimeError("종목 절반 이상을 새로 받지 못했습니다")
        files = {p.stem: p.read_bytes() for p in out.glob("*.json")}
        new_state = {unquote(p.name[:-5]): json.loads(p.read_text(encoding="utf-8")) for p in data.glob("*.json")}
    if LIST_FILE not in files:
        raise RuntimeError("종목 표가 만들어지지 않았습니다")
    return files, state_blob(new_state, key), {"pending": pending_calls(docs, new_state), "watch": watch_calls(docs, new_state)}


# ---------------------------------------------------------------- 고치기
def _stocks(docs: dict) -> list[dict]:
    return docs.setdefault("stocks", [])


def _find(docs: dict, symbol: str) -> dict:
    for s in _stocks(docs):
        if s["symbol"] == symbol:
            return s
    raise SystemExit(f"등록되지 않은 종목입니다: {symbol}")


def _path(text: str | None) -> list[str]:
    return [p.strip()[:30] for p in re.split(r"[>›]", text or "") if p.strip()][:4]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _opt(args: list[str], name: str) -> str | None:
    if name in args:
        i = args.index(name)
        if i + 1 >= len(args):
            raise SystemExit(f"{name} 뒤에 값이 필요합니다")
        value = args[i + 1]
        del args[i:i + 2]
        return value
    return None


def _text(path: str | None) -> str:
    return Path(path).read_text(encoding="utf-8").strip() if path else ""


def latest_state(key: bytes) -> dict:
    """사이트에 올라가 있는 누적 자료(콜 목록을 볼 때 쓴다). 없으면 처음 복사해 둔 자료."""
    import requests
    from build import SITE_URL, UA
    try:
        r = requests.get(f"{SITE_URL}st/{STATE_FILE}.bin?t={int(time.time())}", headers=UA, timeout=30)
        r.raise_for_status()
        return open_state(r.content, key)
    except Exception:
        return read_docs(SEED, key)


def main(argv: list[str]) -> None:
    cmd, args = (argv[0] if argv else ""), argv[1:]
    if cmd == "probe" and len(args) == 1:
        print(_node(["probe", args[0].upper()], timeout=180))
        return
    if cmd == "collect" and len(args) <= 1:
        key = _key()
        got = collect(latest_state(key), key)
        if not got:
            raise SystemExit("묶음(stocks/pack.enc)에 종목이 없습니다")
        files, state, pending = got
        listing = json.loads(files[LIST_FILE])
        print("정리가 비어 있는 최근 콜:", ", ".join(f"{c['symbol']} {c['quarter']}" for c in pending["pending"]) or "없음")
        print(f"종목 {len(listing['stocks'])}개 · 상세 {len(files) - 1}개 · 화면 값 {sum(map(len, files.values())) / 1e6:.1f}MB · 누적 자료 {len(state) / 1e6:.1f}MB(암호화)")
        if args:
            out = Path(args[0]); out.mkdir(parents=True, exist_ok=True)
            for name, raw in files.items():
                (out / f"{name}.json").write_bytes(raw)
            (out / f"{STATE_FILE}.bin").write_bytes(state)
        return

    key = _key()
    docs = read_docs(PACK, key)
    if cmd == "list" and not args:
        for s in _stocks(docs):
            notes = docs.get(f"callnotes:{s['symbol']}") or {}
            print(f"{s['symbol']:10s} {s['name']:16s} {' › '.join(s['path']) or '미분류':22s} 분석 {'있음' if (docs.get('analysis:' + s['symbol']) or {}).get('markdown') else '없음'} · 콜 정리 {len(notes)}건")
        print(f"모두 {len(_stocks(docs))}종목")
        return
    if cmd == "calls" and len(args) == 1:
        symbol = args[0].upper(); _find(docs, symbol)
        notes = docs.get(f"callnotes:{symbol}") or {}
        snap = latest_state(key).get(f"snapshot:{symbol}") or {}
        for c in snap.get("calls", []):
            print(f"{c['quarter']:12s} {c['date'][:10]}  {'정리됨' if c['url'] in notes else '정리 전'}  {c['url']}")
        return

    if cmd == "add" and args:
        symbol = args[0].upper(); rest = args[1:]
        name, path = _opt(rest, "--name"), _path(_opt(rest, "--path"))
        if rest or not SYMBOL.match(symbol):
            raise SystemExit("사용법: add 심볼 --name 이름 --path \"분류>하위 분류\"")
        if any(s["symbol"] == symbol for s in _stocks(docs)):
            raise SystemExit(f"이미 등록된 종목입니다: {symbol}")
        try:  # 자료가 받아지는 종목만 넣는다
            found = json.loads(_node(["probe", symbol], timeout=180))
        except RuntimeError:
            raise SystemExit(f"자료를 받지 못해 추가하지 않았습니다: {symbol} (심볼을 확인하세요. 한국 종목은 005930.KS, 코스닥은 .KQ)")
        _stocks(docs).append({"symbol": symbol, "name": (name or found["name"])[:60], "path": path, "addedAt": _now()})
        print(f"추가 {symbol} {name or found['name']} · {found['exchange']} · 재무 출처 {found['financialsSource']} · 분기 {found['quarters']}개 · 콜 {found['calls']}건")
    elif cmd == "remove" and len(args) == 1:
        symbol = args[0].upper(); _find(docs, symbol)
        docs["stocks"] = [s for s in _stocks(docs) if s["symbol"] != symbol]
        for prefix in ("analysis:", "callnotes:", "manual:"):
            docs.pop(prefix + symbol, None)
        print(f"삭제 {symbol} (글도 함께 지웠습니다)")
    elif cmd == "move" and args:
        symbol = args[0].upper(); rest = args[1:]; stock = _find(docs, symbol)
        name, path = _opt(rest, "--name"), _opt(rest, "--path")
        if rest or (name is None and path is None):
            raise SystemExit("사용법: move 심볼 [--name 이름] [--path \"분류>하위 분류\"]")
        if name:
            stock["name"] = name[:60]
        if path is not None:
            stock["path"] = _path(path)
        print(f"변경 {symbol} {stock['name']} · {' › '.join(stock['path']) or '미분류'}")
    elif cmd == "analysis" and len(args) == 2:
        symbol = args[0].upper(); _find(docs, symbol)
        if args[1] == "-":
            docs.pop(f"analysis:{symbol}", None); print(f"종목 분석 삭제 {symbol}")
        else:
            md = _text(args[1])
            if len(md) < 200:
                raise SystemExit("글이 너무 짧습니다(200자 미만)")
            docs[f"analysis:{symbol}"] = {"markdown": md, "updatedAt": _now()}
            print(f"종목 분석 저장 {symbol} · {len(md):,}자")
    elif cmd == "call" and len(args) >= 2:
        symbol, which, rest = args[0].upper(), args[1], args[2:]; _find(docs, symbol)
        management, qa = _text(_opt(rest, "--management")), _text(_opt(rest, "--qa"))
        source_url, source_name = _opt(rest, "--source-url"), _opt(rest, "--source-name")
        if rest:
            raise SystemExit(f"알 수 없는 옵션: {rest}")
        calls = (latest_state(key).get(f"snapshot:{symbol}") or {}).get("calls", [])
        hit = [c for c in calls if which in (c["url"], c["quarter"])]
        if len(hit) != 1:
            raise SystemExit(f"콜을 찾지 못했습니다: {which} (python stocks.py calls {symbol} 로 확인)")
        notes = docs.setdefault(f"callnotes:{symbol}", {})
        if not management and not qa:
            notes.pop(hit[0]["url"], None); print(f"콜 정리 삭제 {symbol} {hit[0]['quarter']}")
        else:
            note = {"management": management, "qa": qa, "updatedAt": _now()}
            if source_url:
                if not re.match(r"^https://", source_url):
                    raise SystemExit("원문 주소는 https:// 로 시작해야 합니다")
                note["sourceUrl"] = source_url
            if source_name:
                note["sourceName"] = source_name[:40]
            notes[hit[0]["url"]] = note
            print(f"콜 정리 저장 {symbol} {hit[0]['quarter']} · 경영진 {len(management):,}자 · Q&A {len(qa):,}자")
    elif cmd == "ingest" and not args:
        if not ingest(docs):
            return
    elif cmd == "import-tracker" and not args:
        import_tracker(key)
        return
    else:
        raise SystemExit(__doc__)
    write_pack(docs, key)
    print(f"묶음 저장: stocks/{PACK.name} ({PACK.stat().st_size / 1e3:.0f}KB) — 커밋해서 올리면 사이트에 반영됩니다")


# ---------------------------------------------------------------- 예약 작업이 올린 콜 정리 합치기
def ingest(docs: dict) -> int:
    """stocks/inbox/*.enc(공개 키로 암호화된 콜 정리)를 풀어 묶음에 넣고 inbox 를 비운다. 이미 있는 정리는 덮어쓰지 않는다."""
    from telegram import open_private, private_key
    files = sorted(INBOX.glob("*.enc")) if INBOX.exists() else []
    if not files:
        print("새 콜 정리 없음")
        return 0
    priv, added = private_key(), 0
    for f in files:
        try:
            n = json.loads(open_private(priv, f.read_bytes()))
            symbol, url = n["symbol"], n["url"]
            management, qa = str(n["management"]).strip(), str(n.get("qa", "")).strip()
            source_url, source_name = str(n.get("sourceUrl", "")), str(n.get("sourceName", ""))[:40]
            if not any(s["symbol"] == symbol for s in _stocks(docs)):
                raise ValueError("등록되지 않은 종목")
            early = re.fullmatch(QKEY + r"FY\d{4} Q\d", url) is not None
            if early:
                datetime.fromisoformat(str(n["date"]).replace("Z", "+00:00"))
            elif not url.startswith(f"https://finance.yahoo.com/quote/{symbol}/"):
                raise ValueError("이 종목의 콜 주소가 아님")
            if not 200 <= len(management) <= 20000 or len(qa) > 20000:
                raise ValueError("본문 길이가 맞지 않음")
            if source_url and not re.match(r"^https://[^\s]{1,300}$", source_url):
                raise ValueError("출처 주소 형식이 맞지 않음")
            notes = docs.setdefault(f"callnotes:{symbol}", {})
            if url in notes:
                print("이미 정리가 있어 넣지 않음")
            else:
                notes[url] = {"management": management, "qa": qa, "updatedAt": _now(),
                              **({"sourceUrl": source_url} if source_url else {}), "sourceName": source_name or "자동 정리",
                              **({"date": str(n["date"])} if early else {})}
                added += 1
        except Exception as e:  # 한 건이 잘못돼도 나머지는 넣는다. 종목 이름은 기록에 남기지 않는다
            print(f"넣지 못함({f.name}): {type(e).__name__} {str(e)[:60]}")
        f.unlink()
    print(f"콜 정리 {added}건 추가")
    return 1


# ---------------------------------------------------------------- 처음 한 번: 종목 트래커에서 복사
def import_tracker(key: bytes) -> None:
    """종목 트래커의 읽기 전용 내보내기 주소에서 문서 원본을 받아 pack.enc 와 seed.enc 를 만든다."""
    import requests
    token_file = KEY_FILE.with_name("stocks.token")
    token = os.environ.get("RS_STOCKS_TOKEN", "").strip() or (token_file.read_text().strip() if token_file.exists() else "")
    if not token:
        raise SystemExit(f"내보내기 키가 없습니다: {token_file}")
    url = "https://jastock.vercel.app/api/ingest/export"
    session = requests.Session(); session.headers["Authorization"] = f"Bearer {token}"

    def get(raw: str) -> dict:
        r = session.get(url, params={"raw": raw}, timeout=120)
        r.raise_for_status()
        return r.json()

    listing = get("_list")
    stocks = listing["stocks"]
    if not stocks or any(not SYMBOL.match(s["symbol"]) for s in stocks):
        raise SystemExit("종목 목록을 받지 못했습니다")
    docs: dict = {"stocks": stocks}
    if listing.get("calendar"):
        docs["earnings:calendar"] = listing["calendar"]
    with ThreadPoolExecutor(4) as ex:
        for s, got in zip(stocks, ex.map(lambda s: get(s["symbol"]), stocks)):
            for prefix in ("snapshot", "analysis", "callnotes", "manual", "filings"):
                if got.get(prefix):
                    docs[f"{prefix}:{s['symbol']}"] = got[prefix]
    count = lambda p: sum(k.startswith(p) for k in docs)
    if count("snapshot:") < len(stocks) * 0.9:
        raise SystemExit(f"재무 자료가 너무 적습니다 ({count('snapshot:')}/{len(stocks)})")
    write_pack(docs, key)
    SEED.write_bytes(state_blob(docs, key))
    print(f"복사: 종목 {len(stocks)} · 재무 {count('snapshot:')} · 종목 분석 {count('analysis:')} · 콜 정리 {count('callnotes:')}종목 · 직접 입력 {count('manual:')}")
    print(f"저장: {PACK.name} {PACK.stat().st_size / 1e3:.0f}KB, {SEED.name} {SEED.stat().st_size / 1e3:.0f}KB")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main(sys.argv[1:])
