# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
"""검토된 Git blob만 별도 경로에 추출하고 공개 응답을 대조한다."""
from html.parser import HTMLParser
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener

BASE = '5bc9726d980f15448e9a3f7f4b4ca9fb43b1302f'
LEGACY = '6ee9d8d68fe17277def49322601188ae718bccb7789d23d164ce12e027e94fd8'
PREVIEW = '2b0b1a1af06666179ac08aa9d1834dc724b827c88cc9aab1c9808e607a89cad0'
# 최종 승인 근거와 PR #41 확정본이 없으면 어떤 입력으로도 실행하지 않는다.
PINNED_REVIEW = None
CODE = 'a32cb5acfba90f629c636ad642a6c832746f0972'
MERGE = '7d8f246d5699eca4ca4d0bd992342f965150ed02'
MAIN = '96fa728f156adbfe5cdc8ccaa2923fcf48d9bb2d'
REFERENCE = '5b7dc5650199b9df68fa7ca7eb8c03d5df382cefe03868e1cac0da51eaec7956'
MANIFEST = '00a149f030ae60dae0e86b9818b5220a34dec4022d8cc0065441c179d07a7b79'
REBUILT = 'd6a95aa660553544ab77e45ac22ab551850426d2e796e88a75fb271425ad9621'
RIGHTS = '79c36e871e9e985e9b7bf354e0cd3702f20d08ac288705c785e467cdc619eb4f'
BROWSER = '705b4b7de72249cdaca9786ed964088c235e029aad345cbf4a3ede29bbe06b55'
PREFIX = '/labwons-publish-qa/'
B_PATHS = frozenset("""
bubble/index.html
index.html
robots.txt
src/THIRD_PARTY_NOTICES.txt
src/css/fonts/bootstrap-icons.woff
src/css/fonts/bootstrap-icons.woff2
src/css/icon.min.css
src/css/select2.min.css
src/css/style.min.css
src/css/swiper-bundle.min.css
src/img/favicon.ico
src/img/footer-bg.png
src/img/logo-footer.png
src/img/logo-header.png
src/img/logo-text.png
src/img/reset.png
src/img/search.png
src/img/triangle_down.png
src/img/undo.png
src/js/jquery-3.6.1.min.js
src/js/labwons-1.0.0.min.js
src/js/lightweight-charts-5.3.0.standalone.production.js
src/js/plotly-2.35.2-r0.2.min.js
src/js/select2.min.js
src/js/swiper-bundle.min.js
stocks/991001/index.html
stocks/991002/index.html
stocks/991003/index.html
""".split())
OLD_ONLY = {'src/css/adsense.min.css', 'src/css/apexcharts.css', 'src/js/plotly-2.35.2-r0.1.min.js'}
RETIRED = {PREVIEW, 'a3014e846186038179b193048d6ba2eb09e226d25741c59756d87dc1c21b21c6'}
URL = 'https://labwons.github.io/labwons-publish-qa/'


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def git(*args):
    return subprocess.check_output(['git', *args])


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def require(ok, message):
    if not ok:
        raise ValueError(message)


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def digest(data):
    return hashlib.sha256(data).hexdigest()


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def source(sha):
    result = {}
    for record in git('ls-tree', '-rz', sha, 'docs/').split(b'\0')[:-1]:
        meta, path = record.decode('ascii').split('\t', 1)
        mode, kind, oid = meta.split()
        require((mode, kind) == ('100644', 'blob'), 'non-regular file')
        require(re.fullmatch(r'docs/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*', path),
                'unsafe path')
        result[path[5:]] = git('cat-file', 'blob', oid)
    return result


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def fingerprint(files):
    return {path: digest(data) for path, data in files.items()}


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def tree(files):
    return digest(json.dumps(fingerprint(files), sort_keys=True).encode())


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
class Links(HTMLParser):
    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-23 12:34 | 아영   | 신규 생성
    # └─────────────────────────────────────────────────────
    def handle_starttag(self, tag, attrs):
        require(tag not in ('base', 'iframe', 'form', 'object', 'embed'), 'unsafe tag')
        for key, value in attrs:
            require(key not in ('srcset', 'action', 'formaction', 'ping'), 'alternate URL')
            if key not in ('href', 'src'):
                continue
            if tag == 'a' and key == 'href' and value in ('#', 'https://www.tradingview.com/'):
                continue
            prefix = '/labwons-publish-qa/'
            require(value and value.startswith(prefix), 'external or wrong base')
            path = value[len(prefix):]
            if not path or path.endswith('/'):
                path += 'index.html'
            require(path in B_PATHS, 'unknown link')


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def service(files):
    require(set(files) == B_PATHS and all(files.values()), 'B paths only')
    for path, data in files.items():
        if path.endswith('.html'):
            text = data.decode('utf-8')
            require('<meta charset="utf-8">' in text.lower()
                    and '<meta name="robots" content="noindex,nofollow">' in text.lower()
                    and 'Content-Security-Policy' in text, 'HTML policy')
            parser = Links()
            parser.feed(text)
            parser.close()


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def notices(files):
    data = files['src/THIRD_PARTY_NOTICES.txt']
    require(digest(data) == '9a8283587c7dba951ef75a5d837551162570aea1124da5870056c61a9f9369f3',
            'notice mismatch')
    for start, length, expected in (
        (b'Copyright (c) 2023, MapLibre contributors', 5984,
         'ee5fc05a0677eaf69601d2c7db0d9ecd6cc27c3abc1d0733bc9ed34707cf8ef2'),
        (b'Copyright 2008 Fair Oaks Labs, Inc.', 1465,
         '18d45466ba3253deae04667e267a91ea8de8548f18c1125264d1c9db28194cc1'),
    ):
        require(any(digest(data[m.start():m.start()+length]) == expected
                    for m in re.finditer(re.escape(start), data)), 'BSD notice missing')
    require(digest(files['src/js/plotly-2.35.2-r0.2.min.js']) ==
            'c6f7d55294f0cd3eb8f16facfa7d9491fed1a9732db0516fa0b1a59d347c2b5a',
            'wrong Plotly build')


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def excluded(previous, target):
    system = {'system/' + p for p in previous if p != 'robots.txt'}
    absent = (set(previous) | B_PATHS | OLD_ONLY | system) - set(target)
    return {PREFIX + p.removesuffix('index.html') for p in absent} | {PREFIX + 'system/index.html'}


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def approved(env, record, head, files, previous):
    require(env['GITHUB_REPOSITORY'] == 'labwons/labwons-publish-qa'
            and env['GITHUB_REF'] == 'refs/heads/main'
            and env['GITHUB_EVENT_NAME'] == 'workflow_dispatch'
            and env['GITHUB_RUN_ATTEMPT'] == '1', 'wrong context')
    require(re.fullmatch('[a-f0-9]{40}', head)
            and head == env['MAIN_SHA'] == env['GITHUB_SHA'], 'wrong revision')
    mode = env['MODE']
    require(mode in ('publish', 'restore'), 'wrong mode')
    require(record['restore_from'] == BASE and tree(previous) == LEGACY, 'baseline drift')
    service(files)
    notices(files)
    require(record['binding'] == dict(code=CODE, merge=MERGE, main=MAIN, manifest=MANIFEST,
                                      reference=REFERENCE, regenerated=REBUILT)
            and record['tree'] == REBUILT
            and record['excluded_urls'] == sorted(excluded(previous, files))
            and record['restore_excluded_urls'] == sorted(excluded(previous, previous)),
            'unreviewed candidate or URL set')
    require(record['files'] == fingerprint(files) and tree(files) == record['tree']
            and record['tree'] not in RETIRED and files['robots.txt'] == previous['robots.txt'],
            'candidate mismatch')
    require(record['profile'] == 'B' and 'combined_pass' not in record
            and record['source_commit'] == CODE, 'profile')
    require(set(record['proof']) == {'service_b', 'rights', 'publish', 'restore'}
            and len(set(record['proof'].values())) == 4
            and all(re.fullmatch('[a-f0-9]{64}', v) for v in record['proof'].values()),
            'missing independent evidence')
    require(record['proof']['service_b'] == BROWSER and record['proof']['rights'] == RIGHTS,
            'wrong evidence')
    require(record['scope'] == {'publish': record['tree'], 'restore': LEGACY}
            and env['AUTHORIZATION'] == record['proof'][mode], 'wrong approval scope')
    require(env['REVIEW'] == digest(json.dumps(record, sort_keys=True).encode())
            == PINNED_REVIEW, 'unbound review')
    target = files if mode == 'publish' else previous
    require(tree(target) == env['TREE'], 'wrong requested digest')
    return target


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
class NoRedirect(HTTPRedirectHandler):
    # ┌ 변경 이력 (Change Log) ─────────────────────────────
    # │ DATE             | AUTHOR | 수정내용
    # │ 2026-12-23 11:18 | 아영   | 신규 생성
    # └─────────────────────────────────────────────────────
    def redirect_request(self, *args):
        return None


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def verify_http(target, removed, fetch):
    expected = {PREFIX + p.removesuffix('index.html'): data for p, data in target.items()}
    require(not expected.keys() & removed, 'overlapping URLs')
    for path in sorted(expected.keys() | removed):
        url = 'https://labwons.github.io' + path
        try:
            with fetch(url, timeout=15) as response:
                require(path in expected and response.status == 200 and response.url == url
                        and response.read() == expected[path], 'HTTP mismatch: ' + path)
        except HTTPError as error:
            if path not in removed or error.code != 404:
                raise


# ┌ 변경 이력 (Change Log) ─────────────────────────────
# │ DATE             | AUTHOR | 수정내용
# │ 2026-12-23 14:07 | 아영   | 최종 명세 대조 및 제외 URL 결속
# └─────────────────────────────────────────────────────
def main():
    operation, = sys.argv[1:]
    require(operation in ('stage', 'public'), 'wrong operation')
    head = git('rev-parse', 'HEAD').decode().strip()
    record = json.loads(git('show', 'HEAD:release/static.json'))
    files, previous = source(head), source(BASE)
    target = approved(os.environ, record, head, files, previous)
    out = Path('static-output')
    out.mkdir()
    for path, data in target.items():
        dest = out / 'docs' / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open('xb') as stream:
            stream.write(data)
    if os.environ['MODE'] == 'restore':
        subprocess.run([sys.executable, str(Path('scripts/check_site.py').resolve()),
                        '--transition', 'system_rollback'], cwd=out, check=True)
    actual = {p.relative_to(out / 'docs').as_posix(): p.read_bytes()
              for p in (out / 'docs').rglob('*') if p.is_file()}
    require(actual == target, 'staging mismatch')
    if operation == 'public':
        verify_http(target, excluded(previous, target),
                    build_opener(NoRedirect()).open)
    print(operation, len(target), tree(target))


if __name__ == '__main__':
    main()
