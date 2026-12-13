# RS 대시보드

한국(코스피·코스닥 보통주 전체), S&P500 구성종목, 미국 주요 ETF의 기간별 상대강도(RS)를 보여주는 대시보드.
Mac의 launchd가 매일 자동으로 데이터를 받아 `dashboard.html`을 새로 만든다.

실제 폴더는 `~/rs-dashboard`이고, `~/Desktop/클로드/rs-dashboard`는 그 바로가기(심볼릭 링크)다.
macOS가 백그라운드 작업의 Desktop 폴더 접근을 막기 때문에 실제 파일은 홈 폴더에 둔다.

## GitHub 자동 실행

`.github/workflows/update.yml`이 GitHub 서버에서 아래 시각에 `build.py`를 돌리고 GitHub Pages에 올린다.
Mac이 꺼져 있어도 갱신된다. 예약 시작이 10~30분 늦어질 수 있다.
저장소의 Actions 탭 → "RS 대시보드 갱신" → Run workflow로 바로 실행할 수도 있다(full 또는 kr 선택).

## 비밀번호

GitHub Pages에 올리는 표 데이터와 일봉 파일은 저장소 Secret `RS_PASSWORD`로 암호화한다
(PBKDF2-SHA256 60만 회 → AES-256-GCM). 사이트를 열면 비밀번호를 물어보고, 브라우저 안에서 푼다.
"이 기기에서 기억하기"를 켜면 다음부터 바로 열리고, 제목 옆 "잠그기"로 지울 수 있다.

- 비밀번호 바꾸기: `gh secret set RS_PASSWORD -R multiasset2-sys/rs` 후 워크플로를 한 번 실행한다.
  기억해 둔 기기는 새 비밀번호를 다시 물어본다.
- Secret이 비어 있으면 워크플로가 실패하고, 공개로 올리지 않는다(기존 사이트는 그대로).
- 로컬에서 `RS_PASSWORD` 없이 `build.py`를 돌리면 암호화하지 않은 `dashboard.html`을 만든다.
- 코드는 공개 저장소에 그대로 보인다. 숨겨지는 것은 계산된 데이터다. 10자 이상, 추측하기 어려운 비밀번호를 쓴다.

## 보기

사이트를 연다. 열어 둔 페이지는 10분마다 스스로 새로고침한다(차트를 고정해 두었거나 입력 중이면 미룬다).
제목 옆에 "한국 12/10 종가 · 미국 12/09 종가"처럼 데이터 시점이 나온다.

탭마다 맨 위에 **업종 지도**가 있다. 가로는 장기(6·12개월), 세로는 단기(1·3개월) RS 점수를 업종별로 평균한 값이고 50이 기준이다.
오른쪽 위 주도, 왼쪽 위 개선, 오른쪽 아래 약화, 왼쪽 아래 부진. 점을 누르면 다른 업종은 연해지고
최근 1달(1주 간격 5개 시점) 움직임이 화살표로 나온다. "표에서 이 업종만 보기"로 아래 표를 그 업종으로 거른다.
한국·S&P500은 3종목 이상 업종만 그린다. 미국 ETF는 테마별로 다 그린다.

## 자동 갱신 시각 (한국 시간)

| 시각 | 요일 | 계산 범위 | 반영 내용 |
|---|---|---|---|
| 16:05 | 월~금 | 전체 (`RS_MODE=full`) | 한국 그날 종가 + 미국 전날 밤 종가 |

수동으로 한국만(`kr`) 계산할 때는 지금 사이트에 올라가 있는 미국 데이터를 비밀번호로 풀어 그대로 다시 쓴다(약 3분).
사이트 데이터를 풀지 못하면(비밀번호를 바꾼 직후 등) 자동으로 전체를 다시 계산한다(약 10분).
수동으로 한국만(`kr`) 돌릴 때도 S&P500의 최신 종가 날짜가 사이트의 미국 데이터보다 새것이면 미국까지 다시 계산한다.
GitHub 예약은 늦거나 빠질 때가 있다. 빠졌으면 Actions 탭에서 수동 실행(full)하면 된다.
미국 일봉은 Yahoo에서 받되, Yahoo가 마감 직후 마지막 날을 비워 두는 경우가 있어 최근 며칠은 네이버 해외 일봉으로 채운다.
한국 휴장일에도 예약은 돌지만 새 시세가 없어 결과는 같다.
언제 돌리든 종가만 쓴다: 한국은 15:40 전, 미국은 현지 16:20 전이면 그날 봉(장중 값)은 빼고 전날 종가까지만 계산한다.
수정주가: 한국은 네이버 일봉을 쓰는데 네이버는 보통 액면분할·병합·무상증자를 반영해 둔다. 다만 권리 변동 당일처럼 아직 반영 전이면
하루 등락이 가격제한폭(±30%)을 넘는 불가능한 값이 생긴다. 그런 종목만 Yahoo 수정주가와 비교해 이전 가격을 같은 비율(예: 병합 4:1이면 ×4)로 고친다.
미국은 Yahoo 수정주가를 그대로 쓴다.

## 명령

```bash
# 지금 바로 갱신 (약 2분)
./run.sh

# 자동 갱신 끄기 / 다시 켜기
launchctl unload ~/Library/LaunchAgents/com.jastock.rs-dashboard.plist
launchctl load ~/Library/LaunchAgents/com.jastock.rs-dashboard.plist

# 로그
tail -50 logs/build.log
```

빌드가 실패하면 기존 `dashboard.html`은 그대로 남는다. 원인은 `logs/build.log`에 기록된다.

## 계산 방식

- 수익률: 수정주가 기준, 거래일 수로 1일·1주(5)·1개월(21)·3개월(63)·6개월(126)·12개월(252)
- RS = (1 + 종목 수익률) ÷ (1 + 지수 수익률) − 1
  - 코스피 종목 → 코스피, 코스닥 종목 → 코스닥, S&P500·미국 ETF → S&P500
- 순위 점수: 같은 탭 안에서 기간별 RS를 1~99로 환산
- 국면: 단기(1·3개월 점수 평균), 장기(6·12개월 점수 평균)
  - 주도: 둘 다 80 이상 / 개선: 단기 70 이상, 장기 80 미만 / 약화: 장기 70 이상, 단기 50 미만 / 부진: 둘 다 30 미만 / 그 외 중립
- 200일선: 마지막 종가가 최근 200거래일 평균보다 위면 PASS

## 데이터 출처

| 항목 | 출처 |
|---|---|
| 한국 종목 목록·시총 | 네이버 증권 |
| 한국 주가 | FinanceDataReader (네이버 수정주가) |
| 미국 주가·지수 | yfinance (Yahoo Finance) |
| 미국 종목 한글명·시총 | 네이버 증권 (없으면 영문명) |
| S&P500 구성종목 | FinanceDataReader (위키백과) |

미국 ETF 목록은 `us_etfs.csv`에서 고칠 수 있다(티커, 표시 이름).

## 업종 분석 탭

맨 위 남색 줄에서 **RS 현황**, **업종 분석**, **텔레그램**을 오간다. 업종 분석은 Claude 대화에서 만든 업종별 기업 지도 28개를 탭으로 늘어놓고,
업종을 누르면 그 지도가 아래에 펼쳐진다(같은 업종을 다시 누르면 접힘). 지도에서 기업을 누르면 종목 분석 팝업이 뜬다.

- 팝업: 시가총액·PER·영업이익률·RS 국면, 6개월 일봉(RS 현황에 있는 종목), 기업 개요, 서술형 분석, 자동 진단, 실적 표, 같은 분야 기업.
- 서술형 분석은 시가총액 1조원 이상이거나 업종별 시가총액 상위 10위 안의 종목에 붙인다. 형식은 stock-tracker 종목 분석(AMZN)과 같다
  (사업 설명과 흐름도, 사업부별 수익성, 경제적 해자, 리스크).
- 저장소가 공개라 지도 원본(`industry/src/`)과 분석 글(`analysis/<종목코드>.md`)은 커밋하지 않는다.
  둘을 콘텐츠 키로 암호화한 `industry/pack.enc`만 올리고, 빌드할 때 풀어서 사이트 비밀번호로 다시 암호화해 `ind/`에 쓴다.
- 콘텐츠 키는 이 Mac의 `~/.config/rs-dashboard/content.key`와 GitHub Secret `RS_CONTENT_KEY`에 같은 값으로 둔다.

```bash
.venv/bin/python industry.py import ~/Downloads/산업\ 맵   # 지도 원본 가져오기 (파일 이름: "<업종> 기업 지도.html")
.venv/bin/python industry.py check                         # 지도별 기업 수·분석 글 수
.venv/bin/python industry.py pack                          # 암호화 묶음 갱신 → industry/pack.enc 커밋
```

## 텔레그램 탭

국내 증권사 공식 채널과 증권사 소속 애널리스트(개인·팀) 텔레그램 채널에 올라온 게시물을 매 영업일 오전 7시 30분에 Claude가 읽고
**매크로(금리·통화정책 / 환율·원자재 / 지수·수급) → 산업 → 종목** 차례로 정리한 글을 보여준다. 위쪽 달력에서 날짜를 누르면 그날 정리로 간다.

- 산업과 종목은 언급된 것을 다 싣지 않는다. `이벤트`(실적·목표주가 변경·수주·증자 같은 일이 실제로 있었던 것), `공통`(증권사 채널 3곳 이상이 같은 논점),
  `급증`(언급한 채널 수가 직전 구간과 평소 양쪽보다 1.5배 이상, 2곳 넘게 늘어난 것) 가운데 하나에 해당하는 것만 싣고 꼬리표로 밝힌다. 기준은 `telegram/GUIDE.md`.
- 글은 Mac이 아니라 **클라우드 예약 작업**(claude.ai/code/routines)이 쓴다. Mac이 꺼져 있어도 돈다.
  - 매일 요약(월~금 07:30): `tg_daily.py prepare`가 t.me 공개 미리보기에서 게시물을 받아 언급을 세고, Claude가 지침대로 글을 쓴 뒤 `tg_daily.py finish`가 올린다.
    월요일 글은 주말 게시물까지, 휴장일 다음 날 글은 휴장일 게시물까지 다룬다.
  - 주간 채널 점검(토요일): `tg_channels.py scan`이 등록 채널을 모두 다시 확인해 없어지거나 90일 넘게 조용한 채널을 읽기 목록에서 빼고,
    읽는 채널들이 전달·인용한 채널에서 새 후보를 찾는다. Claude가 증권사·애널리스트 채널이 맞는 것만 넣는다. 바뀐 내용은 `telegram/CHANNELS_LOG.md`.
- 저장소가 공개라 글을 평문으로 올리지 않는다. 예약 작업은 공개 키(`telegram/pub.pem`)로 암호화한 `telegram/inbox/<id>.enc`를 `claude/telegram-…` 가지로 올리고,
  "텔레그램 정리 반영" 워크플로가 개인 키(Secret `RS_TG_PRIVATE_KEY`)로 풀어 `telegram/pack.enc`(콘텐츠 키로 암호화)에 합친 뒤 사이트를 다시 만든다(약 5분).
  예약 작업은 공개 키만 갖고 있어 지난 글이나 묶음을 읽지 못한다. 묶음은 최근 400건을 남긴다.
- 2026-12-11까지의 정리 10건은 예전 방식(종목 트래커의 9시 정리 글을 가져온 것)이라 구성이 다르다(핵심 요약·섹터별·기업별).

```bash
.venv/bin/python telegram.py check                  # 묶음에 든 정리 목록
.venv/bin/python telegram.py ingest                 # telegram/inbox 의 새 정리를 묶음에 합치기(보통 워크플로가 한다)
.venv/bin/python telegram.py remove 20261213T0959   # 묶음에서 정리 하나 빼기(달력에서 그 날짜가 사라진다)
.venv/bin/python tg_daily.py prepare --force --out ~/tmp/tg   # 수집·집계만 시험(저장소 밖 폴더에 재료를 만든다)
.venv/bin/python tg_channels.py scan --out ~/tmp/tg/candidates.json   # 채널 목록 다시 확인 + 새 후보 찾기
```

## 종목정리 탭

전체 종목 표와 이번 주 실적발표 일정, 종목을 누르면 실적·종목 분석·실적발표·밸류에이션·공시 다섯 탭이 나온다. 보기 전용이다.
2026-12-13에 종목 트래커(별도 사이트)의 자료를 한 번 복사해 온 뒤로는 트래커와 따로 간다. 여기서 추가한 종목은 트래커에 생기지 않고, 그 반대도 같다.

- 종목 목록과 글(종목 분석, 콜 정리)은 `stocks/pack.enc`에 있다(콘텐츠 키로 암호화). 고치는 명령은 `stocks.py`.
- 재무·시세·컨센서스·공시는 사이트를 만들 때마다 수집기(`stocks/`, Node)가 Yahoo Finance·SEC EDGAR·DART·네이버에서 받는다. 트래커의 수집·계산 코드를 복사한 것이라 숫자 기준이 같다.
- 받은 자료는 사이트 비밀번호로 암호화해 `st/_list.bin`(종목 표·일정)과 `st/<심볼>.bin`으로 싣는다. 받아서 쌓아 둔 자료는 `st/_state.bin`(콘텐츠 키로 암호화)으로 사이트에 올려 두고 다음 실행이 이어 쓴다.
- 수집이 통째로 실패하면 사이트에 올라가 있던 지난 화면을 그대로 다시 싣는다. 종목 하나만 실패하면 그 종목만 지난 자료로 둔다.
- GitHub Secret: `RS_DART_API_KEY`(DART 공시), `RS_SEC_USER_AGENT`(SEC가 요구하는 연락처). 이 Mac에서는 `~/.config/rs-dashboard/stocks.env`.
- `stocks/pack.enc`를 올리면 사이트를 바로 다시 만든다(약 6분).

```bash
(cd stocks && npm ci)                                  # 처음 한 번
.venv/bin/python stocks.py list                        # 등록 종목
.venv/bin/python stocks.py probe ORCL                  # 넣기 전에 자료가 받아지는지 확인
.venv/bin/python stocks.py add ORCL --name 오라클 --path "소프트웨어>클라우드"
.venv/bin/python stocks.py analysis ORCL 글.md         # 종목 분석 글
.venv/bin/python stocks.py calls ORCL                  # 콜 목록과 정리 여부
.venv/bin/python stocks.py call ORCL "FY2027 Q2" --management 경영진.md --qa 질의.md
.venv/bin/python stocks.py remove ORCL
git add stocks/pack.enc && git commit -m "종목정리: 오라클 추가" && git push
```

### 콜 정리 자동화

새 실적발표 콜이 생기면 클라우드 예약 작업(Claude)이 정리를 써서 올린다. 종목 분석 글은 자동으로 고치지 않는다.

1. 빌드가 최근 21일 안에 열렸는데 정리가 없는 콜을 `st/_pending.bin`으로 사이트에 올린다(`RS_CALLS_KEY`로 암호화).
2. 예약 작업이 `stocks/RUN_CALLS.md`를 따라 `stock_calls.py prepare`(원문 받기) → 글 쓰기(`stocks/CALLS_GUIDE.md`) → `finish`(공개 키로 암호화해 `claude/calls-…` 가지에 올림)를 돌린다.
3. `.github/workflows/stocks-ingest.yml`이 글을 `stocks/pack.enc`에 합치고 사이트를 다시 만든다. 이미 있는 정리는 덮어쓰지 않는다.

- 원문은 stockanalysis.com 의 공개 원문 페이지에서 받는다. 거기에 없는 종목이나 아직 올라오지 않은 콜은 건너뛰고 다음 실행에서 다시 본다.
- 열린 지 3일이 지나도 거기에 원문이 없는 콜은 이 Mac의 예약 작업(`rs-dashboard-calls-yahoo`, 월~토 10:30)이 Claude 앱의 브라우저로 Yahoo Finance 원문을 읽어 정리한다(`stocks/RUN_CALLS_YAHOO.md`, `stock_calls.py yahoo-list`·`yahoo-finish`). Yahoo·인베스팅닷컴 등은 자동 요청을 받지 않아 클라우드에서는 읽지 못한다. 이 작업은 Mac이 켜져 있고 Claude 앱이 실행 중일 때만 돈다.
- 클라우드 환경의 네트워크 허용 목록에 `stockanalysis.com`, `multiasset2-sys.github.io`가 있어야 한다.
- `RS_CALLS_KEY`는 GitHub Secret, 이 Mac의 `~/.config/rs-dashboard/calls.key`, 클라우드 환경의 환경 변수 세 곳에 같은 값으로 둔다. 이 키로는 대기 목록만 읽을 수 있다.

## 파일

- `build.py` 데이터 수집·계산, `dashboard.html` 생성
- `template.html` 대시보드 화면 (데이터 자리만 비어 있음)
- `industry.py` 업종 분석 탭 자료 (지도 가져오기·암호화 묶음·빌드용 추출)
- `industry/pack.enc` 업종 지도와 서술형 분석의 암호화 묶음
- `stocks.py` 종목정리 탭 (종목 추가·글 넣기, 수집기 실행) / `stocks/` 수집기와 `pack.enc`(종목 목록과 글의 암호화 묶음)
- `stock_calls.py` 콜 정리 예약 작업이 돌리는 명령 / `stocks/RUN_CALLS.md` 실행 절차 / `stocks/CALLS_GUIDE.md` 정리 지침
- `telegram.py` 텔레그램 탭 자료 (새 정리 합치기·암호화 묶음·빌드용 추출)
- `tg_daily.py` 매일 요약: 게시물 수집, 언급 집계, 글 점검, 암호화해 올리기 (클라우드 예약 작업이 돌린다)
- `tg_channels.py` 주간 채널 점검: 등록 채널 재확인, 새 채널 후보 찾기
- `telegram/GUIDE.md` 정리 글 작성 지침 / `telegram/channels.json` 읽을 채널 목록 / `telegram/terms.json`·`names.json` 언급을 셀 낱말과 종목 이름
- `telegram/pack.enc` 텔레그램 정리 글과 언급 집계의 암호화 묶음 / `telegram/history/` 평소와 견줄 지난 구간의 언급 횟수(글 내용 없음)
- `.github/workflows/telegram-ingest.yml` 예약 작업이 올린 정리를 묶음에 합치고 사이트를 다시 만든다
- `run.sh` launchd가 부르는 실행 스크립트
- `com.jastock.rs-dashboard.plist` 예약 설정 원본 (`~/Library/LaunchAgents/`에 복사해 사용)
- `data/rs_data.json` 마지막 계산 결과
