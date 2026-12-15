# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-15 13:30 | 아영   | 신규 생성 · W3 QA 번들 검증 및 안전 추출
# └─────────────────────────────────────────────────────
import hashlib
import json
import os
import re
import subprocess
import tarfile
from pathlib import Path

work = Path("_approved")
doc = json.loads((work / "set.json").read_bytes())
members = doc["members"]
bundle = doc["bundle"]
required = {"index.html", "marketmap.html", "bubble.html", "sitemap.xml", "feed.xml"}
stock = re.compile(r"stocks/[0-9]{6}/index\.html")
if (doc["contract_version"] != 1 or not required <= members.keys()
        or not any(stock.fullmatch(n) for n in members)
        or any(n not in required and not stock.fullmatch(n) for n in members)
        or len(members) != doc["member_count"]):
    raise SystemExit("invalid QA member list")
digest = hashlib.sha256()
for name in sorted(members):
    digest.update((name + "|" + members[name] + "\n").encode())
if "sha256:" + digest.hexdigest() != doc["set_sha256"]:
    raise SystemExit("set checksum mismatch")
expected = members.copy()
if doc.get("member_evidence"):
    evidence = doc["member_evidence"]
    if evidence["name"] != ".labwons-build-manifest.json":
        raise SystemExit("invalid evidence path")
    expected[evidence["name"]] = evidence["sha256"]
archive = work / "bundle.tar.zst"
if (bundle["key"] != os.environ["BUNDLE_KEY"] or archive.stat().st_size != bundle["size_bytes"]
        or hashlib.sha256(archive.read_bytes()).hexdigest() != bundle["sha256"]):
    raise SystemExit("bundle verification failed")
root = work / "extract"
root.mkdir()
# Only write regular files to validated, new paths. Never restore archive metadata.
with subprocess.Popen(["zstd", "-dc", str(archive)], stdout=subprocess.PIPE) as proc:
    with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
        for entry in tar:
            if (entry.name not in expected or entry.type not in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    or entry.issparse() or not 0 <= entry.size <= 32 * 1024**2):
                raise SystemExit("unsafe, duplicate or unexpected member")
            data = tar.extractfile(entry).read()
            if hashlib.sha256(data).hexdigest() != expected.pop(entry.name):
                raise SystemExit("member verification failed")
            target = root / entry.name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                output.write(data)
    while proc.stdout.read(65536):
        pass
    proc.stdout.close()
    if proc.wait() != 0 or expected:
        raise SystemExit("incomplete bundle")
pages = [p for p in root.glob("stocks/*/index.html")
         if stock.fullmatch(p.relative_to(root).as_posix())]
if not pages or len(pages) != doc["stock_pages"]:
    raise SystemExit("stock count mismatch")
print(f"verified {len(members)} members ({len(pages)} stock pages)")
