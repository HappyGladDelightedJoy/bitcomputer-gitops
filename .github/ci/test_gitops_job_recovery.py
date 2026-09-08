"""빌드·배포를 다시 실행하지 않고 실패한 GitOps 잡만 복구한다."""
import copy
from datetime import datetime, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

try:
    import gitops_job_recovery as recovery
except ModuleNotFoundError:
    recovery = None

EMR = 'HappyGladDelightedJoy/bitcomputer-emr'
GITOPS = 'HappyGladDelightedJoy/bitcomputer-gitops'
NOW = datetime(2026, 9, 8, tzinfo=timezone.utc)


class FakeActions:
    def __init__(self, repo=EMR):
        self.profile = recovery.PROFILES[repo]
        self.repo = repo
        self.data = {}
        self.job_data = {}
        self.outcomes = {}
        self.posts = []
        self.clock = 0
        self.stuck = False

    def add(self, run_id, result='failure', gate='success', attempt=1, **changes):
        run = dict(id=run_id, run_number=run_id, run_attempt=attempt, status='completed', conclusion=result,
                   path=self.profile['path'], event=self.profile['event'], head_branch='main',
                   repository={'full_name': self.repo}, head_repository={'full_name': self.repo},
                   head_sha='a' * 40, created_at='2026-09-07T12:00:00Z')
        run.update(changes)
        self.data[run_id] = run
        job = dict(id=run_id * 100 + attempt, run_id=run_id, head_sha=run['head_sha'],
                   name=self.profile['job'], status='completed', conclusion=result, _attempt=attempt)
        self.job_data[run_id] = {self.profile['job']: job}
        if self.profile.get('gate'):
            self.job_data[run_id][self.profile['gate']] = dict(conclusion=gate)
        return run

    def run(self, run_id):
        return copy.deepcopy(self.data[run_id])

    def runs(self):
        return [self.run(run_id) for run_id in reversed(sorted(self.data))]

    def jobs(self, run):
        return copy.deepcopy(self.job_data[run['id']])

    def rerun(self, run, job):
        self.posts.append((run['id'], job['id']))
        if self.stuck:
            self.data[run['id']]['status'] = 'queued'
            return
        updated = self.data[run['id']]
        updated['run_attempt'] += 1
        result = self.outcomes.setdefault(run['id'], ['success']).pop(0)
        updated.update(status='completed', conclusion=result)
        self.job_data[run['id']][self.profile['job']].update(
            id=run['id'] * 100 + updated['run_attempt'], _attempt=updated['run_attempt'], conclusion=result)

    def sleep(self, seconds):
        self.clock += seconds


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(recovery, 'GitOps 잡 재처리가 아직 구현되지 않았습니다.')
        self.api = FakeActions()

    def recover(self, run_id=3, **kwargs):
        return recovery.recover(self.api, run_id, now=NOW, clock=lambda: self.api.clock,
                                sleep=self.api.sleep, **kwargs)

    def test_prior_failed_promotion_blocks_new_tags(self):
        self.api.add(1)
        self.api.add(3)
        with self.assertRaisesRegex(ValueError, '이전'):
            recovery.ensure_no_pending(self.api, 3)
        self.assertEqual(self.api.posts, [])

    def test_recover_older_promotion_before_current_run_without_rebuilding(self):
        self.api.add(1)
        self.api.add(2, result='success')
        self.api.add(3)
        self.assertEqual(self.recover(), 'recovered')
        self.assertEqual(self.api.posts, [(1, 101), (3, 301)])
        recovery.ensure_no_pending(self.api, 3)

    def test_failed_tests_never_authorize_promotion_retry(self):
        self.api.add(3, gate='failure')
        self.assertEqual(self.recover(), 'ignored')
        self.assertEqual(self.api.posts, [])

    def test_cancelled_or_skipped_jobs_are_not_automatically_restarted(self):
        for result in ('cancelled', 'skipped', 'success'):
            self.api = FakeActions()
            self.api.add(3, result=result)
            self.assertEqual(self.recover(), 'ignored')
            self.assertEqual(self.api.posts, [])

    def test_pr_foreign_repo_wrong_workflow_or_branch_cannot_be_retried(self):
        for changes in ({'event': 'pull_request'}, {'head_branch': 'feature/x'},
                        {'head_repository': {'full_name': 'outsider/fork'}},
                        {'path': '.github/workflows/another.yml'}):
            self.api = FakeActions()
            self.api.add(3, **changes)
            self.assertEqual(self.recover(), 'ignored')
            self.assertEqual(self.api.posts, [])

    def test_two_retries_then_success(self):
        self.api.add(3)
        self.api.outcomes[3] = ['failure', 'success']
        self.assertEqual(self.recover(), 'recovered')
        self.assertEqual(self.api.posts, [(3, 301), (3, 302)])

    def test_persistent_failure_has_a_bounded_retry_count(self):
        self.api.add(3)
        self.api.outcomes[3] = ['failure', 'failure']
        with self.assertRaisesRegex(ValueError, '재시도'):
            self.recover()
        self.assertEqual(len(self.api.posts), 2)

    def test_unresolved_older_run_prevents_retry_of_newer_promotion(self):
        self.api.add(1)
        self.api.add(3)
        self.api.outcomes[1] = ['failure', 'failure']
        with self.assertRaises(ValueError):
            self.recover()
        self.assertEqual([run for run, _ in self.api.posts], [1, 1])

    def test_timed_out_promotion_can_be_retried(self):
        self.api.add(3, result='timed_out')
        self.assertEqual(self.recover(), 'recovered')

    def test_expired_run_is_not_silently_skipped(self):
        self.api.add(1, created_at='2026-07-01T00:00:00Z')
        self.api.add(3)
        with self.assertRaisesRegex(ValueError, '30일'):
            self.recover()
        self.assertEqual(self.api.posts, [])

    def test_github_attempt_limit_is_not_silently_skipped(self):
        self.api.add(3, attempt=50)
        with self.assertRaisesRegex(ValueError, '50'):
            self.recover()
        self.assertEqual(self.api.posts, [])

    def test_retry_from_old_job_attempt_requires_manual_attention(self):
        self.api.add(3, attempt=2)
        self.api.job_data[3][self.api.profile['job']]['_attempt'] = 1
        with self.assertRaisesRegex(ValueError, '최신'):
            self.recover()
        self.assertEqual(self.api.posts, [])

    def test_wait_is_bounded_and_does_not_post_duplicate_retry_requests(self):
        self.api.add(3)
        self.api.stuck = True
        with self.assertRaisesRegex(ValueError, '대기'):
            self.recover(timeout=60)
        self.assertEqual(len(self.api.posts), 1)

    def test_late_completion_event_does_not_retry_already_successful_run(self):
        self.api.add(3, result='success')
        self.assertEqual(self.recover(), 'ignored')

    def test_restore_failure_uses_only_restore_job(self):
        self.api = FakeActions(GITOPS)
        self.api.add(3)
        self.assertEqual(self.recover(), 'recovered')
        self.assertEqual(self.api.posts, [(3, 301)])

    def test_retried_completion_events_do_not_start_another_retry_worker(self):
        for attempt in (2, 3, 4):
            self.assertFalse(recovery.initial_failure_event(dict(run_attempt=attempt, conclusion='failure')))
        self.assertTrue(recovery.initial_failure_event(dict(run_attempt=1, conclusion='failure')))
        self.assertFalse(recovery.initial_failure_event(dict(run_attempt=1, conclusion='success')))


class ActionsBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.api = recovery.Actions(EMR, 'test-only')
        self.fake = FakeActions()
        self.run = self.fake.add(3, attempt=2)

    def test_partial_retry_reads_gate_from_previous_attempt(self):
        target = self.fake.jobs(self.run)[self.api.profile['job']]
        gate = dict(name='ci-gate', conclusion='success')
        with patch.object(self.api, 'pages', side_effect=[[target], [gate]]) as pages:
            jobs = self.api.jobs(self.run)
        self.assertEqual(jobs['ci-gate']['_attempt'], 1)
        self.assertEqual(jobs[self.api.profile['job']]['_attempt'], 2)
        self.assertIn('/attempts/1/jobs', pages.call_args_list[-1].args[0])

    def test_newer_failed_gate_cannot_reuse_older_success(self):
        target = self.fake.jobs(self.run)[self.api.profile['job']]
        with patch.object(self.api, 'pages', return_value=[target, dict(name='ci-gate', conclusion='failure')]):
            self.assertIsNone(recovery.eligible_job(self.api, self.run))

    def test_pagination_includes_all_pages(self):
        with patch.object(self.api, 'request', side_effect=[
                dict(total_count=101, jobs=list(range(100))), dict(total_count=101, jobs=[100])]):
            self.assertEqual(self.api.pages('actions/runs/3/jobs', 'jobs'), list(range(101)))

    def test_incomplete_or_over_limit_inventory_fails(self):
        for payload in (dict(total_count=1001, jobs=[]), dict(total_count=1, jobs=[])):
            with patch.object(self.api, 'request', return_value=payload), self.assertRaises(ValueError):
                self.api.pages('actions/runs/3/jobs', 'jobs')

    def test_successful_history_does_not_consume_failure_inventory_limit(self):
        with patch.object(self.api, 'pages', return_value=[]) as pages:
            self.api.runs()
        paths = [call.args[0] for call in pages.call_args_list]
        self.assertTrue(all('status=' in path for path in paths))
        self.assertTrue(any('status=failure' in path for path in paths))
        self.assertTrue(any('status=in_progress' in path for path in paths))

    def test_changed_run_or_job_prevents_post(self):
        job = self.fake.jobs(self.run)[self.api.profile['job']]
        for field, value in (('status', 'in_progress'), ('run_attempt', 3)):
            changed = dict(self.run, **{field: value})
            with patch.object(self.api, 'run', return_value=changed), \
                    patch.object(self.api, 'jobs', return_value=self.fake.jobs(self.run)), \
                    patch.object(self.api, 'request') as request, self.assertRaises(ValueError):
                self.api.rerun(self.run, job)
            request.assert_not_called()

    def test_different_run_or_commit_job_is_rejected(self):
        for field, value in (('run_id', 99), ('head_sha', 'b' * 40)):
            jobs = self.fake.jobs(self.run)
            jobs[self.api.profile['job']][field] = value
            with patch.object(self.api, 'jobs', return_value=jobs), self.assertRaises(ValueError):
                recovery.eligible_job(self.api, self.run)

    def test_only_failed_job_endpoint_is_written(self):
        job = self.fake.jobs(self.run)[self.api.profile['job']]
        with patch.object(self.api, 'run', return_value=self.run), \
                patch.object(self.api, 'jobs', return_value=self.fake.jobs(self.run)), \
                patch.object(self.api, 'request') as request:
            self.api.rerun(self.run, job)
        request.assert_called_once_with('POST', 'actions/jobs/302/rerun')
        for method, path in [('POST', 'actions/runs/3/rerun'), ('PATCH', 'git/refs/heads/main'), ('POST', 'pulls')]:
            with self.assertRaises(ValueError):
                self.api.request(method, path)


class WorkflowBoundaryTests(unittest.TestCase):
    def setUp(self):
        import yaml
        self.root = Path(__file__).parents[1]
        self.worker = yaml.safe_load((self.root / 'workflows/gitops-job-recovery.yml').read_text(encoding='utf-8'))
        self.repo = EMR if (self.root / 'ci/gitops_promote.py').exists() else GITOPS
        self.profile = recovery.PROFILES[self.repo]
        self.original = yaml.safe_load((self.root.parent / self.profile['path']).read_text(encoding='utf-8'))

    def test_retry_target_has_no_downstream_jobs_to_rebuild_or_deploy(self):
        target = next(key for key, job in self.original['jobs'].items() if job.get('name') == self.profile['job'])
        for job in self.original['jobs'].values():
            needs = job.get('needs', [])
            self.assertNotIn(target, [needs] if isinstance(needs, str) else needs)

    def test_worker_uses_trusted_main_and_only_actions_write(self):
        trigger = self.worker[True]['workflow_run']  # PyYAML YAML 1.1 treats `on` as true.
        self.assertEqual(trigger['workflows'], [self.original['name']])
        self.assertEqual(trigger['types'], ['completed'])
        job = self.worker['jobs']['recover']
        self.assertEqual(job['permissions'], {'contents': 'read', 'actions': 'write'})
        self.assertEqual(job['steps'][0]['with'], {'ref': '${{ github.sha }}', 'persist-credentials': False})
        self.assertIn('github.event.workflow_run.run_attempt == 1', job['if'])
        self.assertNotIn('secrets.', str(job))
        self.assertIn('gitops_job_recovery.py recover', job['steps'][-1]['run'])
        self.assertEqual(self.worker['concurrency']['queue'], 'max')
        self.assertIs(self.worker['concurrency']['cancel-in-progress'], False)

    def test_worker_has_no_shared_lock_with_original_jobs(self):
        group = self.worker['concurrency']['group']
        self.assertNotEqual(group, self.original.get('concurrency', {}).get('group'))
        for job in self.original['jobs'].values():
            self.assertNotEqual(group, job.get('concurrency', {}).get('group'))

    def test_guard_precedes_gitops_or_aws_access_when_promoting(self):
        if self.repo != EMR:
            self.skipTest('EMR 전용 선행 제안 확인')
        job = self.original['jobs']['gitops-pr']
        guard = next(i for i, step in enumerate(job['steps']) if 'gitops_job_recovery.py guard' in step.get('run', ''))
        for i, step in enumerate(job['steps']):
            if 'aws-actions/' in step.get('uses', '') or 'GITOPS_TOKEN' in step.get('env', {}):
                self.assertLess(guard, i)
        self.assertEqual(job['permissions']['actions'], 'read')


if __name__ == '__main__':
    unittest.main()
