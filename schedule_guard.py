"""GitHub 예약 실행이 빠졌을 때 이 Mac에서 대신 실행시킨다 (launchd: com.jastock.rs-schedule-guard).

- 평일 16:30: 오늘 16:00 이후(정기 예약 16:17) 사이트 갱신이 한 번도 없었으면 full 모드로 실행한다.
- 토요일 11:00: 오늘 주간 종목 목록 갱신 단계가 돈 실행이 없으면 weekly 모드로 실행한다.
실행시켰거나 확인에 실패하면 Mac 알림을 띄운다. 기록은 logs/schedule_guard.log.

수동 확인:  .venv/bin/python schedule_guard.py auto|daily|weekly [--dry-run]
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

WF = "update.yml"
KST = timezone(timedelta(hours=9))
GH = os.path.expanduser("~/.local/bin/gh")
ROOT = os.path.dirname(os.path.abspath(__file__))


def log(msg: str) -> None:
    print(f"{datetime.now(KST):%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def notify(msg: str) -> None:
    subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "RS 사이트 예약 점검"'],
                   check=False)


def gh(*args: str) -> str:
    return subprocess.run([GH, *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def runs_since(since: datetime) -> list[dict]:
    out = gh("run", "list", "--workflow", WF, "-L", "40", "--json", "databaseId,event,status,conclusion,createdAt")
    res = []
    for r in json.loads(out):
        t = datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00"))
        if t >= since:
            res.append(r)
    return res


def weekly_step_ran(run_id: int) -> bool:
    jobs = json.loads(gh("run", "view", str(run_id), "--json", "jobs"))["jobs"]
    for j in jobs:
        for s in j.get("steps") or []:
            if s.get("name") == "주간 종목 목록 갱신" and s.get("conclusion") not in ("skipped", None, ""):
                return True
        # 아직 도는 중이면 단계 결과가 없다: 예약 실행이면 주간 단계가 돌 것으로 본다
    return False


def main() -> int:
    kind = sys.argv[1] if len(sys.argv) > 1 else ""
    dry = "--dry-run" in sys.argv
    now = datetime.now(KST)
    if kind == "auto":  # launchd가 부를 때: 평일이면 평일 갱신, 토요일이면 주간 갱신을 본다
        kind = "daily" if now.weekday() < 5 else "weekly" if now.weekday() == 5 else ""
        if not kind:
            return 0
    try:
        if kind == "daily":
            since = now.replace(hour=16, minute=0, second=0, microsecond=0)
            done = [r for r in runs_since(since) if r["event"] in ("schedule", "workflow_dispatch")
                    and r["conclusion"] not in ("failure", "cancelled")]
            if done:
                log(f"평일 갱신 확인: 16시 이후 실행 {len(done)}건 있음, 할 일 없음")
                return 0
            mode = "full"
        elif kind == "weekly":
            since = now.replace(hour=0, minute=0, second=0, microsecond=0)
            done = []
            for r in runs_since(since):
                if r["event"] == "schedule" and r["status"] != "completed":
                    done.append(r)  # 예약 실행이 도는 중
                elif r["conclusion"] == "success" and weekly_step_ran(r["databaseId"]):
                    done.append(r)
            if done:
                log(f"주간 갱신 확인: 오늘 주간 목록 갱신 실행 {len(done)}건 있음, 할 일 없음")
                return 0
            mode = "weekly"
        else:
            print(__doc__)
            return 2
        if dry:
            log(f"[시험] 빠진 것으로 판단: {mode} 모드로 실행할 차례")
            return 0
        gh("workflow", "run", WF, "-f", f"mode={mode}")
        log(f"GitHub 예약 실행이 빠져 {mode} 모드로 직접 실행했습니다")
        notify(f"GitHub 예약 실행이 빠져 사이트 갱신({mode})을 대신 시작했습니다")
        return 0
    except Exception as e:  # gh 로그인 만료, 네트워크 끊김 등
        log(f"확인 실패: {e}")
        notify("예약 실행 확인에 실패했습니다. logs/schedule_guard.log를 보세요")
        return 1


if __name__ == "__main__":
    sys.exit(main())
