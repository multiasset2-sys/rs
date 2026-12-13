"""텔레그램 탭 자료.

매일 9시 예약 작업(종목 트래커: 텔레그램 정리)이 이 Mac에 남기는 정리 글과 언급 집계를 그대로 가져와 사이트에 싣는다.
게시물을 여기서 다시 수집하지 않는다. 수집을 부르면 그 작업의 "지난 정리 이후" 구간이 어긋난다.
저장소가 공개라 원본은 커밋하지 않고, 콘텐츠 키로 암호화한 묶음만 올린다(업종 분석과 같은 방식).

  <종목 트래커>/.telegram-digest/<id>/digest.md   정리 글 (예약 작업이 씀)
  <종목 트래커>/.telegram-digest/<id>/raw.json    구간, 게시물·채널 수, 언급 집계 (예약 작업이 받음)
  telegram/pack.enc                               위를 콘텐츠 키로 암호화한 묶음 (커밋함)

종목 트래커 폴더는 14일 지난 작업 폴더를 지운다. 묶음은 이미 담은 정리를 계속 갖고 있다가 최근 60건만 남긴다.
빌드(build.py)는 묶음을 풀어 사이트 비밀번호로 다시 암호화해 tg/ 폴더에 쓴다.

  python telegram.py pack      새 정리를 telegram/pack.enc 에 더하기
  python telegram.py publish   pack 후 묶음이 바뀌었으면 그 파일만 커밋하고 올리기(올리면 사이트가 다시 만들어진다)
  python telegram.py check     묶음에 든 정리 목록
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from industry import KEY_FILE, _open, _seal, content_key

ROOT = Path(__file__).resolve().parent
PACK = ROOT / "telegram" / "pack.enc"
# 9시 예약 작업의 작업 폴더. 다른 곳이면 RS_TG_SRC 로 바꾼다
SRC_DIR = Path(os.environ.get("RS_TG_SRC") or Path.home() / "Desktop" / "클로드" / "stock-tracker" / ".telegram-digest")
KEEP = 60          # 묶음에 남길 정리 수
MIN_CHARS = 300    # 이보다 짧은 글은 쓰다 만 것으로 본다 (사이트의 저장 기준과 같음)
ROW_KEYS = ("name", "channels", "usual", "posts")


def slug_of(digest_id: str) -> str:
    """정리 id(ISO 시각) → 파일·주소에 쓰는 이름. 예약 작업의 폴더 이름과 같다 (20261211T0052)."""
    return re.sub(r"[^0-9T]", "", digest_id)[:13]


def _rows(rows) -> list[dict]:
    return [{k: r.get(k) for k in ROW_KEYS} for r in rows or []]


def read_local() -> dict[str, dict]:
    """예약 작업 폴더에서 정리 글이 다 쓰인 것만 읽는다. slug → 정리."""
    out: dict[str, dict] = {}
    if not SRC_DIR.is_dir():
        return out
    for d in sorted(SRC_DIR.iterdir()):
        body_f, raw_f = d / "digest.md", d / "raw.json"
        if not (body_f.is_file() and raw_f.is_file()):
            continue
        body = body_f.read_text(encoding="utf-8").strip()
        if len(body) < MIN_CHARS:
            continue
        try:
            raw = json.loads(raw_f.read_text(encoding="utf-8"))
            st = raw["stats"]
            item = {
                "id": raw["id"], "from": raw["from"], "to": raw["to"],
                "posts": raw["posts"], "channels": raw["channels"],
                "base": st.get("baselineWindows", 0),
                "rising": _rows(st.get("rising")), "companies": _rows(st.get("companies")), "themes": _rows(st.get("themes")),
                "truncated": raw.get("truncated") or [], "failed": raw.get("failed") or [],
                "body": body,
            }
        except (ValueError, KeyError, TypeError) as e:
            print(f"건너뜀 {d.name}: {e}", file=sys.stderr)
            continue
        out[slug_of(item["id"])] = item
    return out


def read_pack(key: bytes | None = None) -> dict[str, dict]:
    key = key or content_key()
    if not key or not PACK.exists():
        return {}
    return json.loads(_open(key, PACK.read_bytes()))["digests"]


def pack() -> bool:
    """새 정리를 묶음에 더한다. 묶음이 바뀌었으면 True."""
    key = content_key()
    if not key:
        raise SystemExit(f"콘텐츠 키가 없습니다: {KEY_FILE}")
    old = read_pack(key)
    local = read_local()
    merged = {**old, **local}  # 같은 정리는 이 Mac의 최신 글로 바꾼다
    merged = dict(sorted(merged.items(), reverse=True)[:KEEP])
    if merged == old:
        print(f"새 정리 없음 (묶음 {len(old)}건, 예약 작업 폴더 {len(local)}건)")
        return False
    if not merged:
        raise SystemExit(f"정리 글이 없습니다: {SRC_DIR}")
    PACK.parent.mkdir(exist_ok=True)
    PACK.write_bytes(_seal(key, json.dumps({"v": 1, "digests": merged}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
    new = sorted(set(merged) - set(old))
    print(f"묶음 저장: 정리 {len(merged)}건 (새로 {len(new)}건{': ' + ', '.join(new) if new else ''}), {PACK.stat().st_size / 1e3:.0f}KB")
    return True


def build_outputs() -> tuple[list[dict], dict[str, bytes]] | None:
    """(정리 목록, slug→정리 JSON). 목록은 최근 것부터."""
    digests = read_pack()
    if not digests:
        return None
    index, files = [], {}
    for slug, d in sorted(digests.items(), reverse=True):
        index.append({"s": slug, "from": d["from"], "to": d["to"], "posts": d["posts"], "channels": d["channels"]})
        files[slug] = json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return index, files


def publish() -> None:
    """예약 작업 뒤에 부른다. 묶음이 바뀌었을 때만 그 파일 하나를 커밋하고 올린다."""
    if not pack():
        return
    rel = str(PACK.relative_to(ROOT))
    latest = max(read_pack())

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(ROOT), *args], check=True)

    git("add", rel)
    git("commit", "-q", "-m", f"텔레그램 정리 갱신 {latest[:8]}", "--", rel)  # 다른 변경은 건드리지 않는다
    git("pull", "-q", "--rebase", "--autostash")
    git("push", "-q")
    print("올림: 사이트가 몇 분 안에 다시 만들어집니다")


def check() -> None:
    digests = read_pack()
    if not digests:
        raise SystemExit("묶음이 없거나 콘텐츠 키가 없습니다")
    for slug, d in sorted(digests.items(), reverse=True):
        links = len(re.findall(r"\]\(https://t\.me/", d["body"]))
        print(f"{slug}  {d['from'][:16]} ~ {d['to'][:16]} UTC  게시물 {d['posts']:>5}  채널 {d['channels']:>3}  글 {len(d['body']):>6,}자  링크 {links}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "pack":
        pack()
    elif cmd == "publish":
        publish()
    elif cmd == "check":
        check()
    else:
        print(__doc__)
