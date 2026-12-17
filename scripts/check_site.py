# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-15 13:31 | 아영   | 신규 생성 · QA 하위 경로 및 공개 응답 대조
# │ 2026-12-16 18:30 | 가희   | ISS-0020 단일 QA — 서비스 루트 + /system 트랙·고정 자산·전체 트리 검사
# │ 2026-12-17 10:05 | 가희   | 최종 병합 전 제한 보완 — legacy_root / system_mounted / service_switched 상태별 검증 조건
# └─────────────────────────────────────────────────────
import hashlib
import html
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen

SITE_ORIGIN = "https://labwons.github.io"
PROJECT_PATH = "/labwons-publish-qa/"
PROJECT_BASE = SITE_ORIGIN + PROJECT_PATH
ROBOTS_SHA256 = "331ea9090db0c9f6f597bd9840fd5b171830f6e0b3ba1cb24dfa91f0c95aedc1"
SERVICE_ASSETS = (
    "src/css/icon.min.css", "src/css/select2.min.css", "src/css/style.min.css",
    "src/css/swiper-bundle.min.css", "src/css/fonts/bootstrap-icons.woff",
    "src/css/fonts/bootstrap-icons.woff2", "src/img/favicon.ico", "src/img/footer-bg.png",
    "src/img/logo-footer.png", "src/img/logo-header.png", "src/img/logo-text.png",
    "src/img/reset.png", "src/img/search.png", "src/img/triangle_down.png", "src/img/undo.png",
    "src/js/jquery-3.6.1.min.js", "src/js/labwons-1.0.0.min.js",
    "src/js/lightweight-charts-5.3.0.standalone.production.js",
    "src/js/plotly-2.35.2-r0.1.min.js", "src/js/select2.min.js", "src/js/swiper-bundle.min.js",
    "src/THIRD_PARTY_NOTICES.txt",
)
ASSET_SET = set(SERVICE_ASSETS)
LEGACY_ROOT_ALLOWED = re.compile(
    r"(index\.html|bubble/index\.html|feed\.xml|sitemap\.xml|stocks/[0-9]{6}/index\.html)")
SYSTEM_ALLOWED = re.compile(
    r"system/(index\.html|bubble/index\.html|sitemap\.xml|feed\.xml|stocks/[0-9]{6}/index\.html)")
SERVICE_ALLOWED = re.compile(
    r"(index\.html|bubble/index\.html|stocks/[0-9]{6}/index\.html)")
FORBIDDEN = re.compile(
    r"labwons\.com|adsbygoogle|googletagmanager|google-analytics|<base\b|<iframe\b|<form\b"
    r"|http-equiv\s*=.*refresh|\bfetch\s*\(|XMLHttpRequest|sendBeacon", re.I)
# 전환 이름별로 기대할 수 있는 상태. 최초 시스템 롤백은 legacy_root, 그 외 롤백은 이전 단계로 돌아간다.
STATE_TRANSITIONS = {
    "system_mount": {"system_mounted"},
    "system_update": {"system_mounted"},
    "service_switch": {"service_switched"},
    "service_update": {"service_switched"},
    "system_rollback": {"legacy_root", "system_mounted"},
    "service_rollback": {"system_mounted", "service_switched"},
}


def detect_state(names) -> str:
    """파일 집합으로 트리 상태를 판별한다 — legacy_root / system_mounted / service_switched."""
    has_system = any(name.startswith("system/") for name in names)
    has_service_assets = any(name.startswith("src/") for name in names)
    if has_system and has_service_assets:
        return "service_switched"
    if has_system:
        return "system_mounted"
    if has_service_assets:
        raise SystemExit("mixed state: service assets without system track")
    return "legacy_root"


def allowed_for_state(name: str, state: str) -> bool:
    if name == "robots.txt":
        return True
    if state == "legacy_root":
        return bool(LEGACY_ROOT_ALLOWED.fullmatch(name))
    if state == "system_mounted":
        return bool(LEGACY_ROOT_ALLOWED.fullmatch(name) or SYSTEM_ALLOWED.fullmatch(name))
    if state == "service_switched":
        return bool(name in ASSET_SET or SERVICE_ALLOWED.fullmatch(name)
                    or SYSTEM_ALLOWED.fullmatch(name))
    return False


def parse_args(argv):
    http_mode = False
    transition = None
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--http":
            http_mode = True
        elif arg == "--transition":
            index += 1
            if index >= len(argv):
                raise SystemExit("--transition requires a value")
            transition = argv[index]
        elif arg.startswith("--transition="):
            transition = arg.split("=", 1)[1]
        else:
            raise SystemExit(f"unknown argument: {arg}")
        index += 1
    return http_mode, transition


def main() -> int:
    http_mode, transition = parse_args(sys.argv[1:])
    docs = Path("docs")
    files = {}
    for path in sorted(docs.rglob("*")):
        if path.is_symlink():
            raise SystemExit("links prohibited")
        if not path.is_file():
            continue
        name = path.relative_to(docs).as_posix()
        files[name] = path.read_bytes()
    if "robots.txt" not in files:
        raise SystemExit("robots.txt missing")
    if hashlib.sha256(files["robots.txt"]).hexdigest() != ROBOTS_SHA256:
        raise SystemExit("robots.txt must keep the pinned bytes")
    if any(name in files for name in ("system/src/css/apexcharts.css", "src/css/apexcharts.css",
                                      "src/css/adsense.min.css")):
        raise SystemExit("excluded unverified asset present")
    state = detect_state(files)
    if state == "legacy_root":
        if "index.html" not in files:
            raise SystemExit("legacy_root state requires docs/index.html")
    elif state == "system_mounted":
        for required in ("index.html", "system/index.html"):
            if required not in files:
                raise SystemExit(f"{state} state requires docs/{required}")
    else:  # service_switched
        for required in ("index.html", "system/index.html", "src/THIRD_PARTY_NOTICES.txt"):
            if required not in files:
                raise SystemExit(f"{state} state requires docs/{required}")
        if "feed.xml" in files or "sitemap.xml" in files:
            raise SystemExit("service_switched state must not keep root feed.xml/sitemap.xml")
    if transition is not None:
        if transition not in STATE_TRANSITIONS:
            raise SystemExit(f"unknown transition: {transition}")
        if state not in STATE_TRANSITIONS[transition]:
            raise SystemExit(f"state {state} is not valid for transition {transition}")
    for name in sorted(files):
        if not allowed_for_state(name, state):
            raise SystemExit(f"unexpected public file: {name} ({state})")
    for name in sorted(files):
        data = files[name]
        if name.endswith(".xml") or name == "robots.txt" or name.startswith("src/"):
            if name.endswith(".xml") and re.search(r"labwons\.com", data.decode(errors="ignore"),
                                                   re.I):
                raise SystemExit("production domain in feed/sitemap")
            continue
        source = html.unescape(data.decode())
        if FORBIDDEN.search(source):
            raise SystemExit(f"non-QA content: {name}")
        if name.startswith("system/"):
            track_prefix = PROJECT_PATH + "system/"
        else:
            track_prefix = PROJECT_PATH
        for link in re.findall(r"""(?:href|src|action)\s*=\s*["']([^"']+)["']""", source, re.I):
            resolved = urlsplit(urljoin(PROJECT_BASE + name, link))
            if (resolved.scheme != "https" or resolved.netloc != "labwons.github.io"
                    or not resolved.path.startswith(track_prefix)):
                raise SystemExit(f"link outside track: {name} -> {link}")
            rel = resolved.path.removeprefix(PROJECT_PATH)
            if name.startswith("system/") != rel.startswith("system/"):
                raise SystemExit(f"cross-track link: {name} -> {link}")
            target = rel + "index.html" if (not rel or rel.endswith("/")) else rel
            if target not in files:
                raise SystemExit(f"broken project link: {name} -> {link}")
    if http_mode:
        for name, data in files.items():
            url = PROJECT_BASE + name.removesuffix("index.html")
            for attempt in range(6):
                try:
                    with urlopen(url, timeout=12) as r:
                        if r.status == 200 and r.url == url and r.read() == data:
                            break
                except OSError:
                    pass
                time.sleep(5)
            else:
                raise SystemExit("HTTP verification failed: " + name)
    print("QA site verified", len(files), "state=" + state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
