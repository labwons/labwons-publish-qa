# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 15:20 | 가희   | 신규 생성 — ISS-0020 단일 배포 실행기(검증·잠금·공개 검증·
# │                  |        | 승격·정리). 승인 문서(release/approval.json)만 보고 판정한다.
# │ 2026-12-17 16:30 | 가희   | 승격 직전 재검증(main·잠금·승인 지문·포인터 ETag), 부분 실패
# │                  |        | 재개 시 영수증·단발 기록 동일 유지, 실패 시 본인 잠금 조건부 회수
# │ 2026-12-17 17:40 | 가희   | 포인터 조건부 쓰기 직전 재확인·필수 입력 누락 차단, 실제 R2
# │                  |        | 객체 기준 거래 재개, R2 승격 상태 기준 잠금 회수, 기존 QA 읽기/쓰기
# │                  |        | 자격 재사용·`qa-deploy`+`refs/heads/main` 범위 제한
# └─────────────────────────────────────────────────────
# │ 2026-12-18 08:30 | 가희   | 최종 결함 보완 4건 — 비숨김 증빙(`qa-artifacts/`)과 누락·비밀 검사,
# │                  |        | 승격 게이트마다 실제 원격 main 재조회, GITHUB_TOKEN/GH_TOKEN 통일,
# │                  |        | 잠금 임대 잔여(승인 대기) 검증 — TTL 연장 없음
# └─────────────────────────────────────────────────────
"""ISS-0020 — QA 저장소(`labwons/labwons-publish-qa`) 단일 배포 실행기.

이 파일은 **QA 저장소의 `scripts/qa_release.py`** 로 등록하는 인계본이다. 커널 저장소는 비공개라
공개 QA 저장소에서 `manager.qa_release` 를 가져올 수 없어, 같은 규칙을 표준 라이브러리만으로 옮겨
적었다. 판정 규칙의 동일성은 커널 `apps/manager/tests/test_qa_release.py::QaRepoScriptParityTests`
가 같은 fixture 로 두 구현을 대조해 보증한다.

역할
    검증(verify) · 공유 잠금 획득(acquire) · 공개 검증(verify-public) · 승격(promote) ·
    정리(cleanup). 모든 판정은 `release/approval.json` 의 지문·이력·상태 전이만 본다.
    실행 코드에는 사고별 SHA·경로 상수가 없다.

안전 경계
    ㆍR2 버킷은 `labwons-database-qa` 정확히 하나. 운영 버킷 이름이면 쓰기 전에 중단한다.
    ㆍ쓰기 자격은 **기존 QA 읽기·쓰기 쌍**(`R2_QA_ACCESS_KEY_ID`·`R2_QA_SECRET_ACCESS_KEY`)을
      그대로 쓰고 신규 토큰을 요구하지 않는다. 읽기 전용 확인은 `R2_QA_READ_*` 다.
    ㆍ쓰기는 승인 환경 `qa-deploy` + `refs/heads/main` 에서만 허용하고, 운영 R2 자격
      (`R2_ACCOUNT_ID`·`R2_ACCESS_KEY_ID` 등)이 실행면에 있으면 쓰기 전에 중단한다.
    ㆍ쓰기는 조건부(`If-None-Match: *` / `If-Match: <etag>`)로만 한다. 경합에서 지면 실패다.
    ㆍ공유 잠금은 `locks/isolated-eod.lock` 하나. 배포·검증·승격이 모두 성공으로 끝나기 전에는
      해제하지 않는다.
    ㆍGitHub API 조회는 필드별로 기대·관측·판정을 남기고, 일시적 불일치(404/408/429/5xx·누락
      필드)만 3초 간격·최대 60초 창에서 다시 본다. 명시적 불일치는 즉시 거부한다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Mapping, Optional, Sequence

APPROVAL_VERSION = 1
APPROVAL_KIND = "qa-release-approval"
#: 커널 계약(`manager.qa_release`)과 같은 규칙 표 식별자 — 커널
#: `QaRepoScriptParityTests` 가 이 값을 대조한다(항목 6: 단일 소스 표지).
CONTRACT_VERSION = "qa-release-1"
CONTRACT_RULES = (
    "approval.schema", "approval.transition", "approval.history", "approval.pointer",
    "approval.expiry", "approval.rights", "inputs.verify", "observe.fields",
    "promote.preconditions", "promote.receipt", "promote.resume", "cleanup.decision",
    "cleanup.reclaim",
    # 2026-12-18 최종 결함 보완 4건 — 커널과 같은 커밋에서 함께 지켜야 하는 규칙
    "promote.remote_main", "promote.lease_margin", "evidence.bundle", "token.single_source",
    # 2026-12-18 최종 QA P0 — 생산자가 남긴 성공 판정을 소비자가 다시 검증한다
    "evidence.success_verdict",
)
QA_REPOSITORY = "labwons/labwons-publish-qa"
QA_BUCKET = "labwons-database-qa"
WORKFLOW_PATH = ".github/workflows/deploy.yml"
SITE_ORIGIN = "https://labwons.github.io/labwons-publish-qa"
SHARED_LOCK_KEY = "locks/isolated-eod.lock"
LEGACY_POINTER_KEY = "deployments/pages.json"
LOCK_TTL_MINUTES = 120

STATE_LEGACY = "legacy_root"
STATE_SYSTEM = "system_mounted"
STATE_SERVICE = "service_switched"
TRANSITIONS = {
    "system_mount": (STATE_LEGACY, STATE_SYSTEM),
    "system_update": (STATE_SYSTEM, STATE_SYSTEM),
    "system_rollback": (STATE_SYSTEM, STATE_LEGACY),
    "service_switch": (STATE_SYSTEM, STATE_SERVICE),
    "service_update": (STATE_SERVICE, STATE_SERVICE),
    "service_rollback": (STATE_SERVICE, STATE_SYSTEM),
}
ROLLBACK_TRANSITIONS = frozenset(name for name in TRANSITIONS if name.endswith("_rollback"))

RELEASE_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ETAG_PATTERN = re.compile(r"^[0-9A-Fa-f]{32}$")
BUILD_ID_PATTERN = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")
MAX_TTL_HOURS = 72
APPROVED_SKEW_MINUTES = 10
PROPAGATION_WINDOW_SECONDS = 60.0
PROPAGATION_INTERVAL_SECONDS = 3.0
SINGLE_REQUEST_TIMEOUT_SECONDS = 10.0
TRANSIENT_STATUSES = frozenset({404, 408, 425, 429, 500, 502, 503, 504})
HTTP_RETRY_STATUSES = frozenset({404, 408, 425, 429, 500, 502, 503, 504})

# ── P0-02: 승격 게이트마다 실제 원격 main 재조회 ─────────────────────
GITHUB_API_BASE = "https://api.github.com"
REMOTE_MAIN_URL = GITHUB_API_BASE + "/repos/{repository}/git/ref/heads/main"
TOKEN_ENV_NAMES = ("GITHUB_TOKEN", "GH_TOKEN")

# ── P1-02: 잠금 임대(120분)와 `qa-deploy` 승인 대기 ─────────────────
LEASE_SAFETY_MARGIN_MINUTES = 15

# ── P0-01: 증빙 번들(비숨김 디렉터리) ────────────────────────────────
EVIDENCE_DIR = "qa-artifacts"
EVIDENCE_FILES = ("verify.json", "lock.json", "lock-status.json", "public.json",
                  "run.json", "promote.json", "cleanup.json")
EVIDENCE_REQUIRED_FIELDS = {
    "verify.json": ("verdict", "approval_sha256", "main_sha", "target_commit"),
    "lock.json": ("owner", "uuid", "generation", "expires_at"),
    "lock-status.json": ("verdict", "remaining_seconds", "expires_at"),
    "public.json": ("verdict",),
    "run.json": ("verdict",),
    "promote.json": ("status", "pointer_key", "receipt_key"),
    "cleanup.json": ("release", "reclaim", "reason"),
}
#: 파일별 **성공 판정 값** — 필수 필드 존재만으로는 부족하고 그 판정이 성공이어야 한다(P0).
#: `lock-status.json` 은 상태 기록(`OK`·`EXPIRING`·`EXPIRED`·`TAKEN-OVER`)이라 제외한다.
EVIDENCE_SUCCESS_VERDICTS = {
    "verify.json": "PASS",
    "public.json": "PASS",
    "run.json": "PASS",
}
EVIDENCE_SECRET_PATTERNS = (
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer-token", re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}")),
    ("url-credential", re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s:@]{6,}@")),
)
EVIDENCE_CREDENTIAL_ENV = ("R2_QA_ACCESS_KEY_ID", "R2_QA_SECRET_ACCESS_KEY",
                           "R2_QA_READ_ACCESS_KEY_ID", "R2_QA_READ_SECRET_ACCESS_KEY",
                           "R2_QA_ACCOUNT_ID", "GITHUB_TOKEN", "GH_TOKEN")


class ApprovalError(RuntimeError):
    """승인 계약 위반 — 다시 실행해도 같은 결과다."""


class Blocked(RuntimeError):
    """선행·권리·만료 조건 미충족 — 판단 전 실행 금지."""


# ── 공통 유틸 ───────────────────────────────────────────────────────
def utcnow(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)


def parse_iso(value, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise ApprovalError(f"{label} 시각 형식이 아닙니다: {value!r}") from None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def assert_relative_path(value, label: str) -> str:
    text = str(value or "")
    if not text or "\\" in text or "\x00" in text:
        raise ApprovalError(f"{label} 경로가 올바르지 않습니다: {value!r}")
    path = PurePosixPath(text)
    if path.is_absolute() or any(part in ("..", ".") for part in path.parts):
        raise ApprovalError(f"{label} 경로가 상위로 벗어납니다: {value!r}")
    return path.as_posix()


def fingerprint_of_records(records: Sequence[Mapping]) -> str:
    digest = hashlib.sha256()
    for record in sorted(records, key=lambda item: str(item["path"])):
        digest.update(f"{record['path']}|{record['sha256']}\n".encode("utf-8"))
    return "sha256:" + digest.hexdigest()


def approval_digest(document: Mapping) -> str:
    """승인 문서 자체의 지문 — `verify` 잡이 본 문서와 `promote` 가 쓰는 문서를 묶는다."""
    return hashlib.sha256(canonical_bytes(document)).hexdigest()


def docs_state(paths: Iterable[str]) -> str:
    names = set(paths)
    if "system/index.html" in names:
        return STATE_SERVICE if "src/THIRD_PARTY_NOTICES.txt" in names else STATE_SYSTEM
    if any(str(name).startswith("src/") for name in names):
        raise ApprovalError("혼합 상태입니다 — system/ 없이 서비스 자산이 있습니다")
    if "index.html" not in names:
        raise ApprovalError("docs/index.html 이 없습니다 — 배포 대상 트리가 아닙니다")
    return STATE_LEGACY


def tree_records(directory) -> list[dict]:
    """디렉터리 → 정렬된 `{path, sha256, size}`(심볼릭 링크 거부)."""
    from pathlib import Path

    root = Path(directory)
    if not root.is_dir():
        raise ApprovalError(f"docs 디렉터리가 없습니다: {root}")
    records = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ApprovalError(f"심볼릭 링크 금지: {path}")
        if path.is_file():
            data = path.read_bytes()
            records.append({"path": path.relative_to(root).as_posix(),
                            "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
    if not records:
        raise ApprovalError("docs 트리가 비어 있습니다")
    return records


# ── 승인 문서 검증 (커널 규칙의 거울) ──────────────────────────────
def verify_approval(document: Mapping, *, now: Optional[datetime] = None) -> dict:
    if not isinstance(document, Mapping):
        raise ApprovalError("승인 문서가 JSON 객체가 아닙니다")
    if document.get("version") != APPROVAL_VERSION or document.get("kind") != APPROVAL_KIND:
        raise ApprovalError("승인 문서 버전/종류가 다릅니다")
    if not RELEASE_ID_PATTERN.fullmatch(str(document.get("release_id") or "")):
        raise ApprovalError("release_id 는 32자리 16진수여야 합니다")
    if str(document.get("repository") or "") != QA_REPOSITORY:
        raise ApprovalError("승인 문서의 대상 저장소가 QA 저장소가 아닙니다")
    if str(document.get("workflow") or "") != WORKFLOW_PATH:
        raise ApprovalError("승인 문서의 워크플로 경로가 단일 배포 워크플로가 아닙니다")
    if str(document.get("bucket") or "") != QA_BUCKET:
        raise ApprovalError("승인 문서의 버킷이 격리 QA 버킷이 아닙니다")
    track = str(document.get("track") or "")
    if track not in ("system", "service"):
        raise ApprovalError(f"트랙이 올바르지 않습니다: {track!r}")
    transition = str(document.get("transition") or "")
    if transition not in TRANSITIONS:
        raise ApprovalError(f"알 수 없는 전환 종류입니다: {transition!r}")
    stage = document.get("stage") or {}
    if not isinstance(stage, Mapping):
        raise ApprovalError("stage 는 객체여야 합니다")
    expected = TRANSITIONS[transition]
    if str(stage.get("from") or "") != expected[0] or str(stage.get("to") or "") != expected[1]:
        raise ApprovalError(f"전환 {transition} 은 {expected[0]}→{expected[1]} 만 허용합니다")
    if not BUILD_ID_PATTERN.fullmatch(str(document.get("build_id") or "")):
        raise ApprovalError("build_id 형식이 아닙니다")
    scope = str(document.get("scope") or "")
    if scope not in ("isolated", "public"):
        raise ApprovalError(f"배포 범위가 올바르지 않습니다: {scope!r}")
    rights = document.get("rights") or {}
    if not isinstance(rights, Mapping):
        raise ApprovalError("rights 는 객체여야 합니다")
    if stage["to"] == STATE_SERVICE and scope != "public":
        raise ApprovalError("서비스 트랙 공개는 public 범위로만 승인할 수 있습니다")
    if scope == "public" and not (rights.get("rights_complete") and rights.get("live_deploy_allowed")):
        raise Blocked("공개 배포 권리가 확인되지 않았습니다 — 실환경 배포 차단")

    for role in ("source", "target"):
        section = document.get(role)
        if not isinstance(section, Mapping):
            raise ApprovalError(f"승인 문서 {role} 절이 없습니다")
        if not COMMIT_PATTERN.fullmatch(str(section.get("docs_tree_sha") or "")):
            raise ApprovalError(f"{role} docs 트리 SHA 형식이 아닙니다")
        if role == "source" and not COMMIT_PATTERN.fullmatch(str(section.get("commit") or "")):
            raise ApprovalError("출발 커밋 SHA 형식이 아닙니다")
        files = section.get("files")
        if not isinstance(files, list) or not files:
            raise ApprovalError(f"{role} 파일 목록이 비어 있습니다")
        paths = [str(item.get("path") or "") for item in files if isinstance(item, Mapping)]
        if len(paths) != len(files) or len(set(paths)) != len(paths):
            raise ApprovalError(f"{role} 파일 목록에 중복·형식 오류가 있습니다")
        if paths != sorted(paths):
            raise ApprovalError(f"{role} 파일 목록은 경로순으로 정렬되어야 합니다")
        for item in files:
            assert_relative_path(item.get("path"), f"{role} 파일")
            if not SHA256_PATTERN.fullmatch(str(item.get("sha256") or "")):
                raise ApprovalError(f"{role} 파일 sha256 형식 오류: {item.get('path')}")
            if not isinstance(item.get("size"), int) or int(item["size"]) < 0:
                raise ApprovalError(f"{role} 파일 크기 형식 오류: {item.get('path')}")
        if str(section.get("fingerprint") or "") != fingerprint_of_records(files):
            raise ApprovalError(f"{role} 트리 지문이 파일 목록과 다릅니다")
    source, target = document["source"], document["target"]
    if str(source.get("state") or "") != stage["from"]:
        raise ApprovalError("source.state 가 stage.from 과 다릅니다")
    if str(target.get("state") or "") != stage["to"]:
        raise ApprovalError("target.state 가 stage.to 와 다릅니다")
    source_paths = {str(item["path"]) for item in source["files"]}
    target_paths = {str(item["path"]) for item in target["files"]}
    if sorted(source_paths - target_paths) != list(document.get("removed_paths") or []):
        raise ApprovalError("removed_paths 가 출발·대상 트리 차이와 다릅니다")
    if sorted(target_paths - source_paths) != list(document.get("added_paths") or []):
        raise ApprovalError("added_paths 가 출발·대상 트리 차이와 다릅니다")
    source_hashes = {str(item["path"]): str(item["sha256"]) for item in source["files"]}
    target_hashes = {str(item["path"]): str(item["sha256"]) for item in target["files"]}
    modified = sorted(path for path in source_paths & target_paths
                      if source_hashes[path] != target_hashes[path])
    if modified != list(document.get("modified_paths") or []):
        raise ApprovalError("modified_paths 가 출발·대상 트리 차이와 다릅니다")

    history = document.get("history") or {}
    for name in ("base_commit", "require_first_parent"):
        if not COMMIT_PATTERN.fullmatch(str(history.get(name) or "")):
            raise ApprovalError(f"history.{name} 커밋 SHA 형식이 아닙니다")
    accepted = history.get("accepted") or []
    if not isinstance(accepted, list) or any(
            not COMMIT_PATTERN.fullmatch(str(item)) for item in accepted):
        raise ApprovalError("history.accepted 는 커밋 SHA 목록이어야 합니다")
    if str(history["require_first_parent"]) not in {str(item) for item in accepted}:
        raise ApprovalError("require_first_parent 가 accepted 이력에 없습니다")
    if str(source.get("commit")) in {str(item) for item in accepted}:
        raise ApprovalError("출발 커밋이 이력 허용 목록에 들어 있습니다")
    allowed = set(history.get("allowed_paths") or [])
    deletions = set(history.get("allowed_deletions") or [])
    if not allowed and not deletions:
        raise ApprovalError("허용 코드 경로가 비어 있습니다")
    if any(str(path).startswith("docs/") for path in allowed | deletions):
        raise ApprovalError("docs/ 경로는 코드 허용 목록에 넣을 수 없습니다")
    if allowed & deletions:
        raise ApprovalError("같은 경로를 변경·삭제 허용 목록에 동시에 둘 수 없습니다")

    pointer = document.get("pointer") or {}
    if not isinstance(pointer, Mapping):
        raise ApprovalError("승인 문서 pointer 절이 없습니다")
    if str(pointer.get("key") or "") != pointer_key(track):
        raise ApprovalError("pointer.key 가 트랙 포인터 키와 다릅니다")
    if pointer.get("body_sha256") is not None:
        if not ETAG_PATTERN.fullmatch(str(pointer.get("etag") or "")):
            raise ApprovalError("pointer.etag 는 따옴표 없는 32자리 16진수여야 합니다")
        if not SHA256_PATTERN.fullmatch(str(pointer.get("body_sha256") or "")):
            raise ApprovalError("pointer.body_sha256 형식 오류")
        if str(pointer.get("stage") or "") != stage["from"]:
            raise ApprovalError("pointer.stage 가 전환 출발 단계와 다릅니다")
        if not COMMIT_PATTERN.fullmatch(str(pointer.get("commit") or "")):
            raise ApprovalError("pointer.commit 형식 오류")
        if not SHA256_PATTERN.fullmatch(str(pointer.get("tree_fingerprint") or "").split(":")[-1]):
            raise ApprovalError("pointer.tree_fingerprint 형식 오류")
        if not BUILD_ID_PATTERN.fullmatch(str(pointer.get("build_id") or "")):
            raise ApprovalError("pointer.build_id 형식이 아닙니다")
        if not str(pointer.get("receipt_key") or "").startswith(f"qa/{track}/receipts/"):
            raise ApprovalError("pointer.receipt_key 가 트랙 영수증 키 공간과 다릅니다")
    elif transition != "system_mount":
        raise ApprovalError("포인터가 없는 상태는 최초 마운트에서만 허용합니다")
    legacy = document.get("legacy_root") or {}
    if legacy.get("body_sha256") is not None:
        if not ETAG_PATTERN.fullmatch(str(legacy.get("etag") or "")):
            raise ApprovalError("legacy_root.etag 형식 오류")
        if not SHA256_PATTERN.fullmatch(str(legacy.get("body_sha256") or "")):
            raise ApprovalError("legacy_root.body_sha256 형식 오류")

    approved = parse_iso(document.get("approved_at"), "approved_at")
    expires = parse_iso(document.get("expires_at"), "expires_at")
    stamp = utcnow(now)
    if expires <= approved:
        raise ApprovalError("승인 만료 시각이 승인 시각보다 빠릅니다")
    if expires - approved > timedelta(hours=MAX_TTL_HOURS):
        raise ApprovalError(f"승인 유효 기간이 {MAX_TTL_HOURS}시간을 넘습니다")
    if approved > stamp + timedelta(minutes=APPROVED_SKEW_MINUTES):
        raise ApprovalError("승인 시각이 현재보다 미래입니다")
    if expires <= stamp:
        raise Blocked("승인이 만료되었습니다 — 새 승인 문서가 필요합니다")
    return dict(document)


def pointer_key(track: str) -> str:
    return f"qa/{track}/deployments/pages.json"


def receipt_key(track: str, build_id: str, run_id: str) -> str:
    return f"qa/{track}/receipts/{build_id}/{run_id}.json"


def release_record_key(track: str, release_id: str) -> str:
    if not RELEASE_ID_PATTERN.fullmatch(str(release_id or "")):
        raise ApprovalError("release_id 형식이 아닙니다")
    return f"qa/{track}/releases/{release_id}.json"


def verify_release_inputs(document: Mapping, *, target_commit: str, first_parent: str,
                          main_sha: str, changed_paths: Sequence[str],
                          target_tree_records: Sequence[Mapping],
                          run_attempt: int = 1,
                          now: Optional[datetime] = None) -> dict:
    """실행 입력 판정 — 커널 `verify_release_inputs` 와 같은 규칙."""
    approval = verify_approval(document, now=now)
    checks: dict[str, bool] = {}
    checks["target_commit_format"] = bool(COMMIT_PATTERN.fullmatch(str(target_commit or "")))
    checks["main_points_at_target"] = str(main_sha or "") == str(target_commit or "")
    checks["first_parent_is_registered"] = str(first_parent or "") == str(
        approval["history"]["require_first_parent"])
    checks["target_is_not_source"] = str(target_commit) != str(approval["source"]["commit"])
    checks["run_attempt_positive"] = int(run_attempt or 0) >= 1
    changed = sorted({assert_relative_path(path, "변경 경로") for path in changed_paths})
    allowed = set(approval["history"]["allowed_paths"])
    deletions = set(approval["history"]["allowed_deletions"])
    unexpected = sorted(set(changed) - allowed - deletions)
    checks["code_diff_within_approval"] = not unexpected
    checks["docs_untouched_by_code_diff"] = not any(path.startswith("docs/")
                                                    for path in changed)
    records = sorted(({"path": str(item["path"]), "sha256": str(item["sha256"]),
                       "size": int(item["size"])} for item in target_tree_records),
                     key=lambda item: item["path"])
    integrity = verify_tree_records(approval["target"]["files"], records)
    checks["target_tree_fingerprint"] = integrity["fingerprint"] == approval["target"]["fingerprint"]
    checks["target_state"] = docs_state(item["path"] for item in records) == approval["stage"]["to"]
    if approval["track"] == "system":
        track_records = [item for item in records if item["path"].startswith("system/")]
    else:
        track_records = [item for item in records if not item["path"].startswith("system/")
                         and item["path"] != "robots.txt"]
    checks["target_track_fingerprint"] = fingerprint_of_records(track_records) == str(
        approval["target"].get("track_fingerprint") or "")
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        raise ApprovalError("실행 입력이 승인 문서와 다릅니다: " + ", ".join(failed))
    return {"verdict": "PASS", "release_id": approval["release_id"],
            "transition": approval["transition"], "target_commit": str(target_commit),
            # 승격 잡이 이 값을 **검증 시점의 기준**으로 이어받아 지금 값과 대조한다(P0-02).
            "main_sha": str(main_sha),
            "changed_paths": changed, "unexpected": unexpected, "checks": checks,
            "target_fingerprint": integrity["fingerprint"], "scope": approval["scope"]}


def verify_tree_records(expected: Sequence[Mapping], observed: Sequence[Mapping]) -> dict:
    """기록 대 기록 대조(실행기는 파일을 직접 읽어 기록을 만든다)."""
    wanted = {str(item["path"]): item for item in expected}
    actual = {str(item["path"]): item for item in observed}
    problems: list[dict] = []
    for name in sorted(set(wanted) | set(actual)):
        if name not in actual:
            problems.append({"path": name, "reason": "missing-file"})
        elif name not in wanted:
            problems.append({"path": name, "reason": "unexpected-file"})
        elif actual[name]["sha256"] != wanted[name]["sha256"]:
            problems.append({"path": name, "reason": "sha256-mismatch"})
        elif int(actual[name]["size"]) != int(wanted[name]["size"]):
            problems.append({"path": name, "reason": "size-mismatch"})
    result = {"checked": len(wanted), "problems": problems,
              "fingerprint": fingerprint_of_records(observed), "ok": not problems}
    if problems:
        raise ApprovalError("파일 무결성 대조 실패: " + ", ".join(
            f"{item['path']}({item['reason']})" for item in problems))
    return result


# ── 필드별 관측 판정 ────────────────────────────────────────────────
def judge_field(name: str, expected, observed, *, status: Optional[int] = None,
                error: Optional[str] = None) -> dict:
    if error is not None:
        return {"field": name, "expected": expected, "observed": None,
                "verdict": "transient", "status": status, "note": f"request-error:{error}"}
    if status in (401, 403):
        return {"field": name, "expected": expected, "observed": observed,
                "verdict": "blocked", "status": status, "note": "auth-or-scope"}
    if status in TRANSIENT_STATUSES:
        return {"field": name, "expected": expected, "observed": observed,
                "verdict": "transient", "status": status, "note": "transient-status"}
    if observed is None:
        return {"field": name, "expected": expected, "observed": None,
                "verdict": "transient", "status": status, "note": "missing-field"}
    if str(observed) != str(expected):
        return {"field": name, "expected": expected, "observed": observed,
                "verdict": "mismatch", "status": status, "note": "explicit-mismatch"}
    return {"field": name, "expected": expected, "observed": observed,
            "verdict": "match", "status": status, "note": ""}


def observe_with_retry(fetch: Callable[[], Mapping], expectations: Mapping[str, object], *,
                       sleep: Callable[[float], None] = time.sleep,
                       clock: Callable[[], float] = time.monotonic,
                       window: float = PROPAGATION_WINDOW_SECONDS,
                       interval: float = PROPAGATION_INTERVAL_SECONDS) -> dict:
    started = clock()
    rounds: list[dict] = []
    attempt = 0
    last: list[dict] = []
    while True:
        attempt += 1
        try:
            response = dict(fetch() or {})
        except Exception as error:  # noqa: BLE001 — 조회 실패는 판정 실패로 남긴다
            response = {"status": None, "document": None, "error": type(error).__name__}
        document = response.get("document") or {}
        status = response.get("status")
        verdicts = [judge_field(name, expected, document.get(name), status=status,
                                error=response.get("error"))
                    for name, expected in sorted(expectations.items())]
        last = verdicts
        rounds.append({"attempt": attempt, "elapsed": round(clock() - started, 3),
                       "status": status, "verdicts": verdicts})
        if all(item["verdict"] == "match" for item in verdicts):
            return {"verdict": "PASS", "attempts": attempt,
                    "elapsed": round(clock() - started, 3), "fields": verdicts, "rounds": rounds}
        if any(item["verdict"] in ("blocked", "mismatch") for item in verdicts):
            break
        if clock() - started + interval > window:
            break
        sleep(interval)
    final = "FAIL" if any(item["verdict"] in ("mismatch", "blocked") for item in last) \
        else "UNCONFIRMED"
    return {"verdict": final, "attempts": attempt, "elapsed": round(clock() - started, 3),
            "fields": last, "rounds": rounds}


# ── 이전 포인터 스냅숏 비교 ─────────────────────────────────────────
def canonical_bytes(document: Mapping) -> bytes:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# ── GitHub API 인증·원격 main 재조회 (P1-01·P0-02) ────────────────
def github_token(env: Optional[Mapping[str, str]] = None) -> str:
    """`GITHUB_TOKEN`·`GH_TOKEN` 중 먼저 채워진 값 하나 — 워크플로가 둘을 같은 값으로 준다.

    값은 반환만 하고 로그·증빙에 남기지 않는다.
    """
    source = dict(os.environ if env is None else env)
    for name in TOKEN_ENV_NAMES:
        value = str(source.get(name) or "").strip()
        if value:
            return value
    return ""


#: 테스트·리허설이 바꿔 끼우는 조회 함수(기본은 urllib 직접 조회).
def fetch_remote_main(*, repository: str = QA_REPOSITORY, token: Optional[str] = None,
                      fetch: Optional[Callable] = None) -> dict:
    """**지금 이 순간의** 원격 `main` SHA 를 조회한다 — 이전 관측값을 재사용하지 않는다(P0-02).

    조회 실패(네트워크·인증·형식)는 `Blocked` 다. 추측으로 값을 채우지 않는다.
    """
    caller = fetch or github_json
    url = REMOTE_MAIN_URL.format(repository=repository)
    try:
        response = dict(caller(url, token) or {})
    except Exception as error:  # noqa: BLE001 — 조회 실패는 승격 금지로 옮긴다
        raise Blocked(f"원격 main 조회가 예외로 끝났습니다({type(error).__name__}) — "
                      "승격하지 않습니다") from None
    status = response.get("status")
    document = response.get("document") or {}
    sha = str(((document.get("object") or {}) if isinstance(document, Mapping) else {}).get("sha")
              or "")
    if status != 200 or not COMMIT_PATTERN.fullmatch(sha):
        raise Blocked(f"원격 main 을 조회하지 못했습니다(status={status}) — 승격하지 않습니다")
    return {"sha": sha, "status": status, "repository": repository,
            "ref": "refs/heads/main", "query": "github-api"}


def _call_remote_main(remote_main: Callable) -> dict:
    """게이트가 넘긴 재조회 함수를 불러 결과를 정규화한다 — 실패도 차단으로 옮긴다."""
    try:
        result = remote_main()
    except (ApprovalError, Blocked):
        raise
    except Exception as error:  # noqa: BLE001 — 조회 실패는 승격 금지
        raise Blocked(f"원격 main 재조회가 예외로 끝났습니다({type(error).__name__}) — "
                      "승격하지 않습니다") from None
    if isinstance(result, Mapping):
        return dict(result)
    return {"sha": str(result or "")}


def _checked_remote_sha(remote: Mapping) -> str:
    """재조회 결과의 SHA 형식 확인 — 빈 값·잘린 값은 '조회 실패'로 본다."""
    sha = str(remote.get("sha") or "")
    if not COMMIT_PATTERN.fullmatch(sha):
        raise Blocked("원격 main 재조회 결과가 올바른 SHA 가 아닙니다 — 승격하지 않습니다")
    return sha


def default_remote_main(repository: Optional[str] = None) -> Callable:
    """승격 게이트의 기본 재조회 함수 — 호출될 때마다 **지금** 원격 `main` 을 조회한다."""
    target = str(repository or os.environ.get("GITHUB_REPOSITORY") or QA_REPOSITORY)
    return lambda: fetch_remote_main(repository=target, token=github_token())


def lease_status(lock: Mapping, *, now: Optional[datetime] = None,
                 ttl_minutes: int = LOCK_TTL_MINUTES,
                 margin_minutes: int = LEASE_SAFETY_MARGIN_MINUTES) -> dict:
    """잠금 임대의 잔여·경과·판정 — `qa-deploy` 승인 대기가 수명을 얼마나 썼는지 보인다(P1-02).

    `acquired_at` 필드를 새로 만들지 않고 `expires_at - TTL` 로 획득 시각을 복원한다.
    `elapsed_since_acquire_seconds` 는 검증→배포→공개 검증→승인 대기까지의 경과이며, 이 값이
    TTL 에 가까워지면 승격은 **쓰기 전에** 멈춘다.
    """
    stamp = utcnow(now)
    expires = parse_iso(lock.get("expires_at"), "expires_at")
    remaining = (expires - stamp).total_seconds()
    acquired = expires - timedelta(minutes=ttl_minutes)
    margin_seconds = int(margin_minutes) * 60
    verdict = "EXPIRED" if remaining <= 0 else ("EXPIRING" if remaining <= margin_seconds else "OK")
    return {"expires_at": expires.isoformat(timespec="seconds"),
            "acquired_at": acquired.isoformat(timespec="seconds"),
            "remaining_seconds": int(remaining), "ttl_minutes": int(ttl_minutes),
            "elapsed_since_acquire_seconds": int((stamp - acquired).total_seconds()),
            "margin_seconds": margin_seconds, "expired": remaining <= 0,
            "margin_ok": remaining > margin_seconds, "verdict": verdict}


def assert_lease_usable(lock: Mapping, *, now: Optional[datetime] = None,
                        margin_minutes: int = LEASE_SAFETY_MARGIN_MINUTES) -> dict:
    """승격 전 임대 수명 검사 — 만료·잔여 부족은 **조건부 쓰기 이전에** 중단(P1-02).

    TTL 연장·무조건적 잠금 해제를 해결책으로 쓰지 않는다. 회수는 `cleanup` 이 R2 승격 상태가
    `absent` 일 때만 본인 소유 조건으로 한다.
    """
    state = lease_status(lock, now=now, margin_minutes=margin_minutes)
    if state["expired"]:
        raise Blocked("공유 잠금 임대가 만료되었습니다 — 승인 대기로 수명이 끝났습니다. "
                      "TTL 을 늘이지 않고 중단합니다(새 승인·새 실행 필요)")
    if not state["margin_ok"]:
        raise Blocked(
            f"공유 잠금 임대 잔여 {state['remaining_seconds'] // 60}분이 안전 여유 "
            f"{int(margin_minutes)}분 이하입니다 — 승격하지 않습니다(새 승인·새 실행 필요)")
    return state


def assert_lock_held(store, lock: Mapping, *, now: Optional[datetime] = None) -> dict:
    """공유 잠금 재검증 — 소유자·UUID·세대·만료·ETag (커널 `assert_shared_lock_held` 의 거울)."""
    existing, etag = store.get(SHARED_LOCK_KEY)
    if existing is None:
        raise Blocked("실행 잠금이 사라졌습니다 — 소유권 상실")
    if str(existing.get("owner")) != str(lock.get("owner")):
        raise Blocked("실행 잠금 소유자가 바뀌었습니다 — 소유권 상실")
    if str(existing.get("uuid") or "") != str(lock.get("uuid") or ""):
        raise Blocked("실행 잠금 UUID 가 다릅니다 — 소유권 상실")
    if int(existing.get("generation") or 1) != int(lock.get("generation") or 1):
        raise Blocked("실행 잠금 세대가 바뀌었습니다 — 소유권 상실")
    if parse_iso(existing.get("expires_at"), "expires_at") <= utcnow(now):
        raise Blocked("실행 잠금이 만료되었습니다 — 실행 종료 후 대조 필요")
    if lock.get("etag") is not None and str(etag) != str(lock.get("etag")):
        raise Blocked("실행 잠금 ETag 가 바뀌었습니다 — 소유권 상실")
    return existing


def owned_lock_state(store, lock: Mapping) -> dict:
    """회수 전 소유 확인 — 소유자·UUID·세대·ETag 대조(만료는 실패가 아니다)."""
    document, etag = store.get(SHARED_LOCK_KEY)
    if document is None:
        return {"present": False, "matches": False, "reason": "already-absent"}
    checks = {
        "owner": str(document.get("owner")) == str(lock.get("owner")),
        "uuid": str(document.get("uuid") or "") == str(lock.get("uuid") or ""),
        "generation": int(document.get("generation") or 1) == int(lock.get("generation") or 1),
        "etag": lock.get("etag") is None or str(etag) == str(lock.get("etag")),
    }
    return {"present": True, "matches": all(checks.values()), "checks": checks, "etag": etag}


def assert_pointer_matches_approval(document: Mapping, *, pointer: Optional[Mapping],
                                    pointer_etag: Optional[str],
                                    legacy_pointer: Optional[Mapping],
                                    legacy_etag: Optional[str]) -> dict:
    approval = verify_approval(document)
    expected = approval["pointer"]
    pointer = pointer or {}
    checks = {
        "pointer_etag": (None if pointer_etag is None else str(pointer_etag).strip('"')) == expected["etag"],
        "pointer_body": (None if not pointer else hashlib.sha256(
            canonical_bytes(pointer)).hexdigest()) == expected["body_sha256"],
        "pointer_stage": pointer.get("stage") == expected["stage"],
        "pointer_commit": pointer.get("commit") == expected["commit"],
        "pointer_receipt": pointer.get("receipt_key") == expected["receipt_key"],
        "legacy_root": (None if legacy_pointer is None else hashlib.sha256(
            canonical_bytes(legacy_pointer)).hexdigest()) == approval["legacy_root"].get(
                "body_sha256"),
        "legacy_root_etag": (None if legacy_etag is None else str(legacy_etag).strip('"')) == (
            approval["legacy_root"].get("etag")),
    }
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        raise ApprovalError("승인된 원본과 현재 상태가 다릅니다: " + ", ".join(failed))
    return {"checks": checks}


# ── 다음 포인터·영수증 ─────────────────────────────────────────────
def build_release_pointer(document: Mapping, current: Mapping, *, target_commit: str,
                          target_tree_sha: str, run_id: str, pages_run_id: Optional[int],
                          now: Optional[datetime] = None, reason: str = "") -> dict:
    approval = verify_approval(document)
    track = approval["track"]
    stage = approval["stage"]["to"]
    stamp = utcnow(now).isoformat(timespec="seconds")
    pointer = {
        "pointer_version": 4,
        "track": track,
        "stage": stage,
        "build_id": current.get("build_id") or approval["build_id"],
        "db_sha256": current.get("db_sha256") or "",
        "trading_date": current.get("trading_date") or "",
        "set_sha256": current.get("set_sha256"),
        "bundle_key": current.get("bundle_key"),
        "bundle_sha256": current.get("bundle_sha256") or "",
        "base_commit": current.get("commit"),
        "commit": str(target_commit),
        "tree_sha": str(target_tree_sha),
        "tree_fingerprint": approval["target"]["fingerprint"],
        "track_fingerprint": approval["target"]["track_fingerprint"],
        "receipt_key": receipt_key(track, current.get("build_id") or approval["build_id"], run_id),
        "run_id": str(run_id),
        "w3_run_id": None,
        "pages_run_id": pages_run_id,
        "previous": {"build_id": current.get("build_id"), "commit": current.get("commit"),
                     "tree_fingerprint": current.get("tree_fingerprint"),
                     "stage": current.get("stage")},
        "synthetic_only": True,
        "release_id": approval["release_id"],
        "promoted_at": stamp,
    }
    if approval["transition"] in ROLLBACK_TRANSITIONS:
        if current.get("previous") is not None:
            raise ApprovalError("최초 상태 롤백은 직전 포인터가 없는 승격에서만 가능합니다")
        pointer["rollback"] = {"reason": reason or approval.get("note") or "승인된 롤백",
                               "from_commit": current.get("commit"),
                               "from_stage": current.get("stage"),
                               "to_stage": stage, "target": "initial_state",
                               "initial_state": True}
    else:
        if not approval.get("set"):
            raise ApprovalError("앞으로 가는 배포 승인에는 검증된 set 문서가 필요합니다")
        pointer["set_sha256"] = str(approval["set"].get("set_sha256"))
        pointer["bundle_key"] = str((approval["set"].get("bundle") or {}).get("key"))
        pointer["bundle_sha256"] = str((approval["set"].get("bundle") or {}).get("sha256"))
        pointer["db_sha256"] = str(approval["set"].get("db_sha256") or "")
        pointer["trading_date"] = str(approval["set"].get("trading_date") or "")
    for name in ("set_sha256", "bundle_key", "bundle_sha256", "commit", "tree_sha",
                 "tree_fingerprint", "track_fingerprint", "receipt_key", "run_id"):
        if not pointer.get(name):
            raise ApprovalError(f"포인터 필수 항목 누락: {name}")
    return pointer


def build_receipt(document: Mapping, pointer: Mapping, *, run_id: str,
                  now: Optional[datetime] = None) -> dict:
    approval = verify_approval(document)
    body = json.dumps(pointer, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return {
        "receipt_version": 4,
        "track": approval["track"],
        "build_id": pointer["build_id"],
        "run_id": str(run_id),
        "status": "rolled_back" if approval["transition"] in ROLLBACK_TRANSITIONS else "promoted",
        "stage": pointer.get("stage"),
        "set_sha256": pointer.get("set_sha256"),
        "bundle_key": pointer.get("bundle_key"),
        "bundle_sha256": pointer.get("bundle_sha256"),
        "w3_run_id": None,
        "pages_run_id": pointer.get("pages_run_id"),
        "commit": pointer["commit"],
        "tree_sha": pointer["tree_sha"],
        "tree_fingerprint": pointer["tree_fingerprint"],
        "track_fingerprint": pointer["track_fingerprint"],
        "pointer_key": pointer_key(approval["track"]),
        "pointer_sha256": hashlib.sha256(body).hexdigest(),
        "previous": pointer.get("previous"),
        "previous_pointer_sha256": approval["pointer"].get("body_sha256"),
        "synthetic_only": True,
        "release_id": approval["release_id"],
        "note": f"ISS-0020 단일 배포 {approval['transition']} release={approval['release_id']}",
        "promoted_at": utcnow(now).isoformat(timespec="seconds"),
    }


def cleanup_decision(*, deploy_conclusion: Optional[str], verify_conclusion: Optional[str],
                     promote_conclusion: Optional[str], lock_held: bool,
                     lock_matches: Optional[bool] = None,
                     promote_recorded: bool = False,
                     promote_state: Optional[str] = None) -> dict:
    """잠금 처리 결정 — 성공이면 해제, 실패면 본인 소유 확인 후 회수, 아니면 유지.

    커널 `manager.qa_release.cleanup_decision` 과 **같은 규칙**이다(패리티 테스트가 대조).
    `promote_state` 는 `cleanup` 이 **실제 R2 객체**로 판정한 승격 상태다(항목 3). 로컬 증빙
    파일만으로는 회수하지 않는다 — `promoted`·`partial`·판정 불가(`None`)는 유지, `absent` 만 회수.
    """
    conclusions = {"deploy": deploy_conclusion, "verify": verify_conclusion,
                   "promote": promote_conclusion}
    known = {name: value for name, value in conclusions.items() if value}
    release_ok = all(value == "success" for value in known.values()) if known else False
    if not lock_held:
        return {"release": False, "reclaim": False,
                "reason": "잠금을 소유하지 않았습니다", "conclusions": conclusions,
                "promote_state": promote_state}
    if release_ok:
        return {"release": True, "reclaim": False,
                "reason": "동일 실행의 배포·검증·승격 성공 확인", "conclusions": conclusions,
                "promote_state": promote_state}
    if lock_matches is False:
        return {"release": False, "reclaim": False,
                "reason": "잠금 소유권이 다릅니다 — 해제·회수하지 않습니다",
                "conclusions": conclusions, "promote_state": promote_state}
    if promote_state is None:
        return {"release": False, "reclaim": False,
                "reason": "R2 승격 상태를 확인하지 못했습니다 — 잠금 유지",
                "conclusions": conclusions, "promote_state": promote_state}
    if promote_state in ("promoted", "partial"):
        return {"release": False, "reclaim": False,
                "reason": "R2 에 이 승인의 승격 기록이 있습니다 — 포인터·영수증 대조 전 잠금 유지",
                "conclusions": conclusions, "promote_state": promote_state}
    if promote_state != "absent":
        return {"release": False, "reclaim": False,
                "reason": f"알 수 없는 R2 승격 상태({promote_state}) — 잠금 유지",
                "conclusions": conclusions, "promote_state": promote_state}
    if promote_recorded:
        return {"release": False, "reclaim": False,
                "reason": "로컬 승격 증빙과 R2 상태가 다릅니다 — 잠금 유지·수동 확인",
                "conclusions": conclusions, "promote_state": promote_state}
    return {"release": False, "reclaim": True,
            "reason": "실행 실패·R2 무기록 — 본인 소유 잠금 확인 후 조건부 회수",
            "conclusions": conclusions, "promote_state": promote_state}


def verify_public_targets(document: Mapping, *, base_url: str = SITE_ORIGIN,
                          opener: Callable = urllib.request.urlopen,
                          sleep: Callable[[float], None] = time.sleep,
                          clock: Callable[[], float] = time.monotonic,
                          window: float = PROPAGATION_WINDOW_SECONDS,
                          interval: float = PROPAGATION_INTERVAL_SECONDS) -> dict:
    """공개 URL 전수 검증 — 대상 전부 200·바이트 일치, 제거 경로 전부 404."""
    approval = verify_approval(document)
    base = base_url.rstrip("/")

    def fetch(url: str) -> dict:
        try:
            with opener(url, timeout=SINGLE_REQUEST_TIMEOUT_SECONDS) as response:
                data = response.read()
                return {"status": int(getattr(response, "status", 200)), "body": data}
        except urllib.error.HTTPError as error:
            return {"status": int(error.code), "body": b""}
        except (urllib.error.URLError, TimeoutError) as error:
            return {"status": None, "body": b"", "error": type(error).__name__}

    def wait_for(check: Callable[[], Optional[dict]]) -> Optional[dict]:
        started = clock()
        while True:
            outcome = check()
            if outcome is not None:
                return outcome
            if clock() - started + interval > window:
                return None
            sleep(interval)

    served: list[dict] = []
    for item in approval["target"]["files"]:
        url = f"{base}/{item['path']}"

        def check(item=item, url=url):
            response = fetch(url)
            if response.get("status") == 200:
                digest = hashlib.sha256(response["body"]).hexdigest()
                if digest == item["sha256"]:
                    return {"path": item["path"], "status": 200, "sha256": digest,
                            "verdict": "match"}
                return None  # CDN 전파 지연 — 창 안에서 다시 본다
            if response.get("status") in HTTP_RETRY_STATUSES or response.get("status") is None:
                return None
            return {"path": item["path"], "status": response.get("status"),
                    "verdict": "mismatch"}

        outcome = wait_for(check) or {"path": item["path"], "status": None,
                                      "verdict": "unconfirmed"}
        served.append(outcome)
    removed: list[dict] = []
    for path in approval["removed_paths"]:
        url = f"{base}/{path}"

        def check_removed(path=path, url=url):
            response = fetch(url)
            if response.get("status") == 404:
                return {"path": path, "status": 404, "verdict": "removed"}
            if response.get("status") in HTTP_RETRY_STATUSES or response.get("status") is None:
                return None
            return {"path": path, "status": response.get("status"), "verdict": "mismatch"}

        outcome = wait_for(check_removed) or {"path": path, "status": None,
                                             "verdict": "unconfirmed"}
        removed.append(outcome)
    served_fail = [item for item in served if item["verdict"] != "match"]
    removed_fail = [item for item in removed if item["verdict"] != "removed"]
    result = {"verdict": "PASS", "targets": served, "removed": removed,
              "served_failures": served_fail, "removed_failures": removed_fail,
              "counts": {"targets": len(served), "removed": len(removed),
                         "served_match": len(served) - len(served_fail),
                         "removed_match": len(removed) - len(removed_fail)}}
    if served_fail or removed_fail:
        raise Blocked("공개 검증 실패 — 포인터를 승격하지 않습니다: "
                      + ", ".join(f"{item['path']}({item['verdict']})"
                                  for item in served_fail + removed_fail))
    return result


# ── 저장소(R2) 어댑터 ───────────────────────────────────────────────
def r2_client(env: Optional[Mapping[str, str]] = None, *, write: bool = False):
    """boto3 클라이언트 — QA 버킷 정확 일치·기존 QA 자격 재사용·쓰기 범위 확인.

    쓰기는 **기존 QA 읽기·쓰기 쌍**(`R2_QA_ACCESS_KEY_ID`·`R2_QA_SECRET_ACCESS_KEY`)을 쓴다
    (신규 토큰 발급 없음). 읽기 전용 확인은 기존 `R2_QA_READ_*` 다. 운영 자격 이름
    (`R2_ACCOUNT_ID`·`R2_ACCESS_KEY_ID` 등)은 읽지도 쓰지도 않는다(항목 4·5).
    """
    source = dict(os.environ if env is None else env)
    if write:
        assert_write_scope(source)
    bucket = source.get("R2_QA_BUCKET") or source.get("R2_QA_BUCKET_SECRET") or ""
    if bucket != QA_BUCKET:
        raise Blocked(f"격리 QA 버킷이 아닙니다: {bucket!r} (요구 {QA_BUCKET})")
    account = source.get("R2_QA_ACCOUNT_ID") or ""
    prefix = "R2_QA" if write else "R2_QA_READ"
    key = source.get(f"{prefix}_ACCESS_KEY_ID") or ""
    secret = source.get(f"{prefix}_SECRET_ACCESS_KEY") or ""
    if not account or not key or not secret:
        raise Blocked(f"{prefix}_* 자격이 없습니다 — 실행 전 확인")
    if write and key == source.get("R2_QA_READ_ACCESS_KEY_ID") and secret == source.get(
            "R2_QA_READ_SECRET_ACCESS_KEY"):
        raise Blocked("쓰기와 읽기 자격이 같은 값입니다 — 분리 필요")
    import boto3  # noqa: PLC0415 — 실행 환경에서만 필요
    from botocore.config import Config  # noqa: PLC0415

    return boto3.client(
        "s3", endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
        aws_access_key_id=key, aws_secret_access_key=secret,
        config=Config(signature_version="s3v4", retries={"max_attempts": 2}))


class R2Store:
    """조건부 쓰기만 노출하는 최소 저장소(읽기·쓰기·삭제)."""

    def __init__(self, client, bucket: str = QA_BUCKET):
        if bucket != QA_BUCKET:
            raise Blocked("격리 QA 버킷이 아닙니다")
        self.client = client
        self.bucket = bucket

    def get(self, key: str):
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
        except self.client.exceptions.ClientError as error:  # noqa: PERF203
            code = str(getattr(error, "response", {}).get("Error", {}).get("Code", ""))
            if code in ("NoSuchKey", "404"):
                return None, None
            raise
        return json.loads(response["Body"].read().decode("utf-8")), response.get("ETag")

    def put(self, key: str, body: bytes, *, if_match: Optional[str] = None,
            if_none_match: bool = False) -> bool:
        condition = {}
        if if_none_match:
            condition["IfNoneMatch"] = "*"
        if if_match is not None:
            condition["IfMatch"] = if_match
        try:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=body,
                                   ContentType="application/json", **condition)
            return True
        except self.client.exceptions.ClientError as error:  # noqa: PERF203
            code = str(getattr(error, "response", {}).get("Error", {}).get("Code", ""))
            if code in ("PreconditionFailed", "412", "ConditionalRequestFailed"):
                return False
            raise

    def delete(self, key: str, *, if_match: Optional[str]) -> bool:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key, IfMatch=if_match)
            return True
        except self.client.exceptions.ClientError:  # noqa: PERF203
            return False


# ── 잠금 ───────────────────────────────────────────────────────────
def acquire_lock(store, *, owner: str, track: str, build_id: str, base_sha: str,
                 run_id: str, now: Optional[datetime] = None,
                 ttl_minutes: int = LOCK_TTL_MINUTES) -> dict:
    stamp = utcnow(now)
    existing, etag = store.get(SHARED_LOCK_KEY)
    if existing is not None:
        try:
            expires = parse_iso(existing.get("expires_at"), "expires_at")
        except ApprovalError:
            raise Blocked("실행 잠금 문서를 해석할 수 없습니다 — 수동 확인 필요") from None
        if expires > stamp:
            raise Blocked(f"다른 QA 실행이 진행 중입니다(owner={existing.get('owner')})")
        generation = int(existing.get("generation") or 1) + 1
    else:
        generation = 1
    document = {"version": 2, "owner": owner, "uuid": uuid.uuid4().hex, "track": track,
                "build_id": build_id, "base_sha": base_sha, "run_id": str(run_id),
                "generation": generation,
                "expires_at": (stamp + timedelta(minutes=ttl_minutes)).isoformat(
                    timespec="seconds")}
    body = json.dumps(document, ensure_ascii=False).encode("utf-8")
    written = store.put(SHARED_LOCK_KEY, body, if_none_match=etag is None, if_match=etag)
    if not written:
        raise Blocked("공유 잠금 획득이 경합으로 실패했습니다")
    stored, stored_etag = store.get(SHARED_LOCK_KEY)
    if stored != document:
        raise Blocked("잠금 기록 재조회가 다릅니다 — 상태 불명")
    return {**document, "key": SHARED_LOCK_KEY, "etag": stored_etag}


def release_lock(store, lock: Mapping) -> dict:
    """본인 소유 잠금만 조건부 삭제 — 소유자·UUID·세대·ETag 가 모두 맞아야 한다.

    성공 잡의 해제와 실패 실행의 회수가 **같은 조건**을 쓴다(항목 4).
    """
    state = owned_lock_state(store, lock)
    if not state["present"]:
        return {"released": True, "reason": "already-absent", "state": state}
    if not state["matches"]:
        return {"released": False, "reason": "ownership-mismatch", "state": state}
    released = store.delete(SHARED_LOCK_KEY, if_match=state["etag"])
    return {"released": bool(released),
            "reason": "conditional-delete" if released else "etag-conflict", "state": state}


# ── 승격 ───────────────────────────────────────────────────────────
#: 영수증 동일성 비교에서 빼는 필드 — 재개 시 기록된 값을 승계한다.
RECEIPT_TIMESTAMP_FIELD = "promoted_at"
RECEIPT_DERIVED_FIELDS = (RECEIPT_TIMESTAMP_FIELD, "pointer_sha256")
#: 단발 기록 동일성 비교에서 빼는 필드(시각만 다르면 같은 거래다).
RECORD_TIMESTAMP_FIELD = "used_at"
RECORD_IDENTITY_FIELDS = ("version", "release_id", "track", "transition", "build_id",
                          "target_commit", "run_id", "pointer_key", "receipt_key")


#: 승격 전에 **반드시** 있어야 하는 검증 입력 — 누락·빈 값은 통과시키지 않는다(항목 1).
REQUIRED_PROMOTE_INPUTS = ("main_sha", "target_commit", "approval_sha256", "lock")
#: QA 쓰기 자격이 허용되는 유일한 범위 — 승인 환경 `qa-deploy` + `refs/heads/main`(항목 5).
QA_WRITE_ENVIRONMENT = "qa-deploy"
QA_WRITE_REF = "refs/heads/main"
#: 운영 R2 자격 이름 — QA 실행면에서는 **참조하지 않는다**. 있으면 쓰기 전에 중단한다.
OPERATIONAL_CREDENTIAL_NAMES = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY",
                                "R2_READ_ACCESS_KEY_ID", "R2_READ_SECRET_ACCESS_KEY",
                                "R2_WRITER_ACCESS_KEY_ID", "R2_WRITER_SECRET_ACCESS_KEY",
                                "R2_BUCKET")


def present(value) -> bool:
    """필수 입력이 실제로 채워졌는지 — `None`·빈 문자열·빈 객체는 '없음'이다."""
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        return bool(value)
    return True


def assert_write_scope(env: Optional[Mapping[str, str]] = None) -> dict:
    """QA 쓰기 자격 사용 범위 — 승인 환경 `qa-deploy` + `refs/heads/main` 에서만(항목 5).

    GitHub Actions 실행면에서는 `GITHUB_REF`·`QA_ENVIRONMENT` 를 모두 확인한다. 로컬 리허설
    (`GITHUB_ACTIONS` 없음)은 통과하되, 운영 R2 자격 이름이 하나라도 있으면 언제나 중단한다.
    """
    source = dict(os.environ if env is None else env)
    present_names = [name for name in OPERATIONAL_CREDENTIAL_NAMES
                     if str(source.get(name) or "").strip()]
    if present_names:
        raise Blocked("QA 실행면에 운영 R2 자격이 있습니다 — 쓰지 않습니다: "
                      + ", ".join(present_names))
    in_actions = str(source.get("GITHUB_ACTIONS") or "").lower() == "true"
    ref = str(source.get("GITHUB_REF") or "")
    environment = str(source.get("QA_ENVIRONMENT") or "")
    if in_actions:
        if ref != QA_WRITE_REF:
            raise Blocked(f"QA 쓰기는 {QA_WRITE_REF} 에서만 허용됩니다: {ref or '(없음)'}")
        if environment != QA_WRITE_ENVIRONMENT:
            raise Blocked(f"QA 쓰기는 {QA_WRITE_ENVIRONMENT} 환경에서만 허용됩니다: "
                          f"{environment or '(없음)'}")
    return {"actions": in_actions, "ref": ref or None, "environment": environment or None}


def verify_promote_inputs(*, main_sha=None, target_commit=None, approval_sha256=None,
                          lock=None) -> dict:
    """승격 필수 입력 검사 — 하나라도 없거나 비면 **조건부 쓰기 이전에** 멈춘다."""
    supplied = {"main_sha": main_sha, "target_commit": target_commit,
                "approval_sha256": approval_sha256, "lock": lock}
    missing = [name for name in REQUIRED_PROMOTE_INPUTS if not present(supplied[name])]
    if missing:
        raise ApprovalError("승격 필수 검증 입력이 없습니다 — 승격하지 않습니다: "
                            + ", ".join(missing))
    if not COMMIT_PATTERN.fullmatch(str(main_sha)):
        raise ApprovalError("원격 main SHA 형식이 아닙니다 — 승격하지 않습니다")
    if not COMMIT_PATTERN.fullmatch(str(target_commit)):
        raise ApprovalError("대상 커밋 SHA 형식이 아닙니다 — 승격하지 않습니다")
    if not SHA256_PATTERN.fullmatch(str(approval_sha256)):
        raise ApprovalError("승인 문서 지문(sha256) 형식이 아닙니다 — 승격하지 않습니다")
    lease = dict(lock)
    absent = [name for name in ("owner", "uuid", "generation", "expires_at")
              if not present(lease.get(name))]
    if absent:
        raise ApprovalError("잠금 임대 정보가 없습니다 — 승격하지 않습니다: " + ", ".join(absent))
    return {"main_sha": str(main_sha), "target_commit": str(target_commit),
            "approval_sha256": str(approval_sha256)}


def assert_promote_preconditions(document: Mapping, *, pointer: Optional[Mapping],
                                 pointer_etag: Optional[str],
                                 legacy_pointer: Optional[Mapping] = None,
                                 legacy_etag: Optional[str] = None,
                                 lock=None, store=None,
                                 main_sha=None,
                                 target_commit=None,
                                 approval_sha256=None,
                                 remote_main: Optional[Callable] = None,
                                 now: Optional[datetime] = None) -> dict:
    """포인터 승격 **직전** 재검증 — 원격 main·공유 잠금·임대 잔여·승인 지문·포인터/영수증.

    커널 `manager.qa_release.assert_promote_preconditions` 와 같은 규칙이다. `main_sha`·
    `target_commit`·`approval_sha256`·`lock` 은 필수이며, 하나라도 없거나 불일치·만료면
    승격하지 않는다(조건부 쓰기 이전에 멈춘다).
    ㆍ원격 `main` 은 **게이트마다 `remote_main()` 으로 다시 조회**한다 — 검증 시점에 기록한
      `main_sha` 를 반복 비교하지 않는다(P0-02).
    ㆍ잠금은 소유자·UUID·세대·만료·ETag 에 더해 **임대 잔여 여유**를 본다(P1-02).
    ㆍ포인터·구 루트는 넘겨받은 값이 아니라 저장소에서 **지금 다시 읽어** 대조한다.
    """
    verify_approval(document, now=now)                    # 만료·권리 → 중단
    inputs = verify_promote_inputs(main_sha=main_sha, target_commit=target_commit,
                                   approval_sha256=approval_sha256, lock=lock)
    if not callable(remote_main):
        raise ApprovalError("원격 main 재조회 수단이 없습니다 — 승격하지 않습니다")
    if store is None:
        raise ApprovalError("잠금을 검증할 저장소가 없습니다")
    remote = _call_remote_main(remote_main)
    remote_sha = _checked_remote_sha(remote)
    lease = lease_status(lock, now=now)
    checks: dict[str, bool] = {
        "remote_main_queried": bool(COMMIT_PATTERN.fullmatch(remote_sha)),
        "remote_main_is_target": remote_sha == str(target_commit),
        "remote_main_unchanged_since_verify": remote_sha == str(main_sha),
        "approval_document_sha256": str(approval_sha256) == approval_digest(document),
        "lease_not_expired": not lease["expired"],
        "lease_margin": bool(lease["margin_ok"]),
    }
    failed = sorted(name for name, ok in checks.items()
                    if not ok and not name.startswith("lease_"))
    if failed:
        raise ApprovalError("승격 직전 재검증 실패: " + ", ".join(failed))
    # 임대 수명은 BLOCKED(재실행·새 승인 필요)로 구분해 알린다(P1-02).
    assert_lease_usable(lock, now=now)
    lock_state = assert_lock_held(store, lock, now=now)
    # 넘겨받은 포인터·ETag 가 아니라 저장소의 현재 상태를 다시 읽어 대조한다.
    live_pointer, live_etag = store.get(pointer_key(verify_approval(document, now=now)["track"]))
    live_legacy, live_legacy_etag = store.get(LEGACY_POINTER_KEY)
    pointer_state = assert_pointer_matches_approval(
        document, pointer=live_pointer, pointer_etag=live_etag,
        legacy_pointer=live_legacy, legacy_etag=live_legacy_etag)
    live_pointer_etag = None if live_etag is None else str(live_etag).strip('"')
    live_legacy_etag = None if live_legacy_etag is None else str(live_legacy_etag).strip('"')
    checks["pointer_unchanged_since_read"] = (pointer_etag is None
                                              or str(pointer_etag).strip('"') == live_pointer_etag)
    checks["legacy_root_unchanged_since_read"] = (
        legacy_etag is None or str(legacy_etag).strip('"') == live_legacy_etag)
    stale = sorted(name for name in ("pointer_unchanged_since_read",
                                    "legacy_root_unchanged_since_read") if not checks[name])
    if stale:
        raise ApprovalError("승격 직전 재검증 실패: " + ", ".join(stale))
    return {"checks": checks, "inputs": inputs, "lock_owner": lock_state.get("owner"),
            "lock_uuid": lock_state.get("uuid"),
            "lock_generation": lock_state.get("generation"),
            "lease": lease, "remote_main": remote,
            "pointer_checks": pointer_state["checks"],
            "pointer_etag": live_pointer_etag}


def same_value(left, right) -> bool:
    """JSON 값 동등성 — 객체 키 순서에 흔들리지 않게 정렬해 비교한다."""
    if isinstance(left, (Mapping, list, tuple)) or isinstance(right, (Mapping, list, tuple)):
        return (json.dumps(left, ensure_ascii=False, sort_keys=True)
                == json.dumps(right, ensure_ascii=False, sort_keys=True))
    return str(left) == str(right)


def receipt_bytes(receipt: Mapping) -> bytes:
    return (json.dumps(dict(receipt), ensure_ascii=False, indent=2, sort_keys=True)
            + "\n").encode("utf-8")


def _release_record_document(approval: Mapping, *, run_id: str, target_commit: str,
                             pointer_key_name: str, receipt_key_name: str,
                             now: Optional[datetime] = None) -> dict:
    return {
        "version": 1, "release_id": approval["release_id"], "track": approval["track"],
        "transition": approval["transition"], "build_id": approval["build_id"],
        "target_commit": str(target_commit), "run_id": str(run_id),
        "pointer_key": pointer_key_name, "receipt_key": receipt_key_name,
        RECORD_TIMESTAMP_FIELD: utcnow(now).isoformat(timespec="seconds"),
    }


def _write_release_record(store, record: dict) -> dict:
    """단발 기록 — 첫 쓰기만 성공, 같은 거래의 재시도는 같은 바이트로 멱등."""
    key = release_record_key(str(record["track"]), str(record["release_id"]))
    body = (json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n").encode("utf-8")
    if store.put(key, body, if_none_match=True):
        return {"status": "used", "key": key, "sha256": hashlib.sha256(body).hexdigest()}
    stored, _etag = store.get(key)
    if not isinstance(stored, Mapping):
        raise Blocked("단발 기록을 해석할 수 없습니다 — 수동 확인 필요")
    differing = sorted(name for name in RECORD_IDENTITY_FIELDS
                       if str(stored.get(name)) != str(record.get(name)))
    if differing:
        raise Blocked("이미 사용된 승인입니다 — 새 승인 문서가 필요합니다: "
                      + ", ".join(differing))
    record[RECORD_TIMESTAMP_FIELD] = stored.get(RECORD_TIMESTAMP_FIELD)
    if (json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n").encode("utf-8") != (json.dumps(stored, ensure_ascii=False, indent=2,
                                                   sort_keys=True) + "\n").encode("utf-8"):
        raise Blocked("같은 승인의 단발 기록이 다른 바이트입니다 — 수동 확인 필요")
    return {"status": "existing-identical", "key": key}


def _resume_release_bundle(store, document: Mapping, current: Mapping, pointer: Mapping,
                           receipt: Mapping, *, target_commit: str, target_tree_sha: str,
                           run_id: str, pages_run_id: Optional[int]) -> tuple[dict, dict]:
    """부분 실패 뒤 같은 거래 재개 — 기록된 `promoted_at` 을 승계해 같은 바이트로 잇는다."""
    stored, _etag = store.get(pointer["receipt_key"])
    if stored is None:
        return dict(pointer), dict(receipt)
    if not isinstance(stored, Mapping):
        raise ApprovalError("기존 영수증이 JSON 객체가 아닙니다 — 수동 확인 필요")
    differing = sorted(name for name in receipt
                       if name not in RECEIPT_DERIVED_FIELDS
                       and not same_value(stored.get(name), receipt.get(name)))
    if differing:
        raise ApprovalError("같은 실행의 영수증이 다른 바이트입니다: " + ", ".join(differing))
    stamp = parse_iso(stored.get(RECEIPT_TIMESTAMP_FIELD), RECEIPT_TIMESTAMP_FIELD)
    resumed_pointer = build_release_pointer(document, current, target_commit=target_commit,
                                            target_tree_sha=target_tree_sha, run_id=run_id,
                                            pages_run_id=pages_run_id, now=stamp)
    resumed_receipt = build_receipt(document, resumed_pointer, run_id=run_id, now=stamp)
    expected = (json.dumps(stored, ensure_ascii=False, indent=2, sort_keys=True)
                + "\n").encode("utf-8")
    if receipt_bytes(resumed_receipt) != expected:
        raise ApprovalError("기존 영수증 바이트를 재현하지 못했습니다 — 수동 확인 필요")
    return resumed_pointer, resumed_receipt


# ── 실제 R2 객체 기준 거래 상태 판정 (항목 2·3) ─────────────────────
def _pointer_is_release(pointer, approval: Mapping, *, target_commit: Optional[str]) -> bool:
    """이 포인터가 **이 승인**의 승격 결과인지 — 대상 지문·단계·커밋을 모두 본다."""
    if not isinstance(pointer, Mapping):
        return False
    return (str(pointer.get("release_id") or "") == str(approval["release_id"])
            and str(pointer.get("track") or "") == str(approval["track"])
            and str(pointer.get("stage") or "") == str(approval["stage"]["to"])
            and str(pointer.get("tree_fingerprint") or "") == str(
                approval["target"]["fingerprint"])
            and str(pointer.get("track_fingerprint") or "") == str(
                approval["target"].get("track_fingerprint") or "")
            and (target_commit is None
                 or str(pointer.get("commit") or "") == str(target_commit)))


def _record_is_release(record, approval: Mapping, *, run_id: Optional[str],
                       target_commit: Optional[str]) -> bool:
    """이 단발 기록이 **이 승인·이 거래**의 것인지(관측하지 않은 값은 보지 않는다)."""
    if not isinstance(record, Mapping):
        return False
    expected = {"release_id": approval["release_id"], "track": approval["track"],
                "transition": approval["transition"], "build_id": approval["build_id"]}
    if run_id is not None:
        expected["run_id"] = str(run_id)
    if target_commit is not None:
        expected["target_commit"] = str(target_commit)
    return all(str(record.get(name)) == str(value) for name, value in expected.items())


def _receipt_is_release(receipt, pointer, approval: Mapping) -> bool:
    """영수증이 이 승인·이 포인터 바이트에 결속됐는지(`pointer_sha256` 대조)."""
    if not isinstance(receipt, Mapping):
        return False
    if str(receipt.get("release_id") or "") != str(approval["release_id"]):
        return False
    if not isinstance(pointer, Mapping):
        return True
    # `build_receipt` 와 같은 직렬화(정렬·기본 구분자)로 지문을 만든다.
    body = hashlib.sha256(json.dumps(pointer, ensure_ascii=False,
                                     sort_keys=True).encode("utf-8")).hexdigest()
    return (str(receipt.get("commit") or "") == str(pointer.get("commit") or "")
            and str(receipt.get("pointer_sha256") or "") == body)


def release_state(store, document: Mapping, *, run_id: Optional[str] = None,
                  target_commit: Optional[str] = None) -> dict:
    """이 승인의 거래가 **실제 R2 객체**(포인터·영수증·단발 기록)에 어디까지 기록됐는지 판정한다.

    로컬 증빙 파일(`.qa/promote.json` 등)은 보지 않는다. 응답 유실·로컬 파일 생성 전 중단 뒤
    같은 거래로 재개할 때도 R2 만으로 완료/부분 기록을 판정한다(항목 2). 커널
    `manager.qa_release.release_state` 와 같은 규칙이다.
    """
    approval = verify_approval(document)
    track = approval["track"]
    pointer, pointer_etag = store.get(pointer_key(track))
    record, _record_etag = store.get(release_record_key(track, approval["release_id"]))
    pointer_ok = _pointer_is_release(pointer, approval, target_commit=target_commit)
    record_ok = _record_is_release(record, approval, run_id=run_id,
                                  target_commit=target_commit)
    key_name = None
    if pointer_ok:
        key_name = str(pointer.get("receipt_key") or "") or None
    if key_name is None and record_ok:
        key_name = str(record.get("receipt_key") or "") or None
    if key_name is None and run_id is not None:
        key_name = receipt_key(track, approval["build_id"], str(run_id))
    receipt = None
    if key_name:
        receipt, _receipt_etag = store.get(key_name)
    receipt_ok = _receipt_is_release(receipt, pointer if pointer_ok else None, approval)
    if pointer_ok and record_ok and receipt_ok:
        state = "promoted"
    elif pointer_ok or record_ok or receipt_ok:
        state = "partial"
    else:
        state = "absent"
    return {"state": state, "release_id": approval["release_id"], "track": track,
            "pointer_key": pointer_key(track), "pointer": pointer, "pointer_etag": pointer_etag,
            "pointer_is_release": pointer_ok, "receipt_key": key_name,
            "receipt": receipt, "receipt_is_release": receipt_ok,
            "record_key": release_record_key(track, approval["release_id"]),
            "record": record, "record_is_release": record_ok}


def release_state_summary(state: Mapping) -> dict:
    """상태 판정에서 증빙으로 남길 최소 필드(바이트·비밀 없음)."""
    return {"state": state.get("state"), "release_id": state.get("release_id"),
            "pointer_is_release": bool(state.get("pointer_is_release")),
            "receipt_is_release": bool(state.get("receipt_is_release")),
            "record_is_release": bool(state.get("record_is_release")),
            "pointer_key": state.get("pointer_key"),
            "receipt_key": state.get("receipt_key"), "record_key": state.get("record_key")}


def _complete_release_receipt(store, document: Mapping, state: Mapping) -> dict:
    """포인터까지 기록됐는데 영수증이 없는 경우를 **같은 바이트**로 마저 기록한다."""
    pointer = state.get("pointer")
    if not isinstance(pointer, Mapping):
        raise ApprovalError("승격된 포인터가 없습니다 — 수동 확인 필요")
    stored = state.get("receipt")
    stamp = None
    if isinstance(stored, Mapping):
        stamp = parse_iso(stored.get(RECEIPT_TIMESTAMP_FIELD), RECEIPT_TIMESTAMP_FIELD)
    if stamp is None:
        stamp = parse_iso(pointer.get(RECEIPT_TIMESTAMP_FIELD), RECEIPT_TIMESTAMP_FIELD)
    receipt = build_receipt(document, pointer, run_id=str(pointer.get("run_id") or ""),
                            now=stamp)
    body = receipt_bytes(receipt)
    if isinstance(stored, Mapping):
        if body != receipt_bytes(stored):
            raise ApprovalError("기존 영수증을 재현하지 못했습니다 — 수동 확인 필요")
        return receipt
    key_name = str(state.get("receipt_key") or receipt.get("receipt_key") or "")
    if not key_name:
        raise ApprovalError("영수증 키를 알 수 없습니다 — 수동 확인 필요")
    if not store.put(key_name, body, if_none_match=True):
        again, _etag = store.get(key_name)
        if receipt_bytes(again or {}) != body:
            raise ApprovalError("영수증 보완 쓰기가 경합으로 실패했습니다 — 수동 확인 필요")
    return receipt


def promote(store, document: Mapping, *, current: Mapping, current_etag: str,
            target_commit: str, target_tree_sha: str, run_id: str,
            pages_run_id: Optional[int], now: Optional[datetime] = None,
            lock=None, main_sha=None,
            approval_sha256=None, legacy_pointer: Optional[Mapping] = None,
            legacy_etag: Optional[str] = None, resume: bool = True,
            remote_main: Optional[Callable] = None) -> dict:
    """단발 기록 → 영수증 → 포인터를 한 거래로 — 실패·재개에도 기록 바이트가 같다.

    ㆍR2 에 이 승인의 포인터·영수증·단발 기록이 모두 있으면 **쓰기 없이** 끝난다.
    ㆍ기록 쓰기 뒤·조건부 포인터 쓰기 **직전**에 원격 main 을 **다시 조회**하고 잠금·임대 잔여·
      승인 지문·포인터/구 루트 ETag 를 다시 본다(P0-02·P1-02).
    ㆍ필수 입력(`main_sha`·`approval_sha256`·잠금 임대)이 없거나 재조회 수단이 없으면 승격하지 않는다.
    """
    approval = verify_approval(document, now=now)
    if not COMMIT_PATTERN.fullmatch(str(target_tree_sha or "")):
        raise ApprovalError("대상 docs 트리 SHA 형식이 아닙니다 — 승격하지 않습니다")
    if remote_main is None:
        remote_main = default_remote_main()
    track = approval["track"]
    state = release_state(store, document, run_id=run_id, target_commit=target_commit)
    if state["state"] == "promoted":
        _complete_release_receipt(store, document, state)
        stored, stored_etag = store.get(pointer_key(track))
        return {"status": "existing-identical", "pointer_key": pointer_key(track),
                "receipt_key": state["receipt_key"], "release_record": state["record_key"],
                "release_record_status": "existing-identical", "etag": stored_etag,
                "pointer": stored, "release_id": approval["release_id"],
                "preconditions": None, "release_state": release_state_summary(state),
                "resume": "r2-already-promoted"}
    if state["state"] == "partial" and state["pointer_is_release"]:
        if not state["record_is_release"]:
            record = state["record"]
            if isinstance(record, Mapping) and str(record.get("release_id") or "") == str(
                    approval["release_id"]):
                raise Blocked("이미 사용된 승인입니다 — 새 승인 문서가 필요합니다")
            raise ApprovalError("포인터는 이 승인인데 단발 기록이 다릅니다 — 수동 확인 필요")
        _complete_release_receipt(store, document, state)
        stored, stored_etag = store.get(pointer_key(track))
        return {"status": "existing-identical", "pointer_key": pointer_key(track),
                "receipt_key": state["receipt_key"], "release_record": state["record_key"],
                "release_record_status": "existing-identical", "etag": stored_etag,
                "pointer": stored, "release_id": approval["release_id"],
                "preconditions": None, "release_state": release_state_summary(state),
                "resume": "r2-completed"}
    recovery_stamp = None
    if isinstance(state.get("receipt"), Mapping):
        recovery_stamp = parse_iso(state["receipt"].get(RECEIPT_TIMESTAMP_FIELD),
                                   RECEIPT_TIMESTAMP_FIELD)
    pointer = build_release_pointer(document, current, target_commit=target_commit,
                                    target_tree_sha=target_tree_sha, run_id=run_id,
                                    pages_run_id=pages_run_id, now=now)
    receipt = build_receipt(document, pointer, run_id=run_id, now=now)
    if resume:
        pointer, receipt = _resume_release_bundle(store, document, current, pointer, receipt,
                                                 target_commit=target_commit,
                                                 target_tree_sha=target_tree_sha,
                                                 run_id=run_id, pages_run_id=pages_run_id)
    stored_pointer, _stored_etag = store.get(pointer_key(track))
    already_promoted = stored_pointer is not None and stored_pointer == pointer
    initial_gate = None
    if not already_promoted:
        if legacy_pointer is None and legacy_etag is None:
            legacy_pointer, legacy_etag = store.get(LEGACY_POINTER_KEY)
        initial_gate = assert_promote_preconditions(
            document, pointer=current, pointer_etag=current_etag,
            legacy_pointer=legacy_pointer, legacy_etag=legacy_etag, lock=lock, store=store,
            main_sha=main_sha, target_commit=target_commit, approval_sha256=approval_sha256,
            remote_main=remote_main, now=now)
    record_key = release_record_key(track, approval["release_id"])
    record = _release_record_document(approval, run_id=run_id, target_commit=target_commit,
                                     pointer_key_name=pointer_key(track),
                                     receipt_key_name=pointer["receipt_key"], now=now)
    record_result = _write_release_record(store, record)
    if already_promoted:
        stored, stored_etag = store.get(pointer_key(track))
        return {"status": "existing-identical", "pointer_key": pointer_key(track),
                "receipt_key": pointer["receipt_key"], "release_record": record_key,
                "release_record_status": record_result["status"], "etag": stored_etag,
                "pointer": stored, "release_id": approval["release_id"],
                "preconditions": initial_gate,
                "release_state": release_state_summary(state)}
    # 조건부 쓰기 **직전** 재확인 — 기록 쓰기 사이에 잠금·main·포인터·승인 지문이 바뀌지 않았는지.
    # 원격 main 은 이 게이트에서 **다시 조회**한다(앞에서 본 값을 재사용하지 않는다).
    final_gate = assert_promote_preconditions(
        document, pointer=current, pointer_etag=current_etag,
        legacy_pointer=legacy_pointer, legacy_etag=legacy_etag, lock=lock, store=store,
        main_sha=main_sha, target_commit=target_commit, approval_sha256=approval_sha256,
        remote_main=remote_main, now=now)
    receipt_body = receipt_bytes(receipt)
    if not store.put(pointer["receipt_key"], receipt_body, if_none_match=True):
        stored, _etag = store.get(pointer["receipt_key"])
        if stored != receipt:
            raise ApprovalError("같은 실행의 영수증이 다른 바이트입니다")
    pointer_body = (json.dumps(pointer, ensure_ascii=False, indent=2, sort_keys=True)
                    + "\n").encode("utf-8")
    if not store.put(pointer_key(track), pointer_body, if_match=current_etag):
        raise Blocked("승인 포인터 조건부 쓰기가 경합으로 실패했습니다 — 재조회 필요")
    stored_pointer, stored_etag = store.get(pointer_key(track))
    if stored_pointer != pointer:
        raise Blocked("승격 후 포인터 재조회 바이트가 다릅니다 — 상태 불명으로 격리")
    stored_receipt, _etag = store.get(pointer["receipt_key"])
    if stored_receipt != receipt:
        raise Blocked("승격 후 영수증 재조회 바이트가 다릅니다")
    return {"status": "promoted", "pointer_key": pointer_key(track),
            "receipt_key": pointer["receipt_key"], "release_record": record_key,
            "release_record_status": record_result["status"], "etag": stored_etag,
            "pointer_sha256": hashlib.sha256(pointer_body).hexdigest(),
            "receipt_sha256": hashlib.sha256(receipt_body).hexdigest(), "pointer": pointer,
            "release_id": approval["release_id"], "preconditions": final_gate,
            "preconditions_initial": initial_gate,
            "release_state": release_state_summary(state),
            "resumed_at": (recovery_stamp.isoformat(timespec="seconds")
                           if recovery_stamp is not None else None)}


# ── 증빙 번들 검사 (P0-01) ───────────────────────────────────
def _evidence_secret_values(env: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """실행면의 자격 값을 **대조용으로만** 모은다(결과에 넣지 않는다)."""
    source = dict(os.environ if env is None else env)
    values: dict[str, str] = {}
    for name in EVIDENCE_CREDENTIAL_ENV:
        value = str(source.get(name) or "")
        if len(value.strip()) >= 8:
            values[name] = value.strip()
    return values


def scan_evidence_bundle(directory, *, require: Sequence[str] = (),
                         env: Optional[Mapping[str, str]] = None,
                         allow: Sequence[str] = EVIDENCE_FILES) -> dict:
    """전달된 증빙 번들 검사 — 누락·숨김 경로·비밀·예상 밖 파일(P0-01).

    `actions/upload-artifact@v4` 가 숨김 파일을 빼기 때문에 증빙은 비숨김 디렉토리에 쓰고,
    여기서 숨김 경로·누락 파일·필수 필드 부재를 **실패**로 처리해 같은 누락을 다시 막는다.
    자격 증명은 모양이 아니라 실행면의 실제 값과 대조한다(64hex sha256 은 정상 증빙이다).
    """
    root = Path(directory)
    problems: list[dict] = []
    files: list[dict] = []
    secrets = _evidence_secret_values(env)
    if not root.is_dir():
        return {"verdict": "FAIL", "directory": str(root), "files": [],
                "problems": [{"kind": "directory-missing", "path": str(root)}],
                "required": list(require), "secret_kinds": sorted(secrets)}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            problems.append({"kind": "hidden-path", "path": relative})
            continue
        if path.is_dir():
            continue
        if allow and relative not in allow:
            problems.append({"kind": "unexpected-file", "path": relative})
        body = path.read_bytes()
        findings: list[str] = []
        for kind, pattern in EVIDENCE_SECRET_PATTERNS:
            if pattern.search(body.decode("utf-8", "replace")):
                findings.append(kind)
        for name, value in secrets.items():
            if value.encode("utf-8") in body:
                findings.append(f"credential:{name}")
        for finding in sorted(set(findings)):
            problems.append({"kind": "secret", "path": relative, "secret": finding})
        files.append({"path": relative, "bytes": len(body),
                      "sha256": hashlib.sha256(body).hexdigest()})
    present_files = {item["path"] for item in files}
    for name in require:
        if name not in present_files:
            problems.append({"kind": "missing-file", "path": name})
            continue
        try:
            document = json.loads((root / name).read_text(encoding="utf-8"))
        except ValueError:
            problems.append({"kind": "unreadable-file", "path": name})
            continue
        if not isinstance(document, Mapping):
            problems.append({"kind": "not-an-object", "path": name})
            continue
        absent = [field for field in EVIDENCE_REQUIRED_FIELDS.get(name, ())
                  if not present(document.get(field))]
        if absent:
            problems.append({"kind": "missing-field", "path": name, "fields": absent})
        # 성공 판정 자체를 검증한다(P0) — 실패·차단 판정을 담은 증빙은 전달하지 않는다.
        expected = EVIDENCE_SUCCESS_VERDICTS.get(name)
        if expected is not None and present(document.get("verdict")) \
                and document.get("verdict") != expected:
            problems.append({"kind": "unsuccessful-verdict", "path": name,
                             "expected": expected, "verdict": document.get("verdict")})
    return {"verdict": "PASS" if not problems else "FAIL", "directory": str(root),
            "files": files, "problems": problems, "required": list(require),
            "secret_kinds": sorted(secrets)}


def assert_evidence_bundle(directory, *, require: Sequence[str] = (),
                           env: Optional[Mapping[str, str]] = None) -> dict:
    """증빙 번들이 요구 조건을 만족하지 않으면 중단한다(업로드·인수 직전)."""
    result = scan_evidence_bundle(directory, require=require, env=env)
    if result["verdict"] != "PASS":
        kinds = sorted({item["kind"] for item in result["problems"]})
        raise ApprovalError("증빙 번들이 요구 조건을 만족하지 않습니다 — 전달하지 않습니다: "
                            + ", ".join(kinds))
    return result


# ── GitHub API ────────────────────────────────────────────────────
def github_json(url: str, token: Optional[str], *, timeout: float = SINGLE_REQUEST_TIMEOUT_SECONDS,
                opener: Callable = urllib.request.urlopen) -> dict:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "labwons-qa-release"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with opener(request, timeout=timeout) as response:
            return {"status": int(getattr(response, "status", 200)),
                    "document": json.loads(response.read().decode("utf-8", "replace") or "{}")}
    except urllib.error.HTTPError as error:
        return {"status": int(error.code), "document": None, "error": f"HTTP{error.code}"}
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        return {"status": None, "document": None, "error": type(error).__name__}


def deployment_expectations(document: Mapping, *, run_id: str, run_attempt: int,
                            target_commit: str) -> dict:
    approval = verify_approval(document)
    # 결론은 실행 종료 후에만 정해진다 — 같은 실행 안에서는 잡 결과(needs)로 판정한다.
    expectations = {"repository": approval["repository"], "workflow": approval["workflow"],
                    "head_sha": target_commit, "event": "workflow_dispatch",
                    "run_id": str(run_id), "run_attempt": int(run_attempt)}
    return {name: value for name, value in expectations.items() if value not in ("", None)}


def run_observation(document: Mapping, *, repository: str, run_id: str, token: Optional[str],
                    target_commit: str = "", run_attempt: int = 1,
                    sleep: Callable[[float], None] = time.sleep,
                    clock: Callable[[], float] = time.monotonic,
                    opener: Callable = urllib.request.urlopen) -> dict:
    """이 실행의 배포 증빙을 **필드별로** 판정한다(지연 반영은 제한 창에서 재조회)."""
    approval = verify_approval(document)
    url = f"https://api.github.com/repos/{repository}/actions/runs/{run_id}"

    def fetch() -> Mapping:
        response = github_json(url, token, opener=opener)
        document_body = response.get("document") or {}
        observed = {
            "repository": (document_body.get("repository") or {}).get("full_name"),
            "workflow": document_body.get("path"),
            "head_sha": document_body.get("head_sha"),
            "event": document_body.get("event"),
            "run_id": str(document_body.get("id")) if document_body.get("id") else None,
            "run_attempt": document_body.get("run_attempt"),
        }
        return {"status": response.get("status"), "document": observed,
                "error": response.get("error")}

    expectations = deployment_expectations(approval, run_id=run_id, run_attempt=run_attempt,
                                           target_commit=target_commit or "")
    return observe_with_retry(fetch, expectations, sleep=sleep, clock=clock)


# ── CLI ───────────────────────────────────────────────────────────
def _read_json(path: str):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _write(path: str, document: Mapping) -> None:
    from pathlib import Path

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="qa_release", description="ISS-0020 단일 배포 실행기")
    sub = parser.add_subparsers(dest="command", required=True)

    verify = sub.add_parser("verify", help="승인 문서와 실행 입력 검증")
    verify.add_argument("--approval", default="release/approval.json")
    verify.add_argument("--docs", default="docs")
    verify.add_argument("--expected-sha", default=os.environ.get("GITHUB_SHA", ""))
    verify.add_argument("--main-sha", default="")
    verify.add_argument("--first-parent", default="")
    verify.add_argument("--changed-paths", default="")
    verify.add_argument("--run-attempt", type=int, default=int(os.environ.get("GITHUB_RUN_ATTEMPT", "1")))
    verify.add_argument("--out", default="")
    acquire = sub.add_parser("acquire-lock", help="공유 잠금 조건부 획득")
    acquire.add_argument("--approval", default="release/approval.json")
    acquire.add_argument("--expected-sha", default=os.environ.get("GITHUB_SHA", ""))
    acquire.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", "local"))
    acquire.add_argument("--out", default=EVIDENCE_DIR + "/lock.json")

    lease = sub.add_parser("lock-status", help="잠금 임대 잔여·소유권 판정(승인 대기 확인)")
    lease.add_argument("--approval", default="release/approval.json")
    lease.add_argument("--lock", default=EVIDENCE_DIR + "/lock.json")
    lease.add_argument("--margin-minutes", type=int, default=LEASE_SAFETY_MARGIN_MINUTES)
    lease.add_argument("--min-remaining", type=int, default=LEASE_SAFETY_MARGIN_MINUTES,
                       help="이 시간(분) 미만이면 중단한다(기본 P1-02 여유)")
    lease.add_argument("--soft", action="store_true", help="기록만 하고 종료 코드는 0 으로 둔다")
    lease.add_argument("--out", default=EVIDENCE_DIR + "/lock-status.json")

    scan = sub.add_parser("scan-artifacts", help="증빙 번들 누락·숨김·비밀 검사")
    scan.add_argument("--dir", dest="directory", default=EVIDENCE_DIR)
    scan.add_argument("--require", default="")
    scan.add_argument("--out", default="")

    public = sub.add_parser("verify-public", help="공개 URL 전수 검증(200·바이트·404)")
    public.add_argument("--approval", default="release/approval.json")
    public.add_argument("--base-url", default=SITE_ORIGIN)
    public.add_argument("--out", default=EVIDENCE_DIR + "/public.json")

    evidence = sub.add_parser("run-evidence", help="배포 실행 증빙 필드별 판정")
    evidence.add_argument("--approval", default="release/approval.json")
    evidence.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    evidence.add_argument("--out", default=EVIDENCE_DIR + "/run.json")

    promote_cmd = sub.add_parser("promote", help="영수증·포인터 조건부 승격")
    promote_cmd.add_argument("--approval", default="release/approval.json")
    promote_cmd.add_argument("--expected-sha", default=os.environ.get("GITHUB_SHA", ""))
    promote_cmd.add_argument("--tree-sha", required=True)
    promote_cmd.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    promote_cmd.add_argument("--pages-run-id", default="")
    promote_cmd.add_argument("--approval-digest", default="")
    promote_cmd.add_argument("--main-sha", default="",
                             help="검증 잡이 기록한 기준 main SHA(현재 값은 실행기가 재조회)")
    promote_cmd.add_argument("--lock", default=EVIDENCE_DIR + "/lock.json")
    promote_cmd.add_argument("--out", default=EVIDENCE_DIR + "/promote.json")

    cleanup = sub.add_parser("cleanup", help="R2 승격 상태 확인 후 잠금 해제·회수")
    cleanup.add_argument("--approval", default="release/approval.json")
    cleanup.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    cleanup.add_argument("--lock", default=EVIDENCE_DIR + "/lock.json")
    cleanup.add_argument("--deploy", default="")
    cleanup.add_argument("--verify", dest="verify_conclusion", default="")
    cleanup.add_argument("--promote", dest="promote_conclusion", default="")
    cleanup.add_argument("--promote-recorded", action="store_true")
    cleanup.add_argument("--out", default=EVIDENCE_DIR + "/cleanup.json")

    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "verify":
            document = _read_json(args.approval)
            changed = [item for item in str(args.changed_paths).replace(",", "\n").splitlines()
                       if item.strip()]
            main_sha = args.main_sha or args.expected_sha
            first_parent = args.first_parent
            if not first_parent:
                first_parent = str((document.get("history") or {}).get("require_first_parent"))
            result = verify_release_inputs(
                document, target_commit=args.expected_sha, first_parent=first_parent,
                main_sha=main_sha, changed_paths=changed,
                target_tree_records=tree_records(args.docs), run_attempt=args.run_attempt)
            # 승인 문서 자체의 지문 — promote 잡이 같은 파일을 쓰는지 이 값으로 확인한다.
            result["approval_sha256"] = approval_digest(document)
            if args.out:
                _write(args.out, result)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.command == "acquire-lock":
            document = verify_approval(_read_json(args.approval))
            lock = acquire_lock(R2Store(r2_client(write=True)),
                               owner=f"{os.environ.get('GITHUB_REPOSITORY', QA_REPOSITORY)}"
                                     f"/{os.environ.get('GITHUB_RUN_ID', 'local')}",
                               track=document["track"], build_id=document["build_id"],
                               base_sha=args.expected_sha, run_id=args.run_id)
            _write(args.out, lock)
            print(json.dumps({key: lock[key] for key in
                              ("owner", "track", "build_id", "generation", "expires_at")},
                             ensure_ascii=False))
            return 0
        if args.command == "verify-public":
            result = verify_public_targets(_read_json(args.approval), base_url=args.base_url)
            _write(args.out, result)
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.command == "run-evidence":
            result = run_observation(_read_json(args.approval),
                                     repository=os.environ.get("GITHUB_REPOSITORY", QA_REPOSITORY),
                                     run_id=args.run_id, token=os.environ.get("GITHUB_TOKEN"),
                                     target_commit=os.environ.get("GITHUB_SHA", ""),
                                     run_attempt=int(os.environ.get("GITHUB_RUN_ATTEMPT", "1")))
            _write(args.out, result)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["verdict"] == "PASS" else 2
        if args.command == "promote":
            document = _read_json(args.approval)
            approval = verify_approval(document)
            store = R2Store(r2_client(write=True))
            if not os.path.exists(args.lock):
                raise Blocked("잠금 임대가 없습니다 — 승격하지 않습니다")
            lock = _read_json(args.lock)
            current, current_etag = store.get(pointer_key(approval["track"]))
            legacy_pointer, legacy_etag = store.get("deployments/pages.json")
            # 원격 main 은 실행기가 게이트마다 **지금** 다시 조회한다(P0-02). 토큰은 이름 하나로 통일(P1-01).
            token = github_token()
            result = promote(store, document, current=current or {},
                             current_etag=current_etag or "", target_commit=args.expected_sha,
                             target_tree_sha=args.tree_sha, run_id=args.run_id,
                             pages_run_id=int(args.pages_run_id) if args.pages_run_id else None,
                             lock=lock, main_sha=args.main_sha,
                             approval_sha256=args.approval_digest,
                             legacy_pointer=legacy_pointer, legacy_etag=legacy_etag,
                             remote_main=lambda: fetch_remote_main(
                                 repository=os.environ.get("GITHUB_REPOSITORY", QA_REPOSITORY),
                                 token=token))
            _write(args.out, result)
            print(json.dumps({key: result.get(key) for key in
                              ("status", "pointer_key", "receipt_key", "release_record",
                               "release_record_status", "resume")},
                             ensure_ascii=False))
            return 0
        if args.command == "lock-status":
            store = R2Store(r2_client(write=True))
            if not os.path.exists(args.lock):
                raise Blocked("잠금 임대 파일이 없습니다 — 승격·정리 전에 확인")
            lock = _read_json(args.lock)
            state = lease_status(lock, margin_minutes=args.min_remaining)
            owned = owned_lock_state(store, lock)
            state["ownership"] = {name: owned.get(name) for name in
                                  ("present", "matches", "reason", "checks")}
            state["run_id"] = lock.get("run_id")
            state["owner"] = lock.get("owner")
            state["generation"] = lock.get("generation")
            verdict = "OK"
            if not owned.get("present"):
                verdict = "ABSENT"
            elif not owned.get("matches"):
                verdict = "TAKEN-OVER"
            elif state["expired"]:
                verdict = "EXPIRED"
            elif not state["margin_ok"]:
                verdict = "EXPIRING"
            state["verdict"] = verdict
            _write(args.out, state)
            print(json.dumps(state, ensure_ascii=False))
            if args.soft or verdict == "OK":
                return 0
            return 2
        if args.command == "scan-artifacts":
            required = [item.strip() for item in str(args.require).replace(",", "\n").splitlines()
                        if item.strip()]
            result = scan_evidence_bundle(args.directory, require=required)
            if args.out:
                _write(args.out, result)
            print(json.dumps({"verdict": result["verdict"], "files": len(result["files"]),
                              "problems": result["problems"]}, ensure_ascii=False))
            return 0 if result["verdict"] == "PASS" else 1
        if args.command == "cleanup":
            lock = _read_json(args.lock) if os.path.exists(args.lock) else None
            store = R2Store(r2_client(write=True))
            state = (owned_lock_state(store, lock) if lock else
                     {"present": False, "matches": False, "reason": "no-lock-lease"})
            promotion = None
            release_state_result = {"state": None, "reason": "no-approval-document"}
            if os.path.exists(args.approval):
                document = _read_json(args.approval)
                release_state_result = release_state(store, document,
                                                    run_id=args.run_id or None)
                promotion = release_state_result["state"]
            else:
                release_state_result = {"state": None, "reason": "approval-document-missing"}
            decision = cleanup_decision(deploy_conclusion=args.deploy or None,
                                        verify_conclusion=args.verify_conclusion or None,
                                        promote_conclusion=args.promote_conclusion or None,
                                        lock_held=bool(lock), lock_matches=state["matches"],
                                        promote_recorded=bool(args.promote_recorded),
                                        promote_state=promotion)
            decision["lock_state"] = state
            if lock:
                # 승인 대기로 소모된 임대 수명을 증빙에 남긴다(P1-02) — 판정에는 쓰지 않는다.
                decision["lease"] = lease_status(lock)
            decision["release_state"] = release_state_summary(release_state_result)
            if decision["release"] or decision["reclaim"]:
                decision["lock"] = release_lock(store, lock)
            _write(args.out, decision)
            print(json.dumps(decision, ensure_ascii=False))
            return 0
    except Blocked as error:
        print(json.dumps({"verdict": "BLOCKED", "error": str(error)}, ensure_ascii=False))
        return 2
    except ApprovalError as error:
        print(json.dumps({"verdict": "FAIL", "error": str(error)}, ensure_ascii=False))
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
