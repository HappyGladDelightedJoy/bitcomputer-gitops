#!/usr/bin/env python3
"""Stage pinned charts, then publish immutable OCI artifacts with read-back verification."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.request


class PublishError(ValueError):
    pass


def require(value, message):
    if not value:
        raise PublishError(message)


def run(command, *, input=None):
    result = subprocess.run(command, input=input, capture_output=True, text=True, encoding='utf-8', check=False, timeout=1800)
    require(result.returncode == 0, f'{command[0]} 작업 실패: {result.stderr[:1000]}')
    return result.stdout.strip()


def image_plan(manifest, registry):
    require(re.fullmatch(r'[a-z0-9-]+-docker\.pkg\.dev/[a-z][a-z0-9-]+/[a-z][a-z0-9-]+', registry), 'AR mirror 주소 형식 오류')
    result = []
    for image in manifest['images']:
        require(re.fullmatch(r'[a-z0-9-]+', image['name']), '이미지 이름 오류')
        require(re.fullmatch(r'[A-Za-z0-9_.-]+', image['tag']) and image['tag'] != 'latest', '고정 버전 태그가 필요합니다')
        require(re.fullmatch(r'[a-z0-9.-]+/[a-z0-9/_-]+@sha256:[0-9a-f]{64}', image['source']), 'digest로 고정한 원본만 허용합니다')
        result.append((image['source'], f"{registry}/{image['name']}:{image['tag']}", image['source'].split('@')[1]))
    require(len({target for _, target, _ in result}) == len(result), '중복 대상 태그')
    return result


def check_existing_digest(existing, expected):
    require(existing is None or existing == expected, 'IMMUTABLE 태그의 내용이 다릅니다. 새 버전으로 게시하세요')
    return 'reuse' if existing else 'publish'


def chart_fingerprint(path):
    with tarfile.open(path, 'r:gz') as archive:
        files = {}
        for member in archive.getmembers():
            if member.isdir():
                continue
            require(member.isfile() and '..' not in Path(member.name).parts and not member.name.startswith('/'), '차트에 일반 파일 외 항목이 있습니다')
            require(member.name not in files, '차트에 중복 경로가 있습니다')
            files[member.name] = hashlib.sha256(archive.extractfile(member).read()).hexdigest()
    require(bool(files), '빈 차트 archive')
    return files


def digest_or_missing(reference):
    result = subprocess.run(['crane', 'digest', reference], capture_output=True, text=True, check=False, timeout=120)
    if result.returncode == 0:
        require(re.fullmatch(r'sha256:[0-9a-f]{64}', result.stdout.strip()), '잘못된 registry digest')
        return result.stdout.strip()
    require('MANIFEST_UNKNOWN' in result.stderr or 'NAME_UNKNOWN' in result.stderr or '404 Not Found' in result.stderr,
            '레지스트리 조회 실패: 없는 태그와 인증·네트워크 오류를 구분해야 합니다: ' + result.stderr[:700])
    return None


def prepare(manifest, output, root):
    output.mkdir(parents=True, exist_ok=True)
    for chart in manifest['charts']:
        require(chart['url'].startswith('https://github.com/'), '공식 HTTPS 차트 주소가 필요합니다')
        path = output / f"{chart['name']}-{chart['version']}.tgz"
        if not path.exists():
            with urllib.request.urlopen(chart['url'], timeout=60) as response:
                path.write_bytes(response.read())
        require(hashlib.sha256(path.read_bytes()).hexdigest() == chart['sha256'], f'{path.name} checksum 불일치')
    run(['helm', 'package', str(root / 'charts/emr-gcp-dr'), '--destination', str(output)])


def publish(manifest, output, registry, mirror):
    records = {'images': [], 'charts': []}
    for source, target, expected in image_plan(manifest, mirror):
        mode = check_existing_digest(digest_or_missing(target), expected)
        if mode == 'publish':
            run(['crane', 'copy', source, target])
        require(digest_or_missing(target) == expected, '복사 후 이미지 digest 불일치')
        records['images'].append({'ref': target.rsplit(':', 1)[0] + '@' + expected, 'result': mode})
    for archive in sorted(output.glob('*.tgz')):
        metadata = run(['helm', 'show', 'chart', str(archive)])
        name = re.search(r'^name: (\S+)$', metadata, re.M).group(1)
        version = re.search(r'^version: [\'"]?([^\'"\s]+)', metadata, re.M).group(1)
        reference = f'{registry}/{name}:{version}'
        existing = digest_or_missing(reference)
        if existing:
            with tempfile.TemporaryDirectory() as temporary:
                run(['helm', 'pull', f'oci://{registry}/{name}', '--version', version, '--destination', temporary])
                require(chart_fingerprint(Path(temporary) / archive.name) == chart_fingerprint(archive),
                        f'{name} {version} 내용 변경. Chart.yaml version을 올리세요')
        else:
            run(['helm', 'push', str(archive), f'oci://{registry}'])
        records['charts'].append({'ref': reference, 'digest': digest_or_missing(reference), 'result': 'reuse' if existing else 'publish'})
    (output / 'published.json').write_text(json.dumps(records, indent=2) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['prepare', 'publish'])
    parser.add_argument('--output', required=True)
    parser.add_argument('--registry')
    parser.add_argument('--mirror')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    manifest = json.loads((root / 'gcp/artifacts.json').read_text(encoding='utf-8'))
    try:
        prepare(manifest, Path(args.output), root)
        if args.operation == 'publish':
            image_plan(manifest, args.mirror or '')
            require(re.fullmatch(r'[a-z0-9-]+-docker\.pkg\.dev/[a-z][a-z0-9-]+/[a-z][a-z0-9-]+', args.registry or ''), 'AR chart 주소 필요')
            token = run(['gcloud', 'auth', 'print-access-token'])
            run(['helm', 'registry', 'login', args.registry.split('/')[0], '-u', 'oauth2accesstoken', '--password-stdin'], input=token)
            publish(manifest, Path(args.output), args.registry, args.mirror)
        print('완료: chart 검증/게시 결과는 출력 디렉터리에 기록됩니다. 클러스터·DNS는 변경하지 않습니다.')
        return 0
    except (PublishError, OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f'중단: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
