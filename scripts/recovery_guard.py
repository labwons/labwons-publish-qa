# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:16 | 아영   | 신규 생성 — ISS-0020 첫 복구 전용 검사
# └─────────────────────────────────────────────────────
"""Fail closed before W3 creates the single recovery commit."""
import datetime as dt
import hashlib
import json
import os
import subprocess
import urllib.request
from pathlib import Path

M = "4db64fea8750b2de17e51ad751d14aae2fad25ee"
P = "c3fea969e8dfed7b429b61260708b48493a8eecb"
BUILD = "20261217-015638-sy20"
BUCKET = "labwons-database-qa"
POINTER = "qa/system/deployments/pages.json"
LOCK = "locks/isolated-eod.lock"


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:16 | 아영   | 신규 생성 — 조건 불일치 중단
# └─────────────────────────────────────────────────────
def require(ok, label):
    if not ok:
        raise SystemExit("recovery refused: " + label)


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:16 | 아영   | 신규 생성 — 고정 이력 대조
# └─────────────────────────────────────────────────────
def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:16 | 아영   | 신규 생성 — 승인 트리·공개본 검증
# └─────────────────────────────────────────────────────
def verify_revision(env):
    head = git("rev-parse", "HEAD")
    require(head == env["GITHUB_SHA"] == env["BASE_COMMIT"], "registration")
    require(git("show", "-s", "--format=%P", head) == M, "squash registration")
    require(git("rev-parse", M + "^") == P, "mount parent")
    require(set(git("diff", "--name-only", M, head).splitlines()) == {
        ".github/workflows/deploy-approved.yml", ".github/workflows/deploy.yml",
        "scripts/recovery_guard.py", ".github/workflows/recovery-ci.yml"}, "registration scope")
    require(git("rev-parse", "HEAD:docs") == "5bbcb31923b3a54473525bb78d0ebed22be2fa10", "docs")
    require(git("rev-parse", P + ":docs") == "dfc8238e95c32e68750bb4175fe9f4d5a19d1885", "mounted")
    require(env["TRACK"] == "system" and env["TRANSITION"] == "system_rollback"
            and env["BUILD_ID"] == BUILD and env["ROLLBACK_TARGET_COMMIT"] == M
            and env["TRADING_DATE"] == "20261211" and env["GITHUB_RUN_ATTEMPT"] == "1", "inputs")
    require(not git("status", "--porcelain", "--", "docs"), "dirty docs")
    for path in git("ls-tree", "-r", "--name-only", P, "docs").splitlines():
        url = "https://labwons.github.io/labwons-publish-qa/" + path[5:]
        with urllib.request.urlopen(url, timeout=15) as response:
            require(response.url == url and response.read() == subprocess.check_output(
                ["git", "show", P + ":" + path]), "public " + path)


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-17 13:16 | 아영   | 신규 생성 — 포인터와 임대 확인
# └─────────────────────────────────────────────────────
def verify_storage(client, env, lease):
    for key, tag, digest in (
        (POINTER, "fbb5a0ad64214bc39cf62574916831e6",
         "9bc8f9ec1ec618e2f448f208f2adb1a6feec26021f3f7fdeaa3bc0aa766cea2c"),
        ("deployments/pages.json", "0efa1c581f70d8edeb62a3d23511f398",
         "0af60e8b9f7c62750698856f6df68c9eaaa7914294cfaf9d438b1a589067326b"),
        ("qa/system/receipts/" + BUILD + "/49955507928-1.json", "058a71f56f8776f7dbbf0552ccecb914",
         "74184fe238c8ffe8cd3bd854b008774eeeac71bd91ec696b689cdc548e5cb500")):
        item = client.get_object(Bucket=BUCKET, Key=key)
        require(item["ETag"].strip('"') == tag and
                hashlib.sha256(item["Body"].read()).hexdigest() == digest, key)
    try:
        client.get_object(Bucket=BUCKET, Key="qa/service/deployments/pages.json")
    except client.exceptions.NoSuchKey:
        pass
    else:
        require(False, "service exists")
    if lease is not None:
        current = json.loads(client.get_object(Bucket=BUCKET, Key=LOCK)["Body"].read())
        require(dict(current, key=LOCK) == lease and current["base_sha"] == env["BASE_COMMIT"]
                and current["owner"] == "w3-rollback:system:" + env["GITHUB_RUN_ID"]
                and current["track"] == "system" and current["build_id"] == BUILD
                and dt.datetime.fromisoformat(current["expires_at"]) > dt.datetime.now(dt.timezone.utc),
                "lease")


if __name__ == "__main__":
    import boto3
    import sys
    e = os.environ
    require(e["R2_BUCKET"] == BUCKET != e.get("PROD_BUCKET"), "bucket")
    if len(sys.argv) == 1:
        verify_revision(e)
    client = boto3.client("s3", endpoint_url=f"https://{e['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
                          aws_access_key_id=e["R2_ACCESS_KEY_ID"],
                          aws_secret_access_key=e["R2_SECRET_ACCESS_KEY"], region_name="auto")
    verify_storage(client, e, json.loads(Path(sys.argv[1]).read_text()) if len(sys.argv) > 1 else None)
