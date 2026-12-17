# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:45 | 아영   | 신규 생성 — Pages 자식 실행 수명 검증
# └─────────────────────────────────────────────────────
"""Read only the Pages run returned by this W3 dispatch. Never redispatch."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = "labwons/labwons-publish-qa"


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:45 | 아영   | 신규 생성 — 자식 실행의 고정 필드 구성
# └─────────────────────────────────────────────────────
def expected(run, parent, sha):
    if not (re.fullmatch("[1-9][0-9]*", run) and re.fullmatch("[1-9][0-9]*", parent)
            and run != parent and re.fullmatch("[a-f0-9]{40}", sha)):
        raise ValueError("invalid dispatch identity")
    return {"repository": REPO, "id": int(run), "path": ".github/workflows/deploy.yml",
            "head_branch": "main", "event": "workflow_dispatch", "head_sha": sha,
            "display_title": f"QA Pages W3-{parent} @ {sha}", "run_attempt": 1}


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:45 | 아영   | 신규 생성 — 조회 시간 제한과 오류 분류
# └─────────────────────────────────────────────────────
def fetch(run, timeout):
    try:
        response = subprocess.run(["gh", "api", f"repos/{REPO}/actions/runs/{run}"],
                                  capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "request_timeout"
    if response.returncode:
        match = re.search(r"HTTP (\d{3})", response.stderr)
        code = int(match[1]) if match else 0
        if code in (404, 408, 429) or 500 <= code < 600:
            return None, f"http_{code}"
        raise RuntimeError(f"Pages metadata unavailable (HTTP {code})")
    return json.loads(response.stdout), None


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:45 | 아영   | 신규 생성 — 필드별 지연과 불일치 구분
# └─────────────────────────────────────────────────────
def compare(want, run):
    values = dict(run, repository=(run.get("repository") or {}).get("full_name"))
    diagnostics = {}
    pending = mismatch = False
    for key, target in want.items():
        value = values.get(key)
        if type(value) is type(target) and value == target:
            state = "match"
        elif value in (None, "") or (key == "display_title" and value == "QA Pages"):
            state = "pending"
            pending = True
        else:
            state = "mismatch"
            mismatch = True
        diagnostics[key] = {"state": state, "expected": target, "observed": value}
    return ("mismatch" if mismatch else "pending" if pending else "bound"), diagnostics


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:45 | 아영   | 신규 생성 — 제한 시간 내 결속 및 종료 확인
# └─────────────────────────────────────────────────────
def wait_for_child(want, mode, seconds, read=fetch, clock=time.monotonic, sleep=time.sleep):
    start = clock()
    deadline = start + seconds
    attempt = 0
    while clock() < deadline:
        attempt += 1
        run, error = read(want["id"], min(10, max(0.001, deadline - clock())))
        state, fields = ("api_pending", {}) if error else compare(want, run)
        status, conclusion = (run or {}).get("status"), (run or {}).get("conclusion")
        print(json.dumps(dict(mode=mode, attempt=attempt, elapsed=round(clock()-start, 3),
                              child=want["id"], state=state, error=error, fields=fields,
                              status=status, conclusion=conclusion), ensure_ascii=True), flush=True)
        if state == "mismatch":
            raise RuntimeError("child binding mismatch")
        if clock() >= deadline:
            break
        if state == "bound":
            if mode == "bind":
                return
            if status == "completed" and conclusion:
                if mode == "success" and conclusion != "success":
                    raise RuntimeError("Pages did not succeed")
                return
        sleep(min(3, max(0, deadline - clock())))
    raise TimeoutError(f"{mode}: child unconfirmed after {seconds}s")


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:45 | 아영   | 신규 생성 — 요청 상태별 잠금 해제 전 검사
# └─────────────────────────────────────────────────────
def main():
    mode = sys.argv[1]
    timeout = {"bind": 60, "success": 60, "settle": 120}[mode]
    marker = Path(os.environ["RUNNER_TEMP"]) / "pages-dispatch"
    if mode == "settle" and os.environ.get("DISPATCH_OUTCOME") == "skipped" and not marker.exists():
        print("No Pages dispatch attempted")
        return
    run = marker.read_text().strip()
    if mode == "settle" and run == "not_sent":
        print("Dispatch stopped before POST")
        return
    want = expected(run, os.environ["GITHUB_RUN_ID"], os.environ["COMMIT"])
    wait_for_child(want, mode, timeout)


if __name__ == "__main__":
    main()
