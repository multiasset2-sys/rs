"""텔레그램 탭 자료: 정리 글 묶음(telegram/pack.enc) 다루기. 빌드(build.py)와 GitHub 워크플로가 쓴다.

정리 글은 클라우드 예약 작업(Claude)이 매 영업일 아침에 쓴다(tg_daily.py, telegram/GUIDE.md).
저장소가 공개라 글을 평문으로 올리지 않는다.

  telegram/inbox/<id>.enc   예약 작업이 공개 키(telegram/pub.pem)로 암호화해 올린 새 정리. 개인 키가 있어야 풀린다
  telegram/pack.enc         지금까지의 정리를 콘텐츠 키로 암호화한 묶음 (커밋함)

개인 키는 GitHub Secret RS_TG_PRIVATE_KEY 와 이 Mac의 ~/.config/rs-dashboard/tg_private.pem 에 둔다.
클라우드 예약 작업은 공개 키만 갖고 있어 새 글을 넣을 수만 있고, 묶음이나 지난 글은 읽지 못한다.
워크플로(telegram-ingest.yml)가 inbox 를 풀어 묶음에 합치고, 빌드가 묶음을 풀어 사이트 비밀번호로 다시 암호화해 tg/ 에 쓴다.

  python telegram.py ingest [파일…]   inbox 의 새 정리를 묶음에 합치고 inbox 를 비운다
  python telegram.py check            묶음에 든 정리 목록
  python telegram.py remove 아이디…    묶음에서 정리를 뺀다(예: 20261213T0959)
  python telegram.py keygen           암호화 키 쌍 새로 만들기(공개 키는 telegram/pub.pem, 개인 키는 이 Mac에)
"""
from __future__ import annotations

import gzip
import json
import os
import re
import sys
from pathlib import Path

from industry import KEY_FILE, _open, _seal, content_key

ROOT = Path(__file__).resolve().parent
PACK = ROOT / "telegram" / "pack.enc"
INBOX = ROOT / "telegram" / "inbox"
PUBKEY = ROOT / "telegram" / "pub.pem"
PRIV_FILE = KEY_FILE.with_name("tg_private.pem")
KEEP = 400         # 묶음에 남길 정리 수(영업일 기준 약 1년 반)
MIN_CHARS = 300    # 이보다 짧은 글은 쓰다 만 것으로 본다
REQUIRED = ("id", "from", "to", "posts", "channels", "body")


def slug_of(digest_id: str) -> str:
    """정리 id(ISO 시각) → 파일·주소에 쓰는 이름 (20261211T0052)."""
    return re.sub(r"[^0-9T]", "", digest_id)[:13]


def read_pack(key: bytes | None = None) -> dict[str, dict]:
    key = key or content_key()
    if not key or not PACK.exists():
        return {}
    return json.loads(_open(key, PACK.read_bytes()))["digests"]


def write_pack(digests: dict[str, dict], key: bytes) -> None:
    digests = dict(sorted(digests.items(), reverse=True)[:KEEP])
    PACK.write_bytes(_seal(key, json.dumps({"v": 1, "digests": digests}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))


def private_key():
    from cryptography.hazmat.primitives import serialization
    pem = os.environ.get("RS_TG_PRIVATE_KEY", "").strip() or (PRIV_FILE.read_text() if PRIV_FILE.exists() else "")
    if not pem:
        raise SystemExit(f"개인 키가 없습니다: RS_TG_PRIVATE_KEY 또는 {PRIV_FILE}")
    return serialization.load_pem_private_key(pem.encode(), password=None)


def open_private(priv, blob: bytes) -> bytes:
    """tg_daily.py 의 seal_public 과 짝. 'TG1' + 감싼 열쇠 길이(2) + 감싼 열쇠 + IV(12) + 암호문."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if blob[:3] != b"TG1":
        raise ValueError("형식이 다릅니다")
    n = int.from_bytes(blob[3:5], "big")
    key = priv.decrypt(blob[5:5 + n], padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    return gzip.decompress(AESGCM(key).decrypt(blob[5 + n:17 + n], blob[17 + n:], None))


def ingest(files: list[Path] | None = None) -> int:
    """inbox 의 새 정리를 묶음에 합친다. 합친 건수를 돌려준다. 풀리지 않거나 모양이 틀린 파일은 건너뛴다."""
    key = content_key()
    if not key:
        raise SystemExit(f"콘텐츠 키가 없습니다: RS_CONTENT_KEY 또는 {KEY_FILE}")
    files = files if files else sorted(INBOX.glob("*.enc")) if INBOX.is_dir() else []
    if not files:
        print("새 정리 없음")
        return 0
    priv, digests, added = private_key(), read_pack(key), 0
    for f in files:
        try:
            d = json.loads(open_private(priv, f.read_bytes()))
            if any(k not in d for k in REQUIRED) or len(d["body"]) < MIN_CHARS:
                raise ValueError("필요한 항목이 없거나 글이 너무 짧습니다")
            slug = slug_of(d["id"])
            if len(slug) != 13:
                raise ValueError(f"id가 이상합니다: {d['id']!r}")
        except Exception as e:
            print(f"건너뜀 {f.name}: {e}", file=sys.stderr)
            continue
        print(f"{'바꿈' if slug in digests else '더함'} {slug}  게시물 {d['posts']}  채널 {d['channels']}  글 {len(d['body']):,}자")
        digests[slug] = d
        added += 1
    if added:
        write_pack(digests, key)
        print(f"묶음 저장: 정리 {min(len(digests), KEEP)}건, {PACK.stat().st_size / 1e3:.0f}KB")
    if not added:
        raise SystemExit("새 정리 파일이 있었지만 하나도 합치지 못했습니다(키가 맞는지 확인)")
    for f in files:
        if f.parent == INBOX:
            f.unlink()
    return added


def remove(slugs: list[str]) -> None:
    key = content_key()
    if not key:
        raise SystemExit(f"콘텐츠 키가 없습니다: RS_CONTENT_KEY 또는 {KEY_FILE}")
    digests = read_pack(key)
    for s in slugs:
        if digests.pop(s, None) is None:
            raise SystemExit(f"묶음에 없습니다: {s}")
        print(f"뺌 {s}")
    write_pack(digests, key)
    print(f"묶음 저장: 정리 {len(digests)}건")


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


def check() -> None:
    digests = read_pack()
    if not digests:
        raise SystemExit("묶음이 없거나 콘텐츠 키가 없습니다")
    for slug, d in sorted(digests.items(), reverse=True):
        links = len(re.findall(r"\]\(https://t\.me/", d["body"]))
        print(f"{slug}  {d['from'][:16]} ~ {d['to'][:16]} UTC  게시물 {d['posts']:>5}  채널 {d['channels']:>3}  글 {len(d['body']):>6,}자  링크 {links}  형식 v{d.get('v', 1)}")


def keygen() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    if PRIV_FILE.exists():
        raise SystemExit(f"이미 있습니다: {PRIV_FILE} (새로 만들려면 먼저 옮겨 두세요)")
    priv = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    PRIV_FILE.parent.mkdir(parents=True, exist_ok=True)
    PRIV_FILE.touch(mode=0o600)
    PRIV_FILE.write_bytes(priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    PUBKEY.write_bytes(priv.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    print(f"개인 키: {PRIV_FILE}\n공개 키: {PUBKEY}\n다음: gh secret set RS_TG_PRIVATE_KEY -R multiasset2-sys/rs < {PRIV_FILE}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "ingest":
        ingest([Path(p) for p in sys.argv[2:]])
    elif cmd == "remove" and len(sys.argv) > 2:
        remove(sys.argv[2:])
    elif cmd == "check":
        check()
    elif cmd == "keygen":
        keygen()
    else:
        print(__doc__)
