"""닫힌 배포 제안의 태그 복원 및 EMR 자동 갱신과의 충돌 경계."""
import copy
import ast
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

try:
    import restore_closed_promotion as restoration
except ModuleNotFoundError:
    restoration = None

REPO = 'HappyGladDelightedJoy/bitcomputer-gitops'
BRANCH = 'automation/emr-prod-images'
PATH = 'envs/prod/values.yaml'
A, B, C = (letter * 40 for letter in 'abc')
P1, P2 = '1' * 32, '2' * 32
MARKER = 'EMR-Prod-Promotion: v1'
BODY = f'<!-- emr-prod-images:start -->\n<!-- EMR-Source: {B} -->\n<!-- EMR-Proposal: {P1} -->\n검토 기록\n<!-- emr-prod-images:end -->'
BASE = '''# 운영 설정과 주석
config:
  MYSQL_HOST: original-db
  unrelated_tag: sha-bbbbbbb
apps:
  spring-boot:
    image: { tag: "sha-aaaaaaa" }
  frontend:
    image: { tag: "sha-aaaaaaa" } # 프론트
  llm-gateway:
    image: { tag: "sha-aaaaaaa" }
  prescription-api:
    image: { tag: "sha-aaaaaaa" }
  certificate-api:
    image: { tag: "sha-aaaaaaa" }
  validation-agent:
    image: { tag: "sha-aaaaaaa" }
  xraygraph:
    image: { tag: "sha-aaaaaaa" }
  flask-radiology:
    image: { tag: "sha-aaaaaaa" }
seed:
  data:
    image: { tag: "sha-aaaaaaa" }
'''
PENDING = BASE.replace('sha-aaaaaaa', 'sha-bbbbbbb')


def fixture():
    pr = dict(number=7, state='closed', merged=False, merged_at=None,
              closed_at='2026-09-07T15:00:00Z', body=BODY,
              head={'ref': BRANCH, 'sha': 'h' * 40, 'repo': {'full_name': REPO}},
              base={'ref': 'main', 'repo': {'full_name': REPO}})
    event = dict(action='closed', number=7, repository={'full_name': REPO}, pull_request=copy.deepcopy(pr))
    return pr, event


class MemoryAPI:
    """외부 GitHub만 대체한다. 복원 판단과 커밋 구성은 실제 함수를 사용한다."""
    def __init__(self):
        self.pr, self.event = fixture()
        self.refs = {'main': 'm' * 40, BRANCH: 'h' * 40}
        self.values_by_sha = {'m' * 40: BASE, 'h' * 40: PENDING}
        self.head_message = f'update\n\n{MARKER}\nEMR-Source: {B}\nEMR-Proposal: {P1}'
        self.writes = []
        self.open_prs = []
        self.before_commit = None
        self.before_patch = None

    def ref(self, name):
        return self.refs.get(name)

    def values(self, sha):
        return self.values_by_sha[sha]

    def opened(self, branch=BRANCH):
        return copy.deepcopy(self.open_prs)

    def request(self, method, path, data=None):
        if method == 'GET' and path == 'pulls/7':
            return copy.deepcopy(self.pr)
        if method == 'GET' and path == 'git/commits/' + 'h' * 40:
            return {'message': self.head_message, 'tree': {'sha': 't' * 40}}
        self.writes.append((method, path, copy.deepcopy(data)))
        if (method, path) == ('POST', 'git/trees'):
            self.new_values = data['tree'][0]['content']
            return {'sha': 'u' * 40}
        if (method, path) == ('POST', 'git/commits'):
            if self.before_commit:
                self.before_commit()
            self.new_message = data['message']
            return {'sha': 'n' * 40}
        if method == 'PATCH' and path.startswith('git/refs/heads/'):
            branch = path.removeprefix('git/refs/heads/')
            if self.before_patch:
                self.before_patch()
            if self.refs[branch] != 'h' * 40:
                raise ValueError('non-fast-forward')
            self.refs[branch] = data['sha']
            return {}
        raise AssertionError(f'허용되지 않은 호출: {method} {path}')


class RestorationTests(unittest.TestCase):
    def test_run_specific_branch_is_restored_without_touching_legacy_branch(self):
        branch = BRANCH + '-34174347406'
        self.api.pr['head']['ref'] = branch
        self.api.event['pull_request']['head']['ref'] = branch
        self.api.refs[branch] = 'h' * 40
        self.assertEqual(self.restore(), 'restored')
        self.assertEqual(self.api.refs[BRANCH], 'h' * 40)
        self.assertEqual(self.api.refs[branch], 'n' * 40)

    def test_human_owned_pr_without_markers_is_preserved(self):
        self.api.pr['body'] = self.api.event['pull_request']['body'] = '사람이 인수한 제안'
        self.assertEqual(self.restore(), 'human-owned')
        self.assertEqual(self.api.writes, [])

    def test_human_head_commit_is_preserved(self):
        self.api.head_message = '수동 변경'
        self.assertEqual(self.restore(), 'human-owned')
        self.assertEqual(self.api.writes, [])
    def test_unregistered_service_image_tag_is_not_silently_ignored(self):
        values = BASE.replace('apps:\n', 'apps:\n  new-service:\n    image: { tag: "sha-aaaaaaa" }\n', 1)
        with self.assertRaisesRegex(ValueError, '등록'):
            restoration.restore_values(values, values)

    def setUp(self):
        self.assertIsNotNone(restoration, '닫힌 PR 태그 복원이 아직 구현되지 않았습니다.')
        self.api = MemoryAPI()

    def restore(self):
        return restoration.restore(self.api, self.api.event)

    def test_close_restores_nine_tags_only_and_keeps_rejection_identity(self):
        self.assertEqual(self.restore(), 'restored')
        self.assertEqual(self.api.new_values, BASE)
        self.assertEqual(self.api.refs['main'], 'm' * 40)
        self.assertIn(f'EMR-Source: {B}', self.api.new_message)
        self.assertIn(f'EMR-Proposal: {P1}', self.api.new_message)
        self.assertIn(MARKER, self.api.new_message.splitlines())
        self.assertEqual(self.api.pr['body'], BODY)
        tree, commit, patch = [data for _, _, data in self.api.writes]
        self.assertEqual(tree['base_tree'], 't' * 40)
        self.assertEqual([item['path'] for item in tree['tree']], [PATH])
        self.assertEqual(commit['parents'], ['h' * 40])
        self.assertIs(patch['force'], False)

    def test_latest_main_tags_are_used_but_branch_non_image_settings_are_preserved(self):
        self.api.values_by_sha['m' * 40] = BASE.replace('sha-aaaaaaa', 'sha-ccccccc').replace('original-db', 'new-main-db')
        self.assertEqual(self.restore(), 'restored')
        self.assertEqual(self.api.new_values, BASE.replace('sha-aaaaaaa', 'sha-ccccccc'))

    def test_already_restored_tags_make_retry_a_noop(self):
        self.api.values_by_sha['h' * 40] = BASE
        self.assertEqual(self.restore(), 'noop')
        self.assertEqual(self.api.writes, [])

    def test_merge_event_never_restores_tags(self):
        self.api.event['pull_request'].update(merged=True, merged_at='now')
        self.assertEqual(self.restore(), 'ignored')
        self.assertEqual(self.api.writes, [])

    def test_unrelated_branch_or_repository_or_base_is_ignored(self):
        for part, field, value in [('head', 'ref', 'feature/human'), ('base', 'ref', 'dev'),
                                   ('head', 'repo', {'full_name': 'outsider/fork'})]:
            with self.subTest(part=part, field=field):
                self.api = MemoryAPI()
                self.api.event['pull_request'][part][field] = value
                self.assertEqual(self.restore(), 'ignored')
                self.assertEqual(self.api.writes, [])

    def test_reopened_or_merged_pr_is_not_modified(self):
        for changes in ({'state': 'open'}, {'merged': True, 'merged_at': 'now'}):
            with self.subTest(changes=changes):
                self.api = MemoryAPI()
                self.api.pr.update(changes)
                self.assertEqual(self.restore(), 'ignored')
                self.assertEqual(self.api.writes, [])

    def test_old_close_event_does_not_touch_a_later_close(self):
        self.api.pr['closed_at'] = '2026-09-07T16:00:00Z'
        self.assertEqual(self.restore(), 'ignored')
        self.assertEqual(self.api.writes, [])

    def test_deleted_branch_is_not_recreated(self):
        del self.api.refs[BRANCH]
        self.assertEqual(self.restore(), 'branch-missing')
        self.assertEqual(self.api.writes, [])

    def test_new_proposal_on_reused_branch_is_not_restored(self):
        self.api.head_message = self.api.head_message.replace(P1, P2)
        self.assertEqual(self.restore(), 'new-proposal')
        self.assertEqual(self.api.writes, [])

    def test_new_open_pr_stops_old_cleanup(self):
        self.api.open_prs = [{'number': 8}]
        self.assertEqual(self.restore(), 'new-proposal')
        self.assertEqual(self.api.writes, [])

    def test_same_proposal_late_commit_preserves_latest_rejection_source(self):
        self.api.head_message = self.api.head_message.replace(B, C)
        self.assertEqual(self.restore(), 'restored')
        self.assertIn(f'EMR-Source: {C}', self.api.new_message)
        self.assertIn(f'EMR-Source: {B}', self.api.pr['body'])

    def test_concurrent_main_branch_or_pr_change_prevents_branch_write(self):
        for mutation in (lambda: self.api.refs.update(main='x' * 40),
                         lambda: self.api.refs.update({BRANCH: 'x' * 40}),
                         lambda: self.api.pr.update(state='open'),
                         lambda: self.api.pr.update(body=BODY + '\n검토 변경'),
                         lambda: self.api.open_prs.append({'number': 8})):
            with self.subTest(mutation=mutation):
                self.api = MemoryAPI()
                self.api.before_commit = mutation
                with self.assertRaises(ValueError):
                    self.restore()
                self.assertFalse(any(method == 'PATCH' for method, _, _ in self.api.writes))

    def test_last_moment_branch_advance_is_not_force_overwritten(self):
        self.api.before_patch = lambda: self.api.refs.update({BRANCH: 'x' * 40})
        with self.assertRaisesRegex(ValueError, 'non-fast-forward'):
            self.restore()
        self.assertEqual(self.api.refs[BRANCH], 'x' * 40)

    def test_dry_run_produces_no_writes(self):
        self.assertEqual(restoration.restore(self.api, self.api.event, dry_run=True), 'would-restore')
        self.assertEqual(self.api.writes, [])

    def test_real_prod_values_restore_without_changing_other_text(self):
        source = Path(__file__).parents[2].joinpath(PATH).read_text(encoding='utf-8')
        changed = re.sub(r'(tag: ")sha-[0-9a-f]{7}("\s*})',
                         lambda match: match[1] + ('sha-ccccccc' if 'sha-ccccccc' not in match[0] else 'sha-ddddddd') + match[2], source)
        self.assertNotEqual(source, changed)
        self.assertEqual(restoration.restore_values(changed, source), source)

    def test_invalid_yaml_or_shared_image_tags_stop_before_writes(self):
        bad_values = [PENDING + '\napps: {}\n', PENDING.replace('sha-bbbbbbb', 'latest'),
                      PENDING.replace('certificate-api:\n    image: { tag: "sha-bbbbbbb" }',
                                      'certificate-api:\n    image: { tag: "sha-ccccccc" }'),
                      PENDING + '\nfoo: &x [one]\nbar: *x\n']
        for text in bad_values:
            with self.subTest(text=text):
                self.api = MemoryAPI()
                self.api.values_by_sha['h' * 40] = text
                with self.assertRaises(ValueError):
                    self.restore()
                self.assertEqual(self.api.writes, [])


class BoundaryTests(unittest.TestCase):
    def test_chart_workflow_checks_image_inventory_without_a_second_full_suite(self):
        import yaml
        root = Path(__file__).parents[2]
        workflow = yaml.safe_load((root / '.github/workflows/chart.yml').read_text(encoding='utf-8'))
        steps = workflow['jobs']['lint']['steps']
        command = 'test_restore_closed_promotion.BoundaryTests.test_chart_defaults_and_prod_have_exactly_the_registered_fields'
        self.assertTrue(any(command in step.get('run', '') for step in steps))

    def test_chart_defaults_and_prod_have_exactly_the_registered_fields(self):
        root = Path(__file__).parents[2]
        chart = (root / 'charts/bitcomputer/values.yaml').read_text(encoding='utf-8')
        prod = (root / PATH).read_text(encoding='utf-8')
        self.assertEqual(set(restoration.tag_nodes(chart, strict=False)), set(restoration.tag_nodes(prod)))

    def test_http_client_cannot_write_main_create_pr_delete_or_force_push(self):
        self.assertIsNotNone(restoration)
        client = restoration.GitHub('test-token')
        with patch('urllib.request.urlopen') as send:
            for method, path, data in [
                ('PATCH', 'git/refs/heads/main', {'sha': A, 'force': False}),
                ('POST', 'pulls', {}), ('POST', 'git/refs', {}),
                ('DELETE', 'git/refs/heads/' + BRANCH, None),
                ('PATCH', 'git/refs/heads/' + BRANCH, {'sha': A, 'force': True}),
                ('POST', 'git/trees', {'tree': [{'path': 'README.md'}]})]:
                with self.subTest(method=method, path=path), self.assertRaises(ValueError):
                    client.request(method, path, data)
            send.assert_not_called()

    def test_cli_rejects_other_event_or_repo_before_network(self):
        script = Path(__file__).with_name('restore_closed_promotion.py')
        for event, repo in [('pull_request', REPO), ('push', REPO), ('pull_request_target', 'other/repo')]:
            env = dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_REPOSITORY=repo, GITHUB_TOKEN='must-not-leak')
            run = subprocess.run([sys.executable, '-B', str(script)], env=env, capture_output=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertNotIn(b'must-not-leak', run.stderr)

    def test_workflow_restores_only_same_repo_automation_pr_closed_without_merge(self):
        import yaml
        path = Path(__file__).parents[1] / 'workflows/restore-closed-promotion.yml'
        self.assertTrue(path.is_file(), 'Close 이벤트 workflow가 아직 없습니다.')
        workflow = yaml.safe_load(path.read_text(encoding='utf-8'))
        job = workflow['jobs']['restore']
        context = {'github.event_name': 'pull_request_target', 'github.event.action': 'closed',
                   'github.event.pull_request.merged': False, 'github.event.pull_request.head.ref': BRANCH,
                   'github.event.pull_request.head.repo.full_name': REPO,
                   'github.event.pull_request.base.ref': 'main', 'github.repository': REPO}
        cases = [(context, True)]
        for key, value in [('github.event_name', 'pull_request'), ('github.event_name', 'push'),
                           ('github.event.action', 'opened'), ('github.event.pull_request.merged', True),
                           ('github.event.pull_request.head.ref', 'feature/human'),
                           ('github.event.pull_request.head.repo.full_name', 'outsider/fork'),
                           ('github.event.pull_request.base.ref', 'dev')]:
            cases.append((dict(context, **{key: value}), False))
        def evaluate(node):
            if isinstance(node, ast.Constant):
                return node.value
            if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
                return all(evaluate(child) for child in node.values)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'startsWith':
                return evaluate(node.args[0]).startswith(evaluate(node.args[1]))
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq):
                return evaluate(node.left) == evaluate(node.comparators[0])
            raise AssertionError('검증되지 않은 workflow 조건식')
        for values, expected in cases:
            expr = ' '.join(job['if'].split()).replace('&&', 'and').replace('false', 'False')
            for key in sorted(values, key=len, reverse=True):
                expr = expr.replace(key, repr(values[key]))
            self.assertEqual(evaluate(ast.parse(expr, mode='eval').body), expected)
        checkout = job['steps'][0]
        self.assertEqual(checkout['with']['ref'], '${{ github.sha }}')
        self.assertIs(checkout['with']['persist-credentials'], False)
        self.assertEqual(job['permissions'], {'contents': 'write', 'pull-requests': 'read'})
        self.assertEqual(job['concurrency']['queue'], 'max')
        self.assertIs(job['concurrency']['cancel-in-progress'], False)


if __name__ == '__main__':
    unittest.main()
