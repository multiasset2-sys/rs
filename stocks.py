"""종목정리 탭 자료: 종목 트래커가 내보내는 화면 값을 받아 온다.

종목 트래커(별도 사이트)의 읽기 전용 내보내기 주소를 부른다. 숫자와 글은 트래커가 화면에 쓰는 것과 같은
함수로 만들어 주므로 여기서는 계산하지 않고 그대로 싣는다.

  python stocks.py check     받아 와서 종목 수와 크기만 보여 준다(파일은 쓰지 않는다)

키: 환경변수 RS_STOCKS_TOKEN, 없으면 ~/.config/rs-dashboard/stocks.token
주소: 환경변수 RS_STOCKS_URL (기본 https://jastock.vercel.app)
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

log = logging.getLogger("stocks")

DEFAULT_URL = "https://jastock.vercel.app"
TOKEN_FILE = Path.home() / ".config" / "rs-dashboard" / "stocks.token"
ENDPOINT = "/api/ingest/export"
VERSION = 1          # 트래커 exportView.ts 의 EXPORT_VERSION 과 같아야 한다
WORKERS = 4
SYMBOL = re.compile(r"^[A-Z0-9.\-]{1,15}$")
LIST_FILE = "_list"  # 종목 표와 실적 일정. 종목 파일 이름(심볼)과 겹치지 않는다


def token() -> str | None:
    t = os.environ.get("RS_STOCKS_TOKEN", "").strip()
    if not t and TOKEN_FILE.exists():
        t = TOKEN_FILE.read_text().strip()
    return t or None


def base_url() -> str:
    url = os.environ.get("RS_STOCKS_URL", "").strip().rstrip("/") or DEFAULT_URL
    # 키는 트래커 운영 사이트나 이 컴퓨터의 개발 서버로만 보낸다
    if url != DEFAULT_URL and not re.fullmatch(r"http://(localhost|127\.0\.0\.1):\d+", url):
        raise RuntimeError("RS_STOCKS_URL은 트래커 운영 주소나 로컬 개발 서버여야 합니다")
    return url


def get(session: requests.Session, url: str, params: dict | None = None) -> dict:
    last = None
    for attempt in range(3):
        try:
            r = session.get(url, params=params, timeout=150)
            if r.status_code in (401, 403, 404):
                raise RuntimeError(f"종목 트래커가 거절했습니다 (HTTP {r.status_code})")
            r.raise_for_status()
            return r.json()
        except RuntimeError:
            raise
        except Exception as e:  # 일시적인 오류는 잠시 뒤 다시
            last = e
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"종목 트래커에서 받지 못했습니다: {type(last).__name__}")


def fetch() -> dict[str, bytes] | None:
    """파일 이름 → JSON 바이트. '_list'는 종목 표, 나머지는 종목별 상세. 키가 없으면 None."""
    tok = token()
    if not tok:
        return None
    url = base_url() + ENDPOINT
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {tok}"
    listing = get(session, url)
    if listing.get("version") != VERSION:
        raise RuntimeError(f"내보내기 형식이 다릅니다 (받은 값 {listing.get('version')}, 기대 {VERSION})")
    symbols = [s["symbol"] for s in listing["stocks"]]
    if not symbols or any(not SYMBOL.match(s) or s == LIST_FILE for s in symbols):
        raise RuntimeError("종목 목록이 비었거나 심볼 형식이 맞지 않습니다")

    def one(symbol: str):
        try:
            return symbol, get(session, url, {"symbol": symbol})
        except Exception as e:
            log.warning("종목정리: %s 를 받지 못했습니다 (%s)", symbol, e)
            return symbol, None

    with ThreadPoolExecutor(WORKERS) as ex:
        details = dict(ex.map(one, symbols))
    failed = [s for s, d in details.items() if d is None]
    if len(failed) > len(symbols) // 2:
        raise RuntimeError(f"종목 {len(symbols)}개 중 {len(failed)}개를 받지 못했습니다")
    # 상세를 못 받은 종목은 표에서 눌러도 열리지 않게 표시한다
    for s in listing["stocks"]:
        s["hasData"] = bool(s.get("hasData")) and details.get(s["symbol"]) is not None and details[s["symbol"]].get("hasData", False)
    dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    files = {LIST_FILE: dump(listing)}
    files.update({s: dump(d) for s, d in details.items() if d is not None})
    return files


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if sys.argv[1:] != ["check"]:
        sys.exit(__doc__)
    out = fetch()
    if out is None:
        sys.exit(f"키가 없습니다: RS_STOCKS_TOKEN 또는 {TOKEN_FILE}")
    listing = json.loads(out[LIST_FILE])
    sizes = sorted(((len(v), k) for k, v in out.items() if k != LIST_FILE), reverse=True)
    print(f"종목 {len(listing['stocks'])}개 · 내보낸 시각 {listing['exportedAtText']} · 상세 {len(sizes)}개 · 합계 {sum(s for s, _ in sizes) / 1e6:.1f}MB")
    print("상세가 없는 종목:", [s["symbol"] for s in listing["stocks"] if not s["hasData"]] or "없음")
    print("큰 파일:", ", ".join(f"{k} {s / 1e3:.0f}KB" for s, k in sizes[:5]))
