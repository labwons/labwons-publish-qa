# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-16 18:30 | 가희   | 신규 생성 — ISS-0020 트랙 불변 번들 검증·전체 docs 트리 합성(인계용)
# │ 2026-12-17 09:30 | 가희   | 최종 결함 보완 — 부모 실행 ID·공유 잠금 임대 결속 검증, 공개 배포 권리 게이트 분리
# │ 2026-12-17 10:05 | 가희   | 최종 병합 전 제한 보완 — 최초 시스템 롤백(legacy_root) 허용·공개 QA Pages 서비스 차단 유지
# └─────────────────────────────────────────────────────
"""ISS-0020 QA 저장소 W3 적용 스크립트 — 트랙 번들을 검증하고 전체 docs 트리에 합성한다.

`labwons-publish-qa` 저장소의 `scripts/apply_track_bundle.py` 로 추가할 파일이다. 핵심 계약은
kernel `manager.single_qa` 와 같다(독립 실행을 위해 최소 부분만 옮겨 적음).

    python scripts/apply_track_bundle.py --docs docs --set _approved/set.json \\
        --archive _approved/bundle.tar.zst --track service --transition service_switch

- set.json 계약 v2 · 트랙 소유 경로 · 구성원 SHA256 · 번들 SHA256 · 라이선스 고지 검증
- 한 트랙의 소유 경로만 지우고 대체한다. 상대 트랙(`system/` ↔ 루트)과 `robots.txt` 는
  바이트까지 보존한다(덮어쓰기 시도는 실패).
- `--transition` 은 현재 트리 상태와 정확히 맞아야 한다(경합·재전송 오류 차단).
- `--lock-lease`·`--parent-run-id` 로 부모 실행 ID 와 공유 잠금(`locks/isolated-eod.lock`) 임대
  소유자·UUID·세대·트랙·build_id·기준 SHA·만료를 검증한다(W3 는 부모 실행 자신이다).
- `--deploy-scope isolated|public`: 격리 QA 기술 검증은 권리 상태 기록만 확인하고,
  `public`(공개/실서비스 배포)은 `rights_complete=true`·`live_deploy_allowed=true` 를 요구한다.
- 심볼릭 링크·경로 이탈(`..`·절대 경로)은 거부한다.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import tarfile
from pathlib import Path

ROBOTS_SHA256 = "331ea9090db0c9f6f597bd9840fd5b171830f6e0b3ba1cb24dfa91f0c95aedc1"
SERVICE_ASSET_NAMES = {
    "css/fonts/bootstrap-icons.woff", "css/fonts/bootstrap-icons.woff2", "css/icon.min.css",
    "css/select2.min.css", "css/style.min.css", "css/swiper-bundle.min.css",
    "img/favicon.ico", "img/footer-bg.png", "img/logo-footer.png", "img/logo-header.png",
    "img/logo-text.png", "img/reset.png", "img/search.png", "img/triangle_down.png",
    "img/undo.png", "js/jquery-3.6.1.min.js", "js/labwons-1.0.0.min.js",
    "js/lightweight-charts-5.3.0.standalone.production.js", "js/plotly-2.35.2-r0.1.min.js",
    "js/select2.min.js", "js/swiper-bundle.min.js",
}
NOTICES_MEMBER = "src/THIRD_PARTY_NOTICES.txt"
EXCLUDED_ASSETS = {"src/css/adsense.min.css", "src/css/apexcharts.css"}
STOCK = re.compile(r"stocks/[0-9]{6}/index\.html")
SHA = re.compile(r"^[0-9a-f]{64}$")
BUILD_ID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")
LOCK_KEY = "locks/isolated-eod.lock"
DEPLOY_SCOPES = ("isolated", "public")


class ContractError(RuntimeError):
    pass


def safe_name(name: str) -> str:
    text = str(name)
    if (not text or text.startswith("/") or "\\" in text or "\x00" in text
            or any(part in ("", ".", "..") for part in text.split("/"))):
        raise ContractError(f"unsafe path: {name!r}")
    return text


def fingerprint(tree: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for name in sorted(tree):
        digest.update(f"{name}|{hashlib.sha256(tree[name]).hexdigest()}\n".encode())
    return "sha256:" + digest.hexdigest()


def canonical(document: dict) -> bytes:
    return json.dumps(document, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def set_digest(document: dict) -> str:
    payload = {key: value for key, value in document.items() if key != "set_document_sha256"}
    return "sha256:" + hashlib.sha256(canonical(payload)).hexdigest()


def set_sha(members: dict[str, str]) -> str:
    digest = hashlib.sha256()
    for name in sorted(members):
        digest.update(f"{name}|{members[name]}\n".encode())
    return "sha256:" + digest.hexdigest()


def is_service_path(name: str) -> bool:
    if name in ("index.html", "bubble/index.html") or name == NOTICES_MEMBER:
        return True
    if STOCK.fullmatch(name):
        return True
    if name.startswith("src/"):
        rest = name[len("src/"):]
        return rest in SERVICE_ASSET_NAMES or name == NOTICES_MEMBER
    return False


def is_legacy_root(name: str) -> bool:
    return (name in ("index.html", "bubble/index.html", "feed.xml", "sitemap.xml")
            or bool(STOCK.fullmatch(name)))


def validate_members(track: str, members: dict) -> dict[str, str]:
    if not isinstance(members, dict) or not members:
        raise ContractError("empty member list")
    clean = {}
    for raw_name, digest in members.items():
        name = safe_name(raw_name)
        if not isinstance(digest, str) or not SHA.fullmatch(digest):
            raise ContractError(f"bad member sha: {name}")
        if name == "robots.txt":
            raise ContractError("robots.txt is common and read-only")
        if track == "system":
            if not name.startswith("system/"):
                raise ContractError(f"system member outside system/: {name}")
            inner = name[len("system/"):]
            if inner not in ("index.html", "bubble/index.html", "sitemap.xml", "feed.xml") \
                    and not STOCK.fullmatch(inner):
                raise ContractError(f"unexpected system member: {name}")
        elif track == "service":
            if name.startswith("system/") or not is_service_path(name):
                raise ContractError(f"unexpected service member: {name}")
        else:
            raise ContractError(f"unknown track: {track}")
        clean[name] = digest
    if track == "system":
        for required in ("system/index.html", "system/bubble/index.html"):
            if required not in clean:
                raise ContractError(f"missing system member: {required}")
    else:
        for required in ("index.html", "bubble/index.html", NOTICES_MEMBER):
            if required not in clean:
                raise ContractError(f"missing service member: {required}")
        if not any(STOCK.fullmatch(n) for n in clean):
            raise ContractError("service set has no stock report")
    return clean


def verify_set(document: dict, *, track: str, deploy_scope: str = "isolated") -> dict[str, str]:
    if deploy_scope not in DEPLOY_SCOPES:
        raise ContractError(f"unknown deploy scope: {deploy_scope}")
    if document.get("contract_version") != 2:
        raise ContractError("set.json contract_version must be 2")
    if document.get("track") != track:
        raise ContractError("set.json track mismatch")
    build_id = str(document.get("build_id") or "")
    if not BUILD_ID.fullmatch(build_id):
        raise ContractError("bad build_id")
    members = validate_members(track, document.get("members"))
    recomputed = set_sha(members)
    if document.get("set_sha256") != recomputed:
        raise ContractError("set_sha256 mismatch")
    if int(document.get("member_count") or 0) != len(members):
        raise ContractError("member_count mismatch")
    if not document.get("set_document_sha256") or document["set_document_sha256"] != set_digest(document):
        raise ContractError("set_document_sha256 mismatch")
    bundle = document.get("bundle") or {}
    if bundle.get("key") != f"qa/{track}/artifacts/{build_id}/bundle.tar.zst":
        raise ContractError("bundle key is outside the track artifact prefix")
    if not SHA.fullmatch(str(bundle.get("sha256") or "")):
        raise ContractError("bundle sha256 missing")
    if track == "service":
        if document.get("notices") != NOTICES_MEMBER or NOTICES_MEMBER not in members:
            raise ContractError("service notice member missing")
        rights = document.get("rights")
        # ⑤ 권리 상태는 **기록**이다 — 계약은 형식만 검증하고, 공개 배포 차단은
        # deploy_scope=public 게이트가 한다(격리 QA 기술 검증과 혼선 방지).
        if (not isinstance(rights, dict)
                or not isinstance(rights.get("rights_complete"), bool)
                or not isinstance(rights.get("live_deploy_allowed"), bool)):
            raise ContractError("service rights record missing (rights_complete/live_deploy_allowed)")
        if deploy_scope == "public" and not (rights.get("rights_complete")
                                             and rights.get("live_deploy_allowed")):
            raise ContractError("public deploy requires confirmed rights "
                                "(rights_complete=true, live_deploy_allowed=true)")
    if document.get("qa_mark") != "synthetic-only":
        raise ContractError("synthetic-only mark missing")
    return members


def validate_lock_lease(lease: dict, *, track: str, build_id: str,
                        base_commit: str | None = None, parent_run_id: str | None = None,
                        owner_prefix: str | None = None, now=None) -> dict:
    """공유 실행 잠금 임대 문서가 W3 실행·트랙·build_id·기준 SHA 에 결속되는지 검증한다."""
    from datetime import datetime, timezone

    if not isinstance(lease, dict):
        raise ContractError("lock lease json must be an object")
    problems = []
    if str(lease.get("key") or LOCK_KEY) != LOCK_KEY:
        problems.append("key")
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:-]{0,127}", str(lease.get("owner") or "")):
        problems.append("owner")
    if owner_prefix is not None and not str(lease.get("owner") or "").startswith(owner_prefix):
        problems.append("owner_prefix")
    if not re.fullmatch(r"[0-9a-f]{32}", str(lease.get("uuid") or "")):
        problems.append("uuid")
    if not re.fullmatch(r"[1-9][0-9]*", str(lease.get("generation") or "")):
        problems.append("generation")
    if str(lease.get("track") or "") != track:
        problems.append("track")
    if str(lease.get("build_id") or "") != build_id:
        problems.append("build_id")
    if base_commit is not None and lease.get("base_sha") not in (None, "") \
            and str(lease.get("base_sha")) != str(base_commit):
        problems.append("base_sha")
    run_id = str(lease.get("run_id") or "")
    if parent_run_id is not None and run_id and str(lease.get("owner") or "").startswith("w3-rollback:"):
        # 롤백 임대는 W3 롤백 실행이 직접 소유한다 — 부모 실행 ID 와 run_id 결속을 검증한다.
        parent = str(parent_run_id)
        if not (run_id == parent or run_id.startswith(parent + "-")):
            problems.append("run_id")
    try:
        expires = datetime.fromisoformat(str(lease.get("expires_at")).replace("Z", "+00:00"))
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        stamp = now or datetime.now(timezone.utc)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        if expires <= stamp:
            problems.append("expired")
    except ValueError:
        problems.append("expires_at")
    if problems:
        raise ContractError("shared lock lease binding mismatch: " + ", ".join(problems))
    return {"key": LOCK_KEY, "owner": str(lease["owner"]), "uuid": str(lease["uuid"]),
            "generation": int(lease["generation"]), "track": track, "build_id": build_id}


def check_parent_run(parent_run_id: str | None) -> int:
    """부모 실행 ID 검증 — 이 스크립트를 실행하는 W3 실행 ID 와 같아야 한다."""
    import os

    if not parent_run_id or not re.fullmatch(r"[1-9][0-9]*", str(parent_run_id)):
        raise ContractError("parent_run_id is required to bind the W3 run")
    actual = str(os.environ.get("GITHUB_RUN_ID") or "")
    if actual and actual != str(parent_run_id):
        raise ContractError("parent_run_id does not match this run (GITHUB_RUN_ID)")
    return int(parent_run_id)


def read_bundle(archive: bytes, members: dict[str, str], bundle: dict) -> dict[str, bytes]:
    if len(archive) != int(bundle.get("size_bytes") or 0):
        raise ContractError("bundle size mismatch")
    if hashlib.sha256(archive).hexdigest() != bundle.get("sha256"):
        raise ContractError("bundle sha256 mismatch")
    try:
        import zstandard

        raw = zstandard.ZstdDecompressor().decompress(archive)
    except Exception as error:  # noqa: BLE001
        raise ContractError(f"cannot decompress bundle: {type(error).__name__}") from None
    expected = dict(members)
    restored: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        for item in tar.getmembers():
            name = safe_name(item.name)
            if (name not in expected or name in restored or not item.isfile()
                    or item.issparse() or not 0 <= item.size <= 32 * 1024 ** 2):
                raise ContractError(f"unsafe or unexpected bundle member: {item.name}")
            data = tar.extractfile(item).read()
            if hashlib.sha256(data).hexdigest() != expected.pop(name):
                raise ContractError(f"member sha mismatch: {name}")
            restored[name] = data
    if expected:
        raise ContractError("bundle missing members: " + ", ".join(sorted(expected)[:5]))
    return restored


def read_tree(root: Path) -> dict[str, bytes]:
    tree: dict[str, bytes] = {}
    if not root.is_dir():
        raise ContractError(f"docs directory missing: {root}")
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ContractError(f"symlink prohibited: {path}")
        if path.is_file():
            tree[safe_name(path.relative_to(root).as_posix())] = path.read_bytes()
    return tree


def compose(tree: dict[str, bytes], *, track: str, transition: str,
            replacement: dict[str, bytes]) -> tuple[dict[str, bytes], list[str], list[str], list[str]]:
    if "robots.txt" in tree and hashlib.sha256(tree["robots.txt"]).hexdigest() != ROBOTS_SHA256:
        raise ContractError("robots.txt is not the pinned bytes")
    if "robots.txt" not in tree:
        raise ContractError("robots.txt missing")
    current_system = sorted(n for n in tree if n.startswith("system/"))
    current_service = sorted(n for n in tree if n != "robots.txt" and not n.startswith("system/"))
    legacy_present = sorted(n for n in tree if is_legacy_root(n) and not n.startswith("system/"))
    if transition == "system_mount":
        owned: list[str] = []
        if current_system:
            raise ContractError("system tree already exists; use system_update")
    elif transition == "system_update":
        owned = current_system
    elif transition == "service_switch":
        if not current_system:
            raise ContractError("system track must be mounted before service switch")
        owned = legacy_present
        if not owned:
            raise ContractError("no legacy root paths to replace")
        for moved in ("system/feed.xml", "system/sitemap.xml"):
            if moved not in tree and any(n in owned for n in ("feed.xml", "sitemap.xml")):
                raise ContractError(f"{moved} missing; refusing to remove root feed/sitemap")
    elif transition == "service_update":
        owned = current_service
        if not owned:
            raise ContractError("no service tree to update")
    elif transition in ("service_rollback", "system_rollback"):
        owned = current_service if transition == "service_rollback" else current_system
    else:
        raise ContractError(f"unknown transition: {transition}")
    for name in owned:
        safe_name(name)
        if name == "robots.txt":
            raise ContractError("robots.txt cannot be owned")
        if track == "system" and not name.startswith("system/"):
            raise ContractError(f"system cannot touch {name}")
        if track == "service" and name.startswith("system/"):
            raise ContractError(f"service cannot touch {name}")
    for name in replacement:
        name = safe_name(name)
        if name == "robots.txt":
            raise ContractError("robots.txt is read-only")
        if track == "system":
            if not name.startswith("system/"):
                raise ContractError(f"system replacement outside system/: {name}")
        else:
            if name.startswith("system/") or not (is_service_path(name) or is_legacy_root(name)):
                raise ContractError(f"service replacement outside its scope: {name}")
    kept = {name: data for name, data in tree.items() if name not in set(owned)}
    collision = sorted(set(kept) & set(replacement))
    if collision:
        raise ContractError("protected/counterpart paths would be overwritten: " + ", ".join(collision))
    result = dict(kept)
    result.update(replacement)
    if track == "service":
        before_system = {n: d for n, d in tree.items() if n.startswith("system/")}
        after_system = {n: d for n, d in result.items() if n.startswith("system/")}
        if before_system != after_system:
            raise ContractError("service change altered system track bytes")
    else:
        before_service = {n: d for n, d in tree.items()
                          if n != "robots.txt" and not n.startswith("system/")}
        after_service = {n: d for n, d in result.items()
                         if n != "robots.txt" and not n.startswith("system/")}
        if before_service != after_service:
            raise ContractError("system change altered service track bytes")
    if result.get("robots.txt") != tree.get("robots.txt"):
        raise ContractError("robots.txt changed")
    added = sorted(n for n in replacement if n not in tree)
    updated = sorted(n for n in replacement if n in set(owned))
    return result, sorted(owned), added, updated


def write_tree(root: Path, tree: dict[str, bytes]) -> None:
    existing = read_tree(root)
    for name in sorted(set(existing) - set(tree)):
        (root / name).unlink()
        parent = (root / name).parent
        while parent != root and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
    for name, data in sorted(tree.items()):
        if existing.get(name) == data:
            continue
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--docs", default="docs")
    parser.add_argument("--set", default=None)
    parser.add_argument("--archive", default=None)
    parser.add_argument("--track", required=True, choices=["system", "service"])
    parser.add_argument("--transition", required=True,
                        choices=["system_mount", "system_update", "service_switch",
                                 "service_update", "service_rollback", "system_rollback"])
    parser.add_argument("--rollback-target", default=None,
                        help="롤백 시 되돌아갈 이전 승인 docs 디렉터리")
    parser.add_argument("--build-id", default=None,
                        help="빌드 ID(권장: 호출 스크립트가 W3 입력과 함께 전달)")
    parser.add_argument("--base-commit", default=None,
                        help="변경 전 QA main 커밋 SHA(공유 잠금 base_sha 결속 검증)")
    parser.add_argument("--parent-run-id", default=None,
                        help="이 W3 실행 ID(GITHUB_RUN_ID) — 부모 실행 결속 검증")
    parser.add_argument("--lock-lease", default=None,
                        help="공유 잠금 임대 JSON(_approved/lock-lease.json) — 소유자·UUID·세대 검증")
    parser.add_argument("--deploy-scope", choices=list(DEPLOY_SCOPES), default="isolated",
                        help="isolated=격리 QA 기술 검증 / public=공개·실서비스 배포(권리 게이트)")
    args = parser.parse_args(argv)
    try:
        root = Path(args.docs)
        current = read_tree(root)
        rollback = args.transition in ("service_rollback", "system_rollback")
        binding = {"parent_run_id": None, "lock_owner": None, "lock_uuid": None,
                   "lock_generation": None}
        if args.parent_run_id is not None:
            binding["parent_run_id"] = check_parent_run(args.parent_run_id)
        lease = None
        if args.lock_lease:
            lease = json.loads(Path(args.lock_lease).read_text(encoding="utf-8"))
        members = None
        if rollback:
            if not args.rollback_target:
                raise ContractError("rollback requires --rollback-target")
            target = read_tree(Path(args.rollback_target))
            if args.track == "service":
                replacement = {n: d for n, d in target.items()
                               if is_legacy_root(n) and not n.startswith("system/")}
                if not replacement:
                    raise ContractError("rollback target has no track files")
                if args.deploy_scope == "public" and any(n.startswith("src/") for n in target):
                    # 공개 QA Pages — 권리 미확인 서비스 자산(서비스 트리)으로의 롤백은 공개 배포다.
                    raise ContractError("public deploy blocks rights-unconfirmed service rollback "
                                        "(rights_complete=false, live_deploy_allowed=false)")
            else:
                # 시스템 롤백: 일반 롤백은 이전 system/ 트리로, 최초 롤백은 system/ 없는
                # legacy_root 대상이라 replacement 가 비어 system/ 를 제거한다.
                replacement = {n: d for n, d in target.items() if n.startswith("system/")}
                if not replacement and "index.html" not in target:
                    raise ContractError("rollback target has no system track files "
                                        "and is not a legacy_root tree")
        else:
            if not args.set or not args.archive:
                raise ContractError("bundle transition requires --set and --archive")
            document = json.loads(Path(args.set).read_text(encoding="utf-8"))
            members = verify_set(document, track=args.track, deploy_scope=args.deploy_scope)
            replacement = read_bundle(Path(args.archive).read_bytes(), members,
                                      document.get("bundle") or {})
            if set(replacement) != set(members):
                raise ContractError("replacement members do not match set.json")
            if args.build_id and args.build_id != str(document.get("build_id") or ""):
                raise ContractError("build_id does not match set.json")
            lease_build_id = str(args.build_id or document.get("build_id") or "")
            if lease is not None:
                checked = validate_lock_lease(lease, track=args.track, build_id=lease_build_id,
                                              base_commit=args.base_commit,
                                              parent_run_id=args.parent_run_id,
                                              owner_prefix=f"prepare:{args.track}:")
                binding.update(lock_owner=checked["owner"], lock_uuid=checked["uuid"],
                               lock_generation=checked["generation"])
        if rollback and lease is not None:
            if not args.build_id:
                raise ContractError("rollback lock lease requires --build-id")
            checked = validate_lock_lease(lease, track=args.track, build_id=args.build_id,
                                          base_commit=args.base_commit,
                                          parent_run_id=args.parent_run_id,
                                          owner_prefix=f"w3-rollback:{args.track}:")
            binding.update(lock_owner=checked["owner"], lock_uuid=checked["uuid"],
                           lock_generation=checked["generation"])
        result, removed, added, updated = compose(
            current, track=args.track, transition=args.transition, replacement=replacement)
        if rollback:
            if args.track == "system" and not replacement:
                if any(n.startswith("system/") for n in result):
                    raise ContractError("initial system rollback left system/ files")
                if "index.html" not in result:
                    raise ContractError("system rollback target is not legacy_root")
            if args.track == "service":
                if not any(n.startswith("system/") for n in result):
                    raise ContractError("service rollback lost the system track")
                if not any(is_legacy_root(n) and not n.startswith("system/") for n in result):
                    raise ContractError("service rollback has no root files")
        write_tree(root, result)
        print(json.dumps({"ok": True, "track": args.track, "transition": args.transition,
                          "removed": removed, "added": added, "updated": updated,
                          "files": len(result), "fingerprint": fingerprint(result),
                          "deploy_scope": args.deploy_scope, "binding": binding},
                         ensure_ascii=False))
        return 0
    except ContractError as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
