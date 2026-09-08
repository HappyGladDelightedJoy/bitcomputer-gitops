#!/usr/bin/env python3
"""병합 없이 닫힌 EMR 배포 PR 브랜치의 이미지 태그만 최신 main 값으로 복원한다."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

REPO = 'HappyGladDelightedJoy/bitcomputer-gitops'
BRANCH = 'automation/emr-prod-images'
VALUES_PATH = 'envs/prod/values.yaml'
MARKER = 'EMR-Prod-Promotion: v1'
BODY_START = '<!-- emr-prod-images:start -->'
BODY_END = '<!-- emr-prod-images:end -->'
# EMR .github/ci/gitops_promote.py 의 v1 제안 형식과 같은 경로다.
PATHS = [
    ('apps', name, 'image', 'tag') for name in (
        'spring-boot', 'frontend', 'llm-gateway', 'prescription-api', 'certificate-api',
        'validation-agent', 'xraygraph', 'flask-radiology')
] + [('seed', 'data', 'image', 'tag')]


def ensure(condition, message):
    if not condition:
        raise ValueError(message)


def managed_branch(branch):
    return isinstance(branch, str) and re.fullmatch(re.escape(BRANCH) + r'(?:-[1-9][0-9]*)?', branch) is not None


def metadata(text):
    sources = re.findall(r'EMR-Source: ([0-9a-f]{40})(?:\s|$)', text)
    proposals = re.findall(r'EMR-Proposal: ([0-9a-f]{32})(?:\s|$)', text)
    ensure(len(sources) == len(proposals) == 1, '자동 배포 제안의 식별 기록을 확인할 수 없습니다.')
    return sources[0], proposals[0]


def tag_nodes(text, strict=True):
    import yaml
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    seen = set()
    image_paths = set()

    def check(node, path=()):
        ensure(id(node) not in seen, 'YAML alias는 자동 복원에서 지원하지 않습니다.')
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            keys = [key.value for key, _ in node.value]
            ensure(len(keys) == len(set(keys)) and '<<' not in keys, 'YAML 중복 키 또는 merge key가 있습니다.')
            for key, child in node.value:
                child_path = path + (key.value,)
                if key.value == 'image' and isinstance(child, yaml.MappingNode) and path[:1] in (('apps',), ('seed',)):
                    image_paths.add(child_path + ('tag',))
                check(child, child_path)
        elif isinstance(node, yaml.SequenceNode):
            for index, child in enumerate(node.value):
                check(child, path + (str(index),))

    check(root)
    ensure(image_paths == set(PATHS), '이미지 태그 등록 목록과 values가 다릅니다: '
           + ', '.join('.'.join(path) for path in sorted(image_paths ^ set(PATHS))))
    found = {}
    for path in PATHS:
        node = root
        for key in path:
            ensure(isinstance(node, yaml.MappingNode), f'values 구조 확인 필요: {".".join(path)}')
            node = {k.value: v for k, v in node.value}.get(key)
        ensure(isinstance(node, yaml.ScalarNode) and (not strict or re.fullmatch(r'sha-[0-9a-f]{7}', node.value)),
               f'이미지 태그 확인 필요: {".".join(path)}')
        found[path] = node
    ensure(found[('apps', 'prescription-api', 'image', 'tag')].value
           == found[('apps', 'certificate-api', 'image', 'tag')].value, '공유 이미지 태그가 다릅니다.')
    return found


def restore_values(branch_values, main_values):
    branch, main = tag_nodes(branch_values), tag_nodes(main_values)
    edits = [(node.start_mark.index, node.end_mark.index, json.dumps(main[path].value))
             for path, node in branch.items() if node.value != main[path].value]
    for start, end, tag in sorted(edits, reverse=True):
        branch_values = branch_values[:start] + tag + branch_values[end:]
    return branch_values


def target(pr):
    return (pr.get('state') == 'closed' and pr.get('merged') is False and not pr.get('merged_at')
            and managed_branch(pr.get('head', {}).get('ref'))
            and (pr.get('head', {}).get('repo') or {}).get('full_name') == REPO
            and pr.get('base', {}).get('ref') == 'main'
            and (pr.get('base', {}).get('repo') or {}).get('full_name') == REPO)


def restore(api, event, dry_run=False):
    original = event.get('pull_request', {})
    if event.get('action') != 'closed' or (event.get('repository') or {}).get('full_name') != REPO or not target(original):
        return 'ignored'
    number = event.get('number')
    branch = original['head']['ref']
    api.branch = branch
    ensure(type(number) is int and number > 0 and number == original.get('number'), '잘못된 PR 번호')
    pr = api.request('GET', f'pulls/{number}')
    if not target(pr) or pr.get('closed_at') != original.get('closed_at'):
        return 'ignored'
    for item in (original, pr):
        if BODY_START not in (item.get('body') or '') or BODY_END not in (item.get('body') or ''):
            return 'human-owned'
    _, proposal = metadata(pr['body'])
    if proposal != metadata(original['body'])[1] or api.opened(branch):
        return 'new-proposal'
    head = api.ref(branch)
    if not head:
        return 'branch-missing'
    commit = api.request('GET', f'git/commits/{head}')
    if MARKER not in commit['message'].splitlines():
        return 'human-owned'
    source, head_proposal = metadata(commit['message'])
    if head_proposal != proposal:
        return 'new-proposal'
    main = api.ref('main')
    ensure(main, 'GitOps main을 읽을 수 없습니다.')
    before = api.values(head)
    after = restore_values(before, api.values(main))

    def unchanged():
        current = api.request('GET', f'pulls/{number}')
        ensure(api.ref('main') == main and api.ref(branch) == head and not api.opened(branch)
               and target(current) and current.get('closed_at') == pr.get('closed_at')
               and current.get('body') == pr.get('body')
               and current['head']['sha'] == pr['head']['sha'],
               'PR 또는 브랜치가 변경되었습니다. 복원 작업을 다시 실행하세요.')

    unchanged()
    if before == after:
        return 'noop'
    if dry_run:
        return 'would-restore'
    tree = api.request('POST', 'git/trees', dict(base_tree=commit['tree']['sha'], tree=[
        dict(path=VALUES_PATH, mode='100644', type='blob', content=after)]))
    restored = api.request('POST', 'git/commits', dict(
        message=(f'chore(prod): restore rejected PR #{number} image tags\n\n{MARKER}'
                 f'\nEMR-Source: {source}\nEMR-Proposal: {proposal}\nEMR-Restored-From: {main}'),
        tree=tree['sha'], parents=[head],
        author=dict(name='github-actions[bot]', email='41898282+github-actions[bot]@users.noreply.github.com')))
    # main/PR 비교와 ref 갱신은 GitHub에서 원자적이지 않다. 재확인하고 fast-forward만 허용한다.
    unchanged()
    api.request('PATCH', f'git/refs/heads/{branch}', dict(sha=restored['sha'], force=False))
    current = api.request('GET', f'pulls/{number}')
    ensure(target(current) and current.get('closed_at') == pr.get('closed_at')
           and current.get('body') == pr.get('body') and not api.opened(branch),
           '복원 커밋 반영 중 PR 상태가 변경됐습니다. 현재 PR과 브랜치를 확인하세요.')
    return 'restored'


class GitHub:
    def __init__(self, token):
        ensure(bool(token), 'GitHub 토큰이 없습니다.')
        self.token = token
        self.branch = BRANCH

    def request(self, method, path, data=None, missing=False):
        if method != 'GET':
            ensure((method, path) in {('POST', 'git/trees'), ('POST', 'git/commits'),
                                      ('PATCH', f'git/refs/heads/{self.branch}')}
                   and managed_branch(self.branch), '허용되지 않은 GitHub 쓰기')
            if method == 'PATCH':
                ensure(data.get('force') is False, '강제 갱신은 허용하지 않습니다.')
            if path == 'git/trees':
                ensure([item['path'] for item in data['tree']] == [VALUES_PATH], '태그 파일만 수정할 수 있습니다.')
        request = urllib.request.Request(f'https://api.github.com/repos/{REPO}/{path}',
            data=None if data is None else json.dumps(data).encode('utf-8'), method=method,
            headers={'Authorization': f'Bearer {self.token}', 'Accept': 'application/vnd.github+json',
                     'Content-Type': 'application/json', 'X-GitHub-Api-Version': '2022-11-28'})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if missing and error.code == 404:
                return None
            raise ValueError(f'GitHub {method} {path.split("?")[0]} 실패 (HTTP {error.code}). '
                             '권한/동시 변경을 확인하고 실패한 작업을 다시 실행하세요.') from None

    def ref(self, branch):
        result = self.request('GET', f'git/ref/heads/{branch}', missing=True)
        return result['object']['sha'] if result else None

    def values(self, sha):
        data = self.request('GET', f'contents/{VALUES_PATH}?ref={sha}')
        ensure(data.get('type') == 'file' and data.get('encoding') == 'base64', 'prod values 파일 확인 실패')
        return base64.b64decode(data['content']).decode('utf-8')

    def opened(self, branch):
        query = urllib.parse.urlencode(dict(state='open', head=f'{REPO.split("/")[0]}:{branch}', base='main'))
        return self.request('GET', 'pulls?' + query)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    ensure(os.environ.get('GITHUB_REPOSITORY') == REPO
           and os.environ.get('GITHUB_EVENT_NAME') == 'pull_request_target', 'GitOps PR 종료 이벤트에서만 실행합니다.')
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8'))
    result = restore(GitHub(os.environ.get('GITHUB_TOKEN', '')), event, args.dry_run)
    print(result)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
            summary.write(f'\n미병합 PR 브랜치 태그 복원: {result}\n')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        print(f'::error::{error}', file=sys.stderr)
        sys.exit(1)
