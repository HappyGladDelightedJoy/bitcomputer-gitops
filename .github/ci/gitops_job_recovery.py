#!/usr/bin/env python3
"""성공한 검증·게시 기록은 재사용하고 실패한 GitOps 잡만 제한적으로 재실행한다."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PROFILES = {
    'HappyGladDelightedJoy/bitcomputer-emr': {
        'path': '.github/workflows/ci.yml', 'event': 'push', 'branch': 'main',
        'job': 'GitOps 배포 PR 생성·갱신', 'gate': 'ci-gate'},
    'HappyGladDelightedJoy/bitcomputer-gitops': {
        'path': '.github/workflows/restore-closed-promotion.yml', 'event': 'pull_request_target',
        'job': '거절한 PR 브랜치 태그 복원'},
}
RETRYABLE = {'failure', 'timed_out'}


def initial_failure_event(run):
    # 재실행 완료 이벤트가 다시 전달되어도 재처리 workflow를 연쇄 실행하지 않는다.
    return run.get('run_attempt') == 1 and run.get('conclusion') in RETRYABLE


def ensure(condition, message):
    if not condition:
        raise ValueError(message)


def trusted(api, run):
    return (run.get('path') == api.profile['path'] and run.get('event') == api.profile['event']
            and (run.get('repository') or {}).get('full_name') == api.repo
            and (run.get('head_repository') or {}).get('full_name') == api.repo
            and (not api.profile.get('branch') or run.get('head_branch') == api.profile['branch']))


def eligible_job(api, run):
    if not trusted(api, run) or run.get('conclusion') == 'cancelled':
        return None
    jobs = api.jobs(run)
    if api.profile.get('gate') and jobs.get(api.profile['gate'], {}).get('conclusion') != 'success':
        return None
    job = jobs.get(api.profile['job'])
    if not job:
        return None
    active = job.get('status') != 'completed' and run.get('status') != 'completed'
    if not active and job.get('conclusion') not in RETRYABLE:
        return None
    ensure(job.get('run_id') == run['id'] and job.get('head_sha') == run['head_sha'], 'GitOps 잡의 실행/커밋이 다릅니다.')
    return job


def pending_before(api, current):
    pending = []
    for run in api.runs():
        if (run['run_number'] < current['run_number'] and trusted(api, run)
                and run.get('conclusion') != 'success' and eligible_job(api, run)):
            pending.append(run)
    return sorted(pending, key=lambda item: item['run_number'])


def ensure_no_pending(api, current_id):
    current = api.run(current_id)
    ensure(trusted(api, current) and api.profile.get('gate'), 'EMR main CI에서만 선행 제안을 확인합니다.')
    pending = pending_before(api, current)
    ensure(not pending, '이전 GitOps 제안이 미처리 상태입니다. 재처리 workflow가 선행 작업을 복구한 뒤 이 잡을 재실행합니다: '
           + ', '.join(str(run['id']) for run in pending))


def recover(api, target_id, max_retries=2, now=None, clock=time.monotonic, sleep=time.sleep, timeout=1200):
    now = now or datetime.now(timezone.utc)
    deadline = clock() + timeout
    target = api.run(target_id)
    if not eligible_job(api, target):
        return 'ignored'

    def wait_until_done(run_id, previous_attempt=None):
        while True:
            run = api.run(run_id)
            if (run['status'] == 'completed'
                    and (previous_attempt is None or run['run_attempt'] > previous_attempt)):
                return run
            ensure(clock() < deadline, f'GitOps 재처리 대기 시간 초과: {run_id}. 현재 실행 상태를 확인하세요.')
            sleep(min(30, max(1, deadline - clock())))

    def repair(run_id):
        for count in range(max_retries + 1):
            run = wait_until_done(run_id)
            job = eligible_job(api, run)
            if not job:
                return
            ensure(count < max_retries, f'GitOps 잡 재시도 {max_retries}회 소진: {run_id}. 후속 제안은 보류됩니다.')
            created = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))
            ensure((now - created).total_seconds() < 30 * 86400, f'30일 재실행/게시 기록 보관 기한 초과: {run_id}')
            ensure(run['run_attempt'] < 50, f'GitHub 재실행 50회 한도: {run_id}')
            ensure(job['_attempt'] == run['run_attempt'], f'최신 시도에 GitOps 잡이 없습니다: {run_id}. 수동 확인이 필요합니다.')
            ensure(clock() < deadline, f'GitOps 재처리 대기 시간 초과: {run_id}')
            # API는 잡과 그 downstream만 재실행한다. 이 대상 잡에는 downstream이 없다.
            api.rerun(run, job)
            print(f'GitOps 잡 재실행 요청: run={run_id}, job={job["id"]}')
            wait_until_done(run_id, run['run_attempt'])

    if api.profile.get('gate'):
        for prior in pending_before(api, target):
            repair(prior['id'])
    repair(target_id)
    return 'recovered'


class Actions:
    def __init__(self, repo, token):
        ensure(repo in PROFILES and bool(token), '지원하는 저장소와 GitHub 토큰이 필요합니다.')
        self.repo, self.token, self.profile = repo, token, PROFILES[repo]

    def request(self, method, path):
        ensure(method == 'GET' or (method == 'POST' and re.fullmatch(r'actions/jobs/[1-9][0-9]*/rerun', path)),
               'GitOps 잡 재실행 외 쓰기는 허용하지 않습니다.')
        request = urllib.request.Request(f'https://api.github.com/repos/{self.repo}/{path}', method=method,
            headers={'Authorization': f'Bearer {self.token}', 'Accept': 'application/vnd.github+json',
                     'X-GitHub-Api-Version': '2022-11-28'})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as error:
            raise ValueError(f'GitHub Actions {method} 요청 실패 (HTTP {error.code}). 권한/실행 상태를 확인하세요.') from None

    def run(self, run_id):
        ensure(type(run_id) is int and run_id > 0, '잘못된 workflow 실행 ID')
        return self.request('GET', f'actions/runs/{run_id}')

    def pages(self, path, key):
        items = []
        for page in range(1, 11):
            data = self.request('GET', path + ('&' if '?' in path else '?') + f'per_page=100&page={page}')
            ensure(data['total_count'] <= 1000, 'GitHub 조회 1000개 한도를 넘었습니다. 누락 방지를 위해 재처리를 중단합니다.')
            items.extend(data[key])
            if len(items) >= data['total_count']:
                return items
            ensure(bool(data[key]), 'GitHub 페이지 조회 결과가 불완전합니다.')
        raise ValueError('GitHub 전체 실행 목록을 확인하지 못했습니다.')

    def runs(self):
        workflow = urllib.parse.quote(self.profile['path'].rsplit('/', 1)[1], safe='')
        query = urllib.parse.urlencode({'event': self.profile['event'], **(
            {'branch': self.profile['branch']} if self.profile.get('branch') else {})})
        found = {}
        # 성공한 과거 실행은 제외한다. 진행 중인 재시도도 선행 제안으로 보존한다.
        for status in ('failure', 'timed_out', 'in_progress', 'queued', 'waiting', 'pending', 'requested'):
            for run in self.pages(f'actions/workflows/{workflow}/runs?{query}&status={status}', 'workflow_runs'):
                found[run['id']] = run
        return list(found.values())

    def jobs(self, run):
        # failed-job 재실행에는 성공한 ci-gate가 다시 실행되지 않는다. 이전 시도의 최신 결과도 읽는다.
        wanted = {self.profile['job']} | ({self.profile['gate']} if self.profile.get('gate') else set())
        found = {}
        ensure(1 <= run['run_attempt'] <= 50, 'workflow 시도 번호를 확인할 수 없습니다.')
        for attempt in range(run['run_attempt'], 0, -1):
            jobs = self.pages(f'actions/runs/{run["id"]}/attempts/{attempt}/jobs', 'jobs')
            for name in wanted - found.keys():
                matches = [job for job in jobs if job['name'] == name]
                ensure(len(matches) <= 1, 'GitOps 잡 이름이 중복됐습니다.')
                if matches:
                    found[name] = dict(matches[0], _attempt=attempt)
            if found.keys() == wanted:
                break
        return found

    def rerun(self, run, job):
        latest = self.run(run['id'])
        current_job = eligible_job(self, latest)
        ensure(latest['status'] == 'completed' and latest['run_attempt'] == run['run_attempt']
               and current_job and current_job['id'] == job['id'] and current_job['_attempt'] == latest['run_attempt'],
               '재실행 직전 GitOps 잡 상태가 바뀌었습니다.')
        return self.request('POST', f'actions/jobs/{job["id"]}/rerun')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['guard', 'recover'])
    args = parser.parse_args()
    repo = os.environ.get('GITHUB_REPOSITORY')
    event_name = os.environ.get('GITHUB_EVENT_NAME')
    if args.operation == 'guard':
        ensure(repo == 'HappyGladDelightedJoy/bitcomputer-emr' and event_name == 'push'
               and os.environ.get('GITHUB_REF') == 'refs/heads/main', 'EMR main push에서만 선행 제안을 확인합니다.')
        api = Actions(repo, os.environ.get('GITHUB_TOKEN', ''))
        ensure_no_pending(api, int(os.environ['GITHUB_RUN_ID']))
        return
    ensure(repo in PROFILES and event_name == 'workflow_run' and os.environ.get('GITHUB_REF') == 'refs/heads/main',
           '기본 브랜치의 workflow 완료 이벤트에서만 재처리합니다.')
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8'))
    ensure(event.get('action') == 'completed' and (event.get('repository') or {}).get('full_name') == repo,
           '다른 저장소 또는 완료되지 않은 실행입니다.')
    if not initial_failure_event(event['workflow_run']):
        print('재실행 완료 또는 실패하지 않은 이벤트: 추가 재처리 생략')
        return
    result = recover(Actions(repo, os.environ.get('GITHUB_TOKEN', '')), event['workflow_run']['id'])
    print(result)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
            summary.write(f'\nGitOps 잡 재처리: {result}\n')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        print(f'::error::{error}', file=sys.stderr)
        sys.exit(1)
