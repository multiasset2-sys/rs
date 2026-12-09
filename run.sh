#!/bin/zsh
# RS 대시보드 데이터 갱신. launchd가 호출한다. 직접 실행해도 된다.
cd "${0:A:h}" || exit 1
mkdir -p logs
# 로그가 1MB를 넘으면 한 단계 보관
if [[ -f logs/build.log && $(stat -f%z logs/build.log) -gt 1048576 ]]; then
  mv logs/build.log logs/build.log.1
fi
run() {
  echo "===== $(date '+%Y-%m-%d %H:%M:%S') 시작"
  .venv/bin/python build.py
  echo "===== $(date '+%Y-%m-%d %H:%M:%S') 종료 (코드 $?)"
}
if [[ -t 1 ]]; then
  # 터미널에서 직접 실행하면 진행 상황을 화면에도 보여준다
  run 2>&1 | tee -a logs/build.log
else
  run >> logs/build.log 2>&1
fi
