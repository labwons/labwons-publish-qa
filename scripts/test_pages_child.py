# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:45 | 아영   | 신규 생성 — Pages 자식 실행 수명 검증
# └─────────────────────────────────────────────────────
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pages_child as child


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:45 | 아영   | 신규 생성 — 자식 실행과 잠금 수명 회귀
# └─────────────────────────────────────────────────────
class ChildTests(unittest.TestCase):
    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 모의 실행 정보 구성
    # └─────────────────────────────────────────────────────
    def setUp(self):
        self.want = child.expected("49977072374", "49976994596", "b" * 40)
        self.active = dict(self.want, repository={"full_name": child.REPO}, status="in_progress")
        self.done = dict(self.active, status="completed", conclusion="success")
        self.now = 0
        self.log = io.StringIO()

    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 모의 시계 진행
    # └─────────────────────────────────────────────────────
    def sleep(self, seconds):
        self.now += seconds

    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 시간 제한과 로그 모의 검사
    # └─────────────────────────────────────────────────────
    def wait(self, mode, *rows):
        responses = iter(rows)
        with contextlib.redirect_stdout(self.log):
            child.wait_for_child(self.want, mode, 8, read=lambda *_: next(responses),
                                 clock=lambda: self.now, sleep=self.sleep)

    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 지연 후 정상 반영
    # └─────────────────────────────────────────────────────
    def test_delay(self):
        self.wait("bind", (None, "http_404"), (dict(self.active, display_title="QA Pages"), None),
                  (self.active, None))
        logs = [json.loads(row) for row in self.log.getvalue().splitlines()]
        self.assertEqual([r["state"] for r in logs], ["api_pending", "pending", "bound"])
        self.assertEqual(logs[1]["fields"]["display_title"]["state"], "pending")
        self.assertEqual(set(logs[-1]["fields"]), set(self.want))

    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 실행 식별 필드 불일치
    # └─────────────────────────────────────────────────────
    def test_identity_mismatch(self):
        for name in self.want:
            value = {"full_name": "other"} if name == "repository" else "other"
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, "mismatch"):
                self.wait("bind", (dict(self.active, **{name: value}), None))
        self.assertEqual(self.now, 0)

    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 종료 확인 전 잠금 유지
    # └─────────────────────────────────────────────────────
    def test_settle_requires_completed(self):
        for conclusion in ("failure", "cancelled", "success"):
            self.now = 0
            self.wait("settle", (self.active, None), (dict(self.done, conclusion=conclusion), None))
            self.assertEqual(self.now, 3)

    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 취소 실행의 승격 거부
    # └─────────────────────────────────────────────────────
    def test_failed_child_is_not_success(self):
        with self.assertRaisesRegex(RuntimeError, "did not succeed"):
            self.wait("success", (dict(self.done, conclusion="cancelled"), None))

    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 조회 시간 초과 시 해제 거부
    # └─────────────────────────────────────────────────────
    def test_never_release_on_timeout(self):
        for row in ((self.active, None), (None, "http_503"), (dict(self.done, conclusion=None), None)):
            self.now = 0
            with self.assertRaises(TimeoutError):
                self.wait("settle", row, row, row)
            self.assertEqual(self.now, 8)

    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 요청 결과 불명 차단
    # └─────────────────────────────────────────────────────
    def test_ambiguous_post(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "RUNNER_TEMP": tmp, "GITHUB_RUN_ID": "123", "COMMIT": "a" * 40,
            "DISPATCH_OUTCOME": "failure"
        }), patch("sys.argv", ["pages_child.py", "settle"]):
            marker = Path(tmp) / "pages-dispatch"
            with self.assertRaises(FileNotFoundError):
                child.main()
            marker.write_text("unknown")
            with self.assertRaises(ValueError):
                child.main()
            marker.write_text("not_sent")
            child.main()

    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 일시 오류와 접근 거부 구분
    # └─────────────────────────────────────────────────────
    def test_api_errors(self):
        with patch("subprocess.run") as request:
            for code in (404, 429, 503):
                request.return_value = subprocess.CompletedProcess([], 1, "", f"gh: unavailable (HTTP {code})")
                self.assertEqual(child.fetch(123, 1), (None, f"http_{code}"))
            request.return_value = subprocess.CompletedProcess([], 1, "", "denied (HTTP 403)")
            with self.assertRaisesRegex(RuntimeError, "403"):
                child.fetch(123, 1)
            request.side_effect = subprocess.TimeoutExpired([], 1)
            self.assertEqual(child.fetch(123, 1), (None, "request_timeout"))

    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-17 13:45 | 아영   | 신규 생성 — 종료 확인과 ETag 해제 순서
    # └─────────────────────────────────────────────────────
    def test_workflow_gate(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/deploy-approved.yml").read_text()
        self.assertLess(workflow.index("printf 'unknown"), workflow.index("id=$(gh api -X POST"))
        self.assertLess(workflow.index("pages_child.py settle"), workflow.index("steps.child_settled.outcome == 'success'"))
        self.assertLess(workflow.index("steps.child_settled.outcome == 'success'"), workflow.index("client.delete_object"))
        self.assertIn("Key=key, IfMatch=etag", workflow)
