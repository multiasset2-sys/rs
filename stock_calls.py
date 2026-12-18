"""종목정리 탭: 새 실적발표 콜 정리. 클라우드 예약 작업(Claude)이 stocks/RUN_CALLS.md 를 따라 돌린다.

  python3 stock_calls.py prepare        정리가 비어 있는 최근 콜을 찾아 원문을 받아 둔다(작업 폴더는 저장소 밖)
  python3 stock_calls.py check <폴더>   쓴 글 점검
  python3 stock_calls.py finish <폴더>  암호화해서 claude/calls-… 가지에 올린다(워크플로가 묶음에 합친다)

이 Mac의 보조 작업(stocks/RUN_CALLS_YAHOO.md): 위 출처에 원문이 없는 콜만, Claude 앱의 브라우저로 Yahoo Finance 원문을 읽어 정리한다.
  python stock_calls.py yahoo-list            대상 콜과 열어 볼 주소, 작업 폴더
  python stock_calls.py yahoo-finish <폴더>   묶음(stocks/pack.enc)에 바로 넣고 main 에 올린다

어떤 콜이 비어 있는지는 사이트 빌드가 st/_pending.bin 으로 올려 둔다(RS_CALLS_KEY 로 암호화. 종목 목록을 공개하지 않으려는 것).
같은 파일에 종목마다 이미 아는 콜도 들어 있어서, prepare 가 원문 출처의 목록을 직접 보고 그보다 새 콜을 찾는다
(새벽에 열린 미국 콜을 그날 아침에 정리하려는 것. 이런 콜은 Yahoo 주소가 아직 없어 "quarter:FY2027 Q1" 로 올린다).
원문은 stockanalysis.com 의 공개 원문 페이지에서 받는다. 받지 못한 콜은 건너뛰고 다음 실행에서 다시 본다.
정리 글은 공개 키(telegram/pub.pem)로 암호화하므로 이 작업은 새 글을 넣을 수만 있고 기존 글은 읽지 못한다.
"""
from __future__ import annotations

import gzip
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INBOX = ROOT / "stocks" / "inbox"
SITE = "https://multiasset2-sys.github.io/rs/"
SOURCE = "https://stockanalysis.com"
SOURCE_NAME = "stockanalysis.com"
UA = {"User-Agent": "rs-dashboard call reader (personal research)"}
KEY_FILE = Path.home() / ".config" / "rs-dashboard" / "calls.key"
MAX_CALLS = 6          # 한 번에 다루는 콜 수
DATE_SLACK_DAYS = 10   # 콜 날짜와 원문 날짜가 이보다 벌어지면 다른 콜로 본다
MIN_TRANSCRIPT = 8000  # 이보다 짧은 원문은 온전하지 않은 것으로 본다
MAX_CHARS = 20000
YAHOO_AFTER_DAYS = 3   # 콜이 열린 지 이만큼 지나도 원문 출처에 없으면 이 Mac의 보조 작업이 Yahoo 에서 읽는다
YAHOO_MAX = 4
NEW_CALL_DAYS = 7      # 원문 출처에서 직접 찾는 새 콜은 이 안에 열린 것만
QUIET_DAYS = 60        # 마지막 콜이 이보다 가까운 종목은 새 분기 콜이 있을 수 없으니 목록을 열어 보지 않는다
EXCHANGES = {"KS": "krx", "KQ": "krx", "T": "tyo"}
MONTHS = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}


def calls_key() -> bytes | None:
    text = os.environ.get("RS_CALLS_KEY", "").strip() or (KEY_FILE.read_text().strip() if KEY_FILE.exists() else "")
    return bytes.fromhex(text) if text else None


def seal(key: bytes, raw: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, gzip.compress(raw, 9), None)


def unseal(key: bytes, blob: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return gzip.decompress(AESGCM(key).decrypt(blob[:12], blob[12:], None))


class FetchError(Exception):
    def __init__(self, code: int, detail: str = ""):
        super().__init__(f"HTTP {code}" if code else f"연결 실패 {detail}")
        self.code = code


def fetch(url: str, timeout: int = 30) -> bytes:
    """curl 로 받는다(파이썬 urllib 은 인증서 묶음이 없는 설치본이나 보안 프록시 뒤에서 실패하는 일이 있다)."""
    err = FetchError(0)
    for attempt in (1, 2, 3):
        r = subprocess.run(["curl", "-sS", "-L", "--max-time", str(timeout), "-A", UA["User-Agent"], "-w", "\n%{http_code}", url], capture_output=True)
        body, _, code = r.stdout.rpartition(b"\n")
        if r.returncode == 0 and code == b"200":
            return body
        err = FetchError(int(code or 0)) if r.returncode == 0 else FetchError(0, r.stderr.decode("utf-8", "replace").strip()[:80])
        if r.returncode == 0 and not (code == b"429" or code.startswith(b"5")):
            break
        time.sleep(2 * attempt)
    raise err


# ---------------------------------------------------------------- 원문 찾기
def listing_url(symbol: str) -> str:
    code, _, suffix = symbol.partition(".")
    if suffix:
        if suffix not in EXCHANGES:
            raise LookupError(f"원문 출처에 없는 거래소(.{suffix})")
        return f"{SOURCE}/quote/{EXCHANGES[suffix]}/{code}/transcripts/"
    return f"{SOURCE}/stocks/{code.lower()}/transcripts/"


def find_transcript(symbol: str, quarter: str, date: str) -> str:
    """콜(분기 'FY2027 Q2', 날짜)에 맞는 원문 페이지 주소."""
    m = re.fullmatch(r"FY(\d{4}) Q(\d)", quarter)
    if not m:
        raise LookupError(f"분기 표기를 읽지 못함: {quarter}")
    page = fetch(listing_url(symbol)).decode("utf-8", "replace")
    hit = re.search(rf'href="(/[^"]*/transcripts/\d+-q{m.group(2)}-{m.group(1)}/)"', page)
    if not hit:
        raise LookupError("원문이 아직 올라오지 않음")
    # 목록의 "Earnings Call: Q4 2026 Sep 30, 2026" 에서 날짜를 읽어 같은 콜인지 확인한다
    near = re.sub(r"<[^>]+>", " ", page[hit.end():hit.end() + 1500])
    d = re.search(r"([A-Z][a-z]{2}) (\d{1,2}), (\d{4})", near)
    if d and d.group(1) in MONTHS:
        listed = datetime(int(d.group(3)), MONTHS[d.group(1)], int(d.group(2)), tzinfo=timezone.utc)
        call = datetime.fromisoformat(date.replace("Z", "+00:00"))
        if abs((listed - call).days) > DATE_SLACK_DAYS:
            raise LookupError(f"같은 분기 표기지만 날짜가 다름({listed:%Y-%m-%d})")
    return SOURCE + hit.group(1)


def discover(watch: list[dict], pending: list[dict]) -> tuple[list[dict], list[str]]:
    """사이트 빌드가 아직 모르는 새 콜을 원문 출처의 목록에서 직접 찾는다. (찾은 콜, 확인하지 못한 종목 안내)"""
    now, found, notes = datetime.now(timezone.utc), [], []
    when = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
    waiting = {c["symbol"] for c in pending}
    for w in watch:
        known = [(q, when(d)) for q, d in w.get("known", [])]
        if not known or w["symbol"] in waiting or any((now - d).days < QUIET_DAYS for _, d in known):
            continue
        try:
            page = fetch(listing_url(w["symbol"])).decode("utf-8", "replace")
        except LookupError:
            continue
        except FetchError as e:
            if e.code != 404:
                notes.append(f"{w['symbol']}: 새 콜 확인 실패({e})")
            continue
        finally:
            time.sleep(1)
        # 목록은 최근 것부터다. 맨 위의 분기 실적 콜 하나만 본다("-post-call" 같은 꼬리가 붙은 것은 정규식에 걸리지 않는다)
        hit = re.search(r'href="(/[^"]*/transcripts/\d+-q(\d)-(\d{4})/)"', page)
        if not hit:
            continue
        quarter = f"FY{hit.group(3)} Q{hit.group(2)}"
        d = re.search(r"([A-Z][a-z]{2}) (\d{1,2}), (\d{4})", re.sub(r"<[^>]+>", " ", page[hit.end():hit.end() + 1500]))
        if not d or d.group(1) not in MONTHS:
            continue
        listed = datetime(int(d.group(3)), MONTHS[d.group(1)], int(d.group(2)), tzinfo=timezone.utc)
        if not -2 <= (now - listed).days <= NEW_CALL_DAYS:
            continue
        # 분기 표기가 달라도 날짜가 가까우면 이미 아는 콜이다
        if any(q == quarter or abs((listed - kd).days) <= DATE_SLACK_DAYS for q, kd in known):
            continue
        found.append({"symbol": w["symbol"], "name": w["name"], "quarter": quarter, "date": listed.strftime("%Y-%m-%dT00:00:00.000Z"),
                      "url": f"quarter:{quarter}", "source": SOURCE + hit.group(1)})
    return found, notes


def read_transcript(url: str) -> str:
    """원문 페이지 → '말한 사람(직함)\\n발언' 글."""
    page = fetch(url).decode("utf-8", "replace")
    start = page.find('id="transcript-panel-full"')
    if start < 0:
        raise LookupError("원문 영역을 찾지 못함(페이지 구조가 바뀌었을 수 있음)")
    text = lambda s: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()
    out = []
    for block in page[start:].split('<div class="border-t border-sharp pt-5')[1:]:
        head = re.search(r'<div class="text-lg font-bold[^"]*">(.*?)</div>', block, re.S)
        if not head:
            continue
        rest = block[head.end():]
        paras = [text(p) for p in re.findall(r"<p\b[^>]*>(.*?)</p>", rest, re.S)]
        role = text(rest[:rest.find("<p")]) if "<p" in rest else ""
        body = "\n".join(p for p in paras if p)
        if body:
            out.append(f"## {text(head.group(1))}{f' ({role})' if role and len(role) < 120 else ''}\n{body}")
    doc = "\n\n".join(out)
    if len(doc) < MIN_TRANSCRIPT:
        raise LookupError(f"원문이 너무 짧음({len(doc):,}자). 요약본만 공개됐을 수 있음")
    return doc


# ---------------------------------------------------------------- 명령
def folder_of(call: dict) -> str:
    return re.sub(r"[^A-Za-z0-9.\-]", "", call["symbol"]) + "_" + re.sub(r"[^0-9Q]", "", call["quarter"])


def prepare() -> None:
    key = calls_key()
    if not key:
        sys.exit("RS_CALLS_KEY 가 없습니다")
    try:
        listed = json.loads(unseal(key, fetch(f"{SITE}st/_pending.bin?t={int(time.time())}")))
    except FetchError as e:
        sys.exit(f"정리할 콜 목록을 받지 못했습니다({e}). 네트워크 허용 목록에 multiasset2-sys.github.io 가 없거나 아직 목록이 올라오지 않았습니다")
    except Exception as e:
        sys.exit(f"정리할 콜 목록을 읽지 못했습니다: {type(e).__name__}")
    fresh, problems = discover(listed.get("watch", []), listed["pending"])
    pending = fresh + listed["pending"]   # 방금 열린 콜을 먼저
    if not pending:
        print("SKIP: 새로 정리할 콜이 없습니다")
        for line in problems:
            print("확인 못함  " + line)
        return
    out = Path(tempfile.mkdtemp(prefix="rs-calls-"))
    ready, skipped, blocked = [], [], 0
    for call in pending:
        label = f"{call['symbol']} {call['name']} {call['quarter']}"
        if len(ready) >= MAX_CALLS:
            skipped.append(f"{label}: 다음 실행으로 미룸")
            continue
        try:
            source = call.pop("source", None) or find_transcript(call["symbol"], call["quarter"], call["date"])
            text = read_transcript(source)
        except LookupError as e:
            skipped.append(f"{label}: {e}")
            continue
        except FetchError as e:
            blocked += e.code in (0, 403)
            skipped.append(f"{label}: {'원문 출처에 없는 종목' if e.code == 404 else e}")
            continue
        d = out / folder_of(call)
        d.mkdir()
        (d / "transcript.txt").write_text(text, encoding="utf-8")
        (d / "meta.json").write_text(json.dumps({**call, "sourceUrl": source, "sourceName": SOURCE_NAME}, ensure_ascii=False), encoding="utf-8")
        ready.append(f"{d.name}  {label} · 원문 {len(text):,}자")
        time.sleep(1)
    print(f"DIR: {out}")
    print(f"정리할 콜 {len(ready)}건" + ("" if ready else " (원문을 받은 콜이 없습니다)"))
    for line in ready:
        print("  " + line)
    for line in skipped:
        print("건너뜀  " + line)
    for line in problems:
        print("확인 못함  " + line)
    if blocked and not ready:
        print("원문 출처 접속이 모두 막혔습니다: 클라우드 환경의 네트워크 허용 목록에 stockanalysis.com 이 있어야 합니다")


def read_pending() -> list[dict]:
    key = calls_key()
    if not key:
        sys.exit("RS_CALLS_KEY 가 없습니다")
    try:
        return json.loads(unseal(key, fetch(f"{SITE}st/_pending.bin?t={int(time.time())}")))["pending"]
    except FetchError as e:
        sys.exit(f"정리할 콜 목록을 받지 못했습니다({e})")


def yahoo_list() -> None:
    """원문 출처에 없는 채로 며칠 지난 콜. 글은 사람이 쓰는 브라우저(Claude 앱)로 Yahoo 원문을 읽고 쓴다."""
    now, targets, notes = datetime.now(timezone.utc), [], []
    for call in read_pending():
        label = f"{call['symbol']} {call['name']} {call['quarter']}"
        if not call["url"].startswith("https://finance.yahoo.com/quote/"):
            continue
        if (now - datetime.fromisoformat(call["date"].replace("Z", "+00:00"))).days < YAHOO_AFTER_DAYS:
            notes.append(f"{label}: 열린 지 {YAHOO_AFTER_DAYS}일이 안 됨(클라우드 작업이 먼저 본다)")
            continue
        try:
            find_transcript(call["symbol"], call["quarter"], call["date"])
            notes.append(f"{label}: 원문 출처에 있음(클라우드 작업이 정리한다)")
            continue
        except LookupError:
            pass
        except FetchError as e:
            if e.code != 404:
                notes.append(f"{label}: 원문 출처 확인 실패({e}), 이번에는 건너뜀")
                continue
        if len(targets) < YAHOO_MAX:
            targets.append(call)
    for line in notes:
        print("대상 아님  " + line)
    if not targets:
        print("SKIP: Yahoo 에서 읽을 콜이 없습니다")
        return
    out = Path(tempfile.mkdtemp(prefix="rs-calls-yahoo-"))
    print(f"DIR: {out}")
    for call in targets:
        d = out / folder_of(call)
        d.mkdir()
        (d / "meta.json").write_text(json.dumps({**call, "sourceUrl": call["url"], "sourceName": "Yahoo Finance (자동 정리)"}, ensure_ascii=False), encoding="utf-8")
        print(f"{d.name}  {call['symbol']} {call['name']} {call['quarter']}  {call['url']}")


def yahoo_finish(out: Path) -> None:
    """이 Mac에서만 쓴다(콘텐츠 키가 있어야 한다). 묶음에 바로 넣고 stocks/pack.enc 만 커밋해 main 에 올린다."""
    import stocks
    from tg_daily import git
    notes = load(out)
    if not notes:
        print("올릴 글이 없습니다")
        return
    r = git("pull", "-q", "--rebase", "--autostash", "origin", "main", check=False)
    if r.returncode != 0:
        sys.exit(f"최신 내용을 받지 못했습니다: {r.stderr.strip()[-300:]}")
    key = stocks._key()
    docs, added = stocks.read_docs(stocks.PACK, key), 0
    for n in notes:
        if not any(s["symbol"] == n["symbol"] for s in docs.get("stocks", [])):
            print(f"등록되지 않은 종목이라 넣지 않음: {n['symbol']}")
            continue
        book = docs.setdefault(f"callnotes:{n['symbol']}", {})
        if n["url"] in book:
            print(f"이미 정리가 있어 넣지 않음: {n['symbol']} {n['quarter']}")
            continue
        book[n["url"]] = {"management": n["management"], "qa": n["qa"], "updatedAt": stocks._now(), "sourceName": n["sourceName"]}
        added += 1
    if not added:
        print("새로 넣은 글이 없습니다")
        return
    stocks.write_pack(docs, key)
    git("add", "--", "stocks/pack.enc")
    git("commit", "-q", "-m", f"콜 정리 반영 {added}건", "--", "stocks/pack.enc")
    r = git("push", "-q", "origin", "HEAD:main", check=False)
    if r.returncode != 0:
        sys.exit(f"올리기 실패(커밋은 이 Mac에 남아 있음): {r.stderr.strip()[-300:]}")
    print(f"올림: 콜 정리 {added}건 → 몇 분 안에 사이트에 반영됩니다")


def load(out: Path) -> list[dict]:
    notes, problems = [], []
    for d in sorted(p for p in out.iterdir() if (p / "meta.json").exists()):
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        read = lambda name: (d / name).read_text(encoding="utf-8").strip() if (d / name).exists() else ""
        management, qa = read("management.md"), read("qa.md")
        if not management and not qa:
            print(f"글 없음(올리지 않음)  {d.name}")
            continue
        bad = []
        if not 200 <= len(management) <= MAX_CHARS:
            bad.append(f"management.md {len(management):,}자(200~{MAX_CHARS:,}자여야 함)")
        if len(qa) > MAX_CHARS:
            bad.append(f"qa.md {len(qa):,}자({MAX_CHARS:,}자 이하여야 함)")
        if management and not management.lstrip("> \n").startswith(("###", ">")) and "### " not in management:
            bad.append("management.md 에 '### ' 소제목이 없음")
        if qa and "**Q1." not in qa:
            bad.append("qa.md 에 '**Q1.' 형식의 질문이 없음")
        if re.search(r"[가-힣]", management) is None:
            bad.append("management.md 가 한국어가 아님")
        if bad:
            problems += [f"{d.name}: {b}" for b in bad]
            continue
        print(f"OK  {d.name}: management {len(management):,}자, qa {len(qa):,}자")
        notes.append({"v": 1, "symbol": meta["symbol"], "url": meta["url"], "quarter": meta["quarter"], "management": management, "qa": qa,
                      "sourceUrl": meta["sourceUrl"], "sourceName": meta["sourceName"],
                      **({"date": meta["date"]} if meta["url"].startswith("quarter:") else {})})
    if problems:
        sys.exit("고칠 것:\n  " + "\n  ".join(problems))
    return notes


def finish(out: Path) -> None:
    from tg_daily import push_branch, seal_public
    notes = load(out)
    if not notes:
        print("올릴 글이 없습니다")
        return
    INBOX.mkdir(parents=True, exist_ok=True)
    for note in notes:
        (INBOX / f"{os.urandom(8).hex()}.enc").write_bytes(seal_public(json.dumps(note, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M")
    push_branch(f"claude/calls-{stamp}", ["stocks/inbox"], f"콜 정리 {len(notes)}건")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["prepare"]:
        prepare()
    elif len(args) == 2 and args[0] == "check":
        print(f"통과 {len(load(Path(args[1])))}건")
    elif len(args) == 2 and args[0] == "finish":
        finish(Path(args[1]))
    elif args == ["yahoo-list"]:
        yahoo_list()
    elif len(args) == 2 and args[0] == "yahoo-finish":
        yahoo_finish(Path(args[1]))
    else:
        sys.exit(__doc__)
