# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-15 13:31 | 아영   | 신규 생성 · QA 하위 경로 및 공개 응답 대조
# └─────────────────────────────────────────────────────
import html
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen

base = "https://labwons.github.io/labwons-publish-qa/"
files = {}
for path in Path("docs").rglob("*"):
    if path.is_symlink():
        raise SystemExit("links prohibited")
    if not path.is_file():
        continue
    name = path.relative_to("docs").as_posix()
    if not re.fullmatch(r"index\.html|robots\.txt|sitemap\.xml|feed\.xml|bubble/index\.html|stocks/[0-9]{6}/index\.html", name):
        raise SystemExit("unexpected public file")
    files[name] = path.read_bytes()
for name, data in files.items():
    source = html.unescape(data.decode())
    if re.search(r"labwons\.com|adsbygoogle|googletagmanager|google-analytics|<base\b|<iframe\b|<form\b|http-equiv\s*=.*refresh|\bfetch\s*\(|XMLHttpRequest|sendBeacon", source, re.I):
        raise SystemExit("non-QA content")
    for link in re.findall(r"""(?:href|src|action)\s*=\s*["']([^"']+)""", source, re.I):
        resolved = urlsplit(urljoin(base + name, link))
        if (resolved.scheme != "https" or resolved.netloc != "labwons.github.io"
                or not resolved.path.startswith("/labwons-publish-qa/")):
            raise SystemExit("link outside QA site")
        rel = resolved.path.removeprefix("/labwons-publish-qa/")
        if (rel + "index.html" if not rel or rel.endswith("/") else rel) not in files:
            raise SystemExit("broken project link")
if "--http" in sys.argv:
    for name, data in files.items():
        url = base + name.removesuffix("index.html")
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
print("QA site verified", len(files))
