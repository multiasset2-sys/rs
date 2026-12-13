"""텔레그램 탭: 읽을 채널 목록(telegram/channels.json)을 매주 고친다. 클라우드 예약 작업(Claude)이 돌린다.

목록에 싣는 것은 국내 증권사 공식 채널과, 증권사 소속 애널리스트(개인·팀) 채널뿐이다.

  python tg_channels.py scan [--out 파일]   등록 채널을 모두 다시 확인해 상태를 고치고, 새 채널 후보를 찾아 파일로 쓴다
  python tg_channels.py look 아이디 [아이디…]   채널을 들여다본다(이름, 소개, 구독자, 마지막 글, 목록에 있는지). 목록은 고치지 않는다
  python tg_channels.py add 아이디 --firm 증권사 --type official|analyst --name 이름 --sector 분야 [--note 메모]
  python tg_channels.py ignore 아이디 이유   후보에서 빼 둔다(증권사 채널이 아님). 다음 주부터 후보에 다시 나오지 않는다
  python tg_channels.py finish              바뀐 목록과 기록을 claude/telegram-channels-<날짜> 가지로 올린다

상태: active(읽음) / dormant(90일 넘게 글 없음) / no_preview(웹 미리보기 꺼짐) / gone(채널 없음) / private(초대 전용)
매일 요약(tg_daily.py)은 active 채널만 읽는다. 상태가 바뀐 것과 새로 넣은 것은 telegram/CHANNELS_LOG.md 에 적는다.
"""
from __future__ import annotations

import argparse
import html as htmllib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import tg_daily as T

LOG = T.TG / "CHANNELS_LOG.md"
DORMANT_DAYS = 90
CAND_MAX = 200         # 한 번에 확인하는 후보 수
PAGES = 3              # 후보를 찾을 때 채널마다 읽는 쪽수(한 쪽 약 20건). scan --pages 로 더 깊이 볼 수 있다
USERNAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")  # 공개 채널 아이디. 초대 주소뿐인 비공개 채널은 확인할 방법이 없어 건드리지 않는다
# 채널 이름·소개에 이 낱말이 있으면 증권사·애널리스트 채널일 가능성이 있다
HINTS = ("증권", "리서치", "애널", "투자전략", "research", "securities", "analyst", "RA ", "센터")
RESERVED = {"joinchat", "addstickers", "share", "iv", "proxy", "socks", "login", "s", "c", "addlist", "boost", "telegram", "durov"}


def today() -> str:
    return datetime.now(T.KST).strftime("%Y-%m-%d")


def load() -> dict:
    return json.loads(T.CHANNELS.read_text(encoding="utf-8"))


def save(reg: dict) -> None:
    reg["updatedAt"] = today()
    T.CHANNELS.write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def log(lines: list[str]) -> None:
    """기록 맨 위에 오늘 날짜 묶음으로 적는다."""
    if not lines:
        return
    head = "# 텔레그램 채널 목록 변경 기록\n\n매주 `tg_channels.py`가 적는다. 최근 것이 위.\n"
    old = LOG.read_text(encoding="utf-8") if LOG.exists() else head
    top, _, rest = old.partition("\n## ")
    mark = f"## {today()}\n"
    rest = "## " + rest if rest else ""
    if rest.startswith(mark):
        rest = mark + "".join(f"- {x}\n" for x in lines) + rest[len(mark):]
    else:
        rest = mark + "".join(f"- {x}\n" for x in lines) + ("\n" + rest if rest else "")
    LOG.write_text(top.rstrip("\n") + "\n\n" + rest, encoding="utf-8")


def label(c: dict) -> str:
    return f"{c['firm']} · {c['name']} (@{c['username']})"


def count_of(s: str | None) -> int | None:
    """'20.1K' → 20100"""
    m = re.fullmatch(r"([\d.,]+)\s*([KM]?)", (s or "").strip(), re.I)
    if not m:
        return None
    return int(float(m.group(1).replace(",", "")) * {"": 1, "K": 1_000, "M": 1_000_000}[m.group(2).upper()])


def look(username: str, pages: int = 1) -> dict:
    """채널 하나를 들여다본다: 상태, 이름, 소개, 구독자, 마지막 글, 최근 글이 가리키는 다른 채널."""
    try:
        page = T.fetch(f"https://t.me/s/{username}")
    except Exception as e:
        return {"status": "error", "error": str(e)}
    if "tgme_channel_info" not in page:
        # 미리보기가 없으면 채널 소개 쪽으로 넘어간다. 거기에 이름이 있으면 채널은 살아 있다
        title = T._attr(page, r'<div class="tgme_page_title"[^>]*>([\s\S]*?)</div>')
        extra = T.html_to_text(T._attr(page, r'<div class="tgme_page_extra"[^>]*>([\s\S]*?)</div>') or "")
        if title and re.search(r"subscriber|member", extra):
            return {"status": "no_preview", "title": T.html_to_text(title), "subscribers": count_of(extra.split(" ")[0])}
        return {"status": "gone"}
    info = {
        "title": T.html_to_text(T._attr(page, r'<div class="tgme_channel_info_header_title"[^>]*>([\s\S]*?)</div>') or ""),
        "about": T.html_to_text(T._attr(page, r'<div class="tgme_channel_info_description"[^>]*>([\s\S]*?)</div>') or "")[:400],
        "subscribers": count_of(T._attr(page, r'<span class="counter_value">([^<]+)</span>\s*<span class="counter_type">subscribers?')),
    }
    posts = T.parse_preview(page, username)
    for _ in range(pages - 1):
        if not posts or posts[-1]["id"] <= 1:
            break
        try:
            posts += T.parse_preview(T.fetch_preview(username, posts[-1]["id"]), username)
        except Exception:
            break
    last = max((p["at"] for p in posts), default=None)
    info["lastPost"] = T.kst(last, "%Y-%m-%d") if last else None
    info["status"] = "active" if last and time.time() * 1000 - T.ms_of(last) < DORMANT_DAYS * 86400_000 else "dormant"
    refs: set[str] = set()
    for p in posts:
        refs.update(p.get("tme", []))
        m = re.match(r"https?://t\.me/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,})", p.get("fwd", {}).get("url", ""))
        if m:
            refs.add(m.group(1).lower())
    info["refs"] = sorted(refs - RESERVED - {username.lower()})
    info["sample"] = [T.clip(p["text"].replace("\n", " "), 120) for p in posts[:3] if p["text"]]
    return info


def scan(out: Path, pages: int = PAGES) -> None:
    reg = load()
    chans = [c for c in reg["channels"] if c.get("status") != "private" and USERNAME.fullmatch(c.get("username") or "")]
    known = {c["username"].lower() for c in chans} | {u.lower() for u in reg.get("ignored", {})}
    with ThreadPoolExecutor(T.CONCURRENCY) as ex:
        # 읽는 채널은 여러 쪽을 읽어 가리키는 채널을 모으고, 나머지는 살아났는지만 본다
        seen = list(ex.map(lambda c: look(c["username"], pages if c.get("status") == "active" else 1), chans))

    errors = [c["username"] for c, r in zip(chans, seen) if r["status"] == "error"]
    if len(errors) > len(chans) // 2:
        raise SystemExit(f"채널 {len(chans)}곳 중 {len(errors)}곳을 확인하지 못했습니다. t.me 접속을 확인하세요. 목록은 고치지 않았습니다.")

    changes, cited = [], {}
    for c, r in zip(chans, seen):
        if r["status"] == "error":
            continue  # 이번에 확인하지 못한 채널은 그대로 둔다
        was = c.get("status")
        if r["status"] != was:
            verb = {"active": "다시 읽음", "dormant": "읽기 중단(90일 넘게 글 없음)", "no_preview": "읽기 중단(웹 미리보기 꺼짐)", "gone": "삭제(채널 없음)"}[r["status"]]
            changes.append(f"{verb}: {label(c)} — {was} → {r['status']}")
            c["status"] = r["status"]
        c["previewUrl"] = f"https://t.me/s/{c['username']}" if r["status"] in ("active", "dormant") else None
        for k in ("title", "subscribers", "lastPost"):
            if r.get(k):
                c[k] = r[k]
        if r["status"] == "active":
            for u in r.get("refs", []):
                if u not in known:
                    cited.setdefault(u, set()).add(c["username"])

    # 후보: 읽는 채널들이 글을 전달해 오거나 주소를 건 채널. 여러 채널이 가리킨 것부터 확인한다
    order = sorted(cited, key=lambda u: (-len(cited[u]), u))[:CAND_MAX]
    with ThreadPoolExecutor(T.CONCURRENCY) as ex:
        looked = list(ex.map(look, order))
    firms = sorted({c["firm"] for c in reg["channels"]}, key=len, reverse=True)
    short = {f: re.sub(r"(투자증권|금융투자|증권)$", "", f) for f in firms}
    cands = []
    for u, r in zip(order, looked):
        if r["status"] != "active":
            continue
        text = f"{r['title']} {r['about']}"
        firm = next((f for f in firms if f in text or (len(short[f]) >= 2 and re.search(re.escape(short[f]) + r"\s*(증권|리서치|투자)", text))), None)
        hint = [h.strip() for h in HINTS if h.lower() in text.lower()]
        if not firm and not hint and len(cited[u]) < 3:
            continue  # 이름·소개에 증권사나 리서치를 뜻하는 낱말이 없고 가리킨 채널도 적으면 후보로 올리지 않는다
        cands.append({"username": u, "url": f"https://t.me/s/{u}", "title": r["title"], "about": r["about"], "subscribers": r["subscribers"],
                      "lastPost": r["lastPost"], "firmGuess": firm, "hints": hint, "citedBy": sorted(cited[u]), "sample": r["sample"]})

    save(reg)
    log(changes)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"date": today(), "candidates": cands}, ensure_ascii=False, indent=1), encoding="utf-8")
    by = {}
    for c in reg["channels"]:
        by[c.get("status")] = by.get(c.get("status"), 0) + 1
    print(f"등록 채널 {len(reg['channels'])}곳: " + ", ".join(f"{k} {v}" for k, v in sorted(by.items(), key=lambda kv: -kv[1])))
    print(f"확인 못 함 {len(errors)}곳{': ' + ', '.join(errors[:10]) if errors else ''}")
    print(f"상태가 바뀐 채널 {len(changes)}곳")
    for x in changes:
        print("  " + x)
    print(f"새 채널 후보 {len(cands)}곳(가리킨 채널 {len(cited)}곳 중 {len(order)}곳 확인) → {out}")


def add(a: argparse.Namespace) -> None:
    reg = load()
    u = a.username.lstrip("@")
    if not USERNAME.fullmatch(u):
        raise SystemExit(f"채널 아이디가 아닙니다: {u}")
    if any((c.get("username") or "").lower() == u.lower() for c in reg["channels"]):
        raise SystemExit(f"이미 목록에 있습니다: {u}")
    r = look(u)
    if r["status"] != "active":
        raise SystemExit(f"넣지 않았습니다: {u} 상태가 {r['status']} 입니다(공개 미리보기가 있고 최근 90일 안에 글이 있어야 합니다)")
    c = {"firm": a.firm, "type": a.type, "name": a.name, "sector": a.sector, "username": u, "title": r["title"], "url": f"https://t.me/{u}",
         "previewUrl": f"https://t.me/s/{u}", "status": "active", "subscribers": r["subscribers"], "lastPost": r["lastPost"], "note": a.note or "", "added": today()}
    reg["channels"].append(c)
    reg.get("ignored", {}).pop(u, None)
    save(reg)
    log([f"추가: {label(c)} — {c['sector']}, 채널 이름 \"{c['title']}\""])
    print(f"추가: {label(c)}  구독자 {c['subscribers']}  마지막 글 {c['lastPost']}")


def ignore(username: str, reason: str) -> None:
    reg = load()
    reg.setdefault("ignored", {})[username.lstrip("@")] = reason
    reg["ignored"] = dict(sorted(reg["ignored"].items(), key=lambda kv: kv[0].lower()))
    save(reg)
    print(f"후보에서 뺌: {username} ({reason})")


def show(usernames: list[str]) -> None:
    reg = load()
    by = {(c.get("username") or "").lower(): c for c in reg["channels"]}
    for u in (x.lstrip("@") for x in usernames):
        if not USERNAME.fullmatch(u):
            print(json.dumps({"username": u, "error": "채널 아이디가 아닙니다"}, ensure_ascii=False))
            continue
        r = look(u)
        r.pop("refs", None)
        c = by.get(u.lower())
        r.update(username=u, listed=f"{c['firm']} · {c['name']} ({c['status']})" if c else None, ignored=reg.get("ignored", {}).get(u))
        print(json.dumps(r, ensure_ascii=False))


def finish() -> None:
    paths = [p for p in ("telegram/channels.json", "telegram/CHANNELS_LOG.md", "telegram/names.json") if (T.ROOT / p).exists()]
    T.push_branch(f"claude/telegram-channels-{today().replace('-', '')}", paths, f"텔레그램 채널 목록 갱신 {today()}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--out", default="/tmp/tg-channels/candidates.json")
    s.add_argument("--pages", type=int, default=PAGES)
    s = sub.add_parser("add")
    s.add_argument("username")
    s.add_argument("--firm", required=True)
    s.add_argument("--type", required=True, choices=["official", "analyst"])
    s.add_argument("--name", required=True)
    s.add_argument("--sector", required=True)
    s.add_argument("--note")
    s = sub.add_parser("ignore")
    s.add_argument("username")
    s.add_argument("reason")
    sub.add_parser("look").add_argument("usernames", nargs="+")
    sub.add_parser("finish")
    a = ap.parse_args()
    if a.cmd == "scan":
        scan(Path(a.out), a.pages)
    elif a.cmd == "add":
        add(a)
    elif a.cmd == "look":
        show(a.usernames)
    elif a.cmd == "ignore":
        ignore(a.username, a.reason)
    else:
        finish()
