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

- 비밀번호 바꾸기: `gh secret set RS_PASSWORD -R multiasset2-sys/rs-dashboard` 후 워크플로를 한 번 실행한다.
  기억해 둔 기기는 새 비밀번호를 다시 물어본다.
- Secret이 비어 있으면 워크플로가 실패하고, 공개로 올리지 않는다(기존 사이트는 그대로).
- 로컬에서 `RS_PASSWORD` 없이 `build.py`를 돌리면 암호화하지 않은 `dashboard.html`을 만든다.
- 코드는 공개 저장소에 그대로 보인다. 숨겨지는 것은 계산된 데이터다. 10자 이상, 추측하기 어려운 비밀번호를 쓴다.

## 보기

사이트를 연다. 열어 둔 페이지는 10분마다 스스로 새로고침한다(차트를 고정해 두었거나 입력 중이면 미룬다).
제목 옆에 "한국 12/10 10:35 장중" 또는 "한국 12/10 종가"처럼 한국 데이터 시점이 나온다.

## 자동 갱신 시각 (한국 시간)

| 시각 | 요일 | 계산 범위 | 반영 내용 |
|---|---|---|---|
| 07:30 | 화~토 | 전체 (`RS_MODE=full`) | 전날 밤 미국장 마감 + 한국 전날 종가 |
| 09:35, 10:05 ~ 14:35 (30분마다), 15:05 | 월~금 | 한국만 (`RS_MODE=kr`) | 한국 장중 현재가 |
| 15:45 | 월~금 | 한국만 (`RS_MODE=kr`) | 한국 장 마감 종가 |

한국만 계산할 때는 지금 사이트에 올라가 있는 미국 데이터를 비밀번호로 풀어 그대로 다시 쓴다(약 3분).
사이트 데이터를 풀지 못하면(비밀번호를 바꾼 직후 등) 자동으로 전체를 다시 계산한다(약 10분).
한국 휴장일에도 예약은 돌지만 새 시세가 없어 결과는 같다.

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

## 파일

- `build.py` 데이터 수집·계산, `dashboard.html` 생성
- `template.html` 대시보드 화면 (데이터 자리만 비어 있음)
- `run.sh` launchd가 부르는 실행 스크립트
- `com.jastock.rs-dashboard.plist` 예약 설정 원본 (`~/Library/LaunchAgents/`에 복사해 사용)
- `data/rs_data.json` 마지막 계산 결과
