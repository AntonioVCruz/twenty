from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import run


def valid_audit():
    return {'run': 'exact-run', 'state': 'Finished', 'target': run.TARGET,
            'branch': {'name': 'twenty-ci-123', 'commit': 'a' * 40}, 'junit_exact': True,
            'cases': [{'uuid': run.POLICY['stable_ids'].get(name, 'id-' + str(index)), 'name': name,
                       'status': 'Passed', 'flows': [{'uuid': 'flow-' + str(index), 'status': 'Passed',
                                                   'steps': 2, 'statuses': ['NotChanged'], 'warnings': False}]}
                      for index, name in enumerate(run.POLICY['cases'])]}


class EvidenceChecks(unittest.TestCase):
    def test_bounded_diagnostics_preserve_real_failure_and_redact(self):
        text = 'fatal startup secret-value postgres://user:password@db/app Bearer private-token https://example.invalid/file?signature=private\n'
        text += '\n'.join('build/assets/ErrorState.js gzip: 123' for _ in range(100))
        text += '\nFixture seed did not produce the expected workspace\n'
        result = run.diagnostic_tail(text, ['secret-value'])
        self.assertIn('fatal startup', result)
        self.assertIn('Fixture seed did not produce', result)
        self.assertNotIn('secret-value', result)
        self.assertNotIn('password', result)
        self.assertNotIn('private-token', result)
        self.assertNotIn('signature=private', result)
        self.assertLessEqual(len(result.splitlines()), 40)

    def test_actual_cleanup_logs_no_run_after_skipped_runner(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = dict(os.environ, RUNNER_TEMP=directory, GITHUB_RUN_ID='123',
                               TWENTY_E2E_JOB_ID='123-1', TWENTY_E2E_STATE_ROOT=str(Path(directory) / 'state'),
                               GITHUB_REPOSITORY='owner/repo')
            result = subprocess.run([sys.executable, str(run.HERE / 'cleanup.py')], env=environment, capture_output=True)
            self.assertEqual(result.returncode, 0)
            self.assertIn(b'No identified testRigor run', result.stdout)
            self.assertIn(b'/actions/runs/123', result.stdout)

    def test_actual_remote_audit_reads_warning_values(self):
        class FixtureApi:
            warning = None

            def request(self, route, raw=False):
                if route.endswith('/exact-run'):
                    return {'id': 'exact-run', 'applicationId': run.POLICY['suite'], 'status': 'Finished',
                            'url': run.TARGET, 'branch': {'name': 'twenty-ci-123', 'commit': 'a' * 40}}
                if raw:
                    return b'exact-report'
                return [{'status': 'NotChanged', 'warnings': self.warning, 'errors': None}]

            def page(self, route):
                return [{'testCaseUuid': 'case', 'description': run.POLICY['cases'][0], 'status': 'Passed',
                         'executions': [{'uuid': 'flow', 'status': 'Passed'}]}]

        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / 'report.xml'
            report.write_bytes(b'exact-report')
            api = FixtureApi()
            self.assertFalse(run.audit_run(api, 'exact-run', report)['cases'][0]['flows'][0]['warnings'])
            api.warning = ['Previous click retry warning']
            self.assertTrue(run.audit_run(api, 'exact-run', report)['cases'][0]['flows'][0]['warnings'])

    def test_exact_evidence_and_negative_fixtures(self):
        run.verify_audit(valid_audit(), 'exact-run', 'twenty-ci-123', 'a' * 40)
        changes = [lambda value: value.update(run='wrong-run'),
                   lambda value: value.update(state='Failed'),
                   lambda value: value.update(target='https://wrong.invalid'),
                   lambda value: value.update(junit_exact=False),
                   lambda value: value['branch'].update(commit='b' * 40),
                   lambda value: value['cases'].pop(),
                   lambda value: value['cases'].append(deepcopy(value['cases'][0])),
                   lambda value: value['cases'][0].update(name='wrong-case'),
                   lambda value: value['cases'][0].update(uuid=''),
                   lambda value: value['cases'][0].update(status='Failed'),
                   lambda value: value['cases'][0]['flows'].append(deepcopy(value['cases'][0]['flows'][0])),
                   lambda value: value['cases'][0]['flows'][0].update(warnings=True),
                   lambda value: value['cases'][0]['flows'][0].update(steps=0),
                   lambda value: value['cases'][0]['flows'][0].update(statuses=['Unknown'])]
        for change in changes:
            value = valid_audit()
            change(value)
            with self.subTest(change=changes.index(change)), self.assertRaises(run.VerificationError):
                run.verify_audit(value, 'exact-run', 'twenty-ci-123', 'a' * 40)

    def test_actual_gate_entrypoint(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'output'
            environment = dict(os.environ, GITHUB_OUTPUT=str(output), GITHUB_EVENT_NAME='workflow_dispatch',
                               GITHUB_REF='refs/heads/main', GITHUB_RUN_ATTEMPT='1')
            environment.pop('TESTRIGOR_API_KEY', None)
            environment.pop('TESTRIGOR_SUITE_ID', None)
            result = subprocess.run([sys.executable, str(run.HERE / 'run.py'), 'gate'],
                                    env=environment, capture_output=True)
            self.assertEqual(result.returncode, 0)
            self.assertIn('ready=false', output.read_text())
            environment.update(TESTRIGOR_API_KEY='offline-secret', TESTRIGOR_SUITE_ID=run.POLICY['suite'])
            for key, value in [('GITHUB_REF', 'refs/heads/untrusted'), ('GITHUB_EVENT_NAME', 'pull_request'),
                               ('GITHUB_RUN_ATTEMPT', '2')]:
                self.assertFalse(run.readiness(dict(environment, **{key: value})))
            self.assertTrue(run.readiness(environment))
            environment['TESTRIGOR_SUITE_ID'] = 'wrong-suite'
            result = subprocess.run([sys.executable, str(run.HERE / 'run.py'), 'gate'],
                                    env=environment, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(b'offline-secret', result.stdout + result.stderr)

    def test_candidate_drift_rejected_before_cli_or_network(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(run, 'SUITE_FILES', Path(directory)):
            with self.assertRaises(run.VerificationError):
                run.candidate()

    def test_fresh_junit_and_negative_fixtures(self):
        clean = '<testsuite tests="5" failures="0" errors="0" skipped="0">' + '<testcase/>' * 5 + '</testsuite>'
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / 'junit.xml'
            report.write_text(clean)
            run.junit(report, 0)
            for data in [clean.replace('failures="0"', 'failures="1"'),
                         clean.replace('<testcase/>', '<testcase><failure/></testcase>', 1),
                         clean.replace('<testcase/>', '<testcase><skipped/></testcase>', 1),
                         clean.replace('<testcase/>', '<testcase><rerunFailure/></testcase>', 1),
                         clean.replace('<testcase/>', '', 1), '<!DOCTYPE example>' + clean]:
                report.write_text(data)
                with self.assertRaises(run.VerificationError):
                    run.junit(report, 0)
            report.write_text(clean)
            with self.assertRaises(run.VerificationError):
                run.junit(report, time.time_ns() + 1_000_000_000)

    def test_links_and_cleanup(self):
        link = 'https://app.testrigor.com/suites/' + run.POLICY['suite'] + '/runs/exact-run'
        self.assertEqual(run.run_identity(link, set()), 'exact-run')
        self.assertIsNone(run.run_identity(link, {'exact-run'}))
        with self.assertRaises(run.VerificationError):
            run.run_identity(link.replace(run.POLICY['suite'], 'wrong-suite'), set())
        for visibility in ('public', 'private', 'unknown'):
            output = io.StringIO()
            with redirect_stdout(output):
                run.log_link('exact-run', visibility, True, {'GITHUB_REPOSITORY': 'owner/repo', 'GITHUB_RUN_ID': '123'})
                run.log_link(None, visibility, True, {})
            self.assertIn('/public/' if visibility == 'public' else '/actions/runs/123', output.getvalue())
            self.assertIn('No identified testRigor run', output.getvalue())
        before = [{'kind': 'note', 'id': 'seed', 'deleted': None}]
        after = before + [{'kind': 'task', 'id': 'blank-title', 'deleted': None},
                          {'kind': 'note', 'id': 'deleted-note', 'deleted': 'timestamp'},
                          {'kind': 'noteTarget', 'id': 'orphan', 'deleted': None}]
        self.assertEqual(run.cleanup_counts(before, after), {'task': 1, 'noteTarget': 1})

    def test_actual_runner_exit_capture_on_success_and_failure(self):
        class FakeApi:
            def __init__(self, token):
                pass

            def root(self):
                return 'unchanged'

            def settings(self, directory):
                return run.POLICY['retry_settings']

            def idle(self):
                return set()

        original_popen = subprocess.Popen
        for exit_code in (0, 7):
            with tempfile.TemporaryDirectory() as directory:
                environment = {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_REF': 'refs/heads/main',
                               'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_RUN_ID': '123', 'GITHUB_SHA': 'a' * 40,
                               'TESTRIGOR_API_KEY': 'offline-secret', 'TESTRIGOR_SUITE_ID': run.POLICY['suite'],
                               'TWENTY_E2E_SOURCE_SHA': 'a' * 40, 'TWENTY_TESTRIGOR_PACKAGE': directory}

                def fake_cli(arguments, **keywords):
                    self.assertNotIn('--explicit-mutations', arguments)
                    self.assertNotIn('offline-secret', arguments)
                    report = arguments[arguments.index('--junit-report-save-path') + 1]
                    program = ('import json,os,sys; from pathlib import Path; '
                               'Path(sys.argv[1]).write_text(\'<testsuite tests="5" failures="0">\'+\'<testcase/>\'*5+\'</testsuite>\'); '
                               'Path(os.environ["TWENTY_CI_CAPTURE"]).write_text(json.dumps({"identity":"exact-run","submission":{}})); '
                               'print("https://app.testrigor.com/test-suites/"+sys.argv[2]+"/runs/exact-run",flush=True); '
                               'sys.exit(int(sys.argv[3]))')
                    return original_popen([sys.executable, '-c', program, report, run.POLICY['suite'], str(exit_code)], **keywords)

                with patch.dict(os.environ, environment), patch.object(run, 'Api', FakeApi), \
                        patch.object(run, 'candidate', return_value=run.POLICY['sha256']), \
                        patch.object(run, 'fixture_snapshot', return_value=[]), \
                        patch.object(run, 'image_identity', return_value='sha256:' + 'a' * 64), \
                        patch.object(run, 'audit_run', return_value=valid_audit()), \
                        patch.object(run.subprocess, 'Popen', side_effect=fake_cli), redirect_stdout(io.StringIO()) as output:
                    result = run.execute(Path(directory))
                self.assertEqual(result, exit_code)
                retained = json.loads((Path(directory) / 'public/cli-exit.json').read_text())
                self.assertEqual(retained['exit'], exit_code)
                self.assertIn('/public/' + run.POLICY['suite'] + '/runs/exact-run', output.getvalue())
                self.assertNotIn('offline-secret', output.getvalue())


class InstallerChecks(unittest.TestCase):
    def test_actual_bash_entrypoint_refuses_unsafe_fixture_reuse(self):
        bash = 'C:/Program Files/Git/bin/bash.exe' if os.name == 'nt' else shutil.which('bash')
        installer = run.HERE.parents[1] / 'install-twenty.sh'
        revision = subprocess.check_output(['git', '-C', str(installer.parent), 'rev-parse', 'HEAD']).decode().strip()
        with tempfile.TemporaryDirectory(dir=run.HERE) as directory:
            temporary = Path(directory)
            docker = temporary / 'docker'
            docker.write_text('''#!/usr/bin/env bash
shift 2
case "$1 $2" in
  'context inspect') echo unix:///var/run/docker.sock ;;
  'info --format') echo linux ;;
  'ps -aq') ;;
  'volume ls') if [[ $FIXTURE_TEST == foreign ]]; then echo twenty-e2e-ci-123-1_db-data; fi ;;
  'volume inspect') echo foreign-owner ;;
  'network ls') ;;
  *) echo 'UNEXPECTED MUTATION' >&2; exit 91 ;;
esac
''', newline='\n')
            docker.chmod(0o755)
            environment = dict(os.environ, TWENTY_E2E_STATE_ROOT=temporary.as_posix(), TWENTY_E2E_SOURCE_SHA=revision,
                               TWENTY_E2E_JOB_ID='123-1', FIXTURE_TEST='none')
            prefix = 'export PATH="$(cygpath -u "$TWENTY_E2E_STATE_ROOT"):$PATH"; exec bash "$@"' if os.name == 'nt' else 'export PATH="$TWENTY_E2E_STATE_ROOT:$PATH"; exec bash "$@"'

            def rejected(arguments, expected, **extra):
                completed = subprocess.run([bash, '-c', prefix, 'offline', str(installer), *arguments],
                                           env=dict(environment, **extra), capture_output=True, text=True)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn(expected, completed.stdout + completed.stderr)
                self.assertNotIn('UNEXPECTED MUTATION', completed.stdout + completed.stderr)

            rejected(['install', 'ci'], 'Invalid CI source SHA', TWENTY_E2E_SOURCE_SHA='unsafe')
            state = temporary / 'twenty-e2e-ci-123-1'
            state.mkdir()
            fixture = state / 'fixture.env'
            fixture.write_text('TWENTY_FIXTURE_OWNER=invalid\n')
            rejected(['install', 'ci'], 'Interrupted CI fixture cannot be reused')
            (state / 'complete').touch()
            rejected(['install', 'ci'], 'Invalid fixture ownership marker')
            fixture.write_text('TWENTY_FIXTURE_OWNER=' + 'a' * 32 + '\nTWENTY_FIXTURE_PORT=13020\n'
                               'SERVER_URL=http://localhost:13020\n'
                               f'TWENTY_FIXTURE_IMAGE=twenty-e2e:{revision}\n'
                               'TWENTY_FIXTURE_WORKSPACE=20202020-1c25-4d02-bf25-6aeccf7ea419\n')
            rejected(['install', 'ci'], 'Refusing foreign volume', FIXTURE_TEST='foreign')
            (state / 'lock').mkdir()
            rejected(['install', 'ci'], 'is busy')
            (state / 'lock').rmdir()
            docker.write_text('''#!/usr/bin/env bash
shift 2
case "$1 $2" in
  'context inspect') echo unix:///var/run/docker.sock ;;
  'info --format') echo linux ;;
  'ps -aq'|'volume ls'|'network ls') ;;
  'image inspect') echo sha256:offline ;;
  'container inspect')
    if [[ $* == *PortBindings* ]]; then printf '127.0.0.1 13020\\n::1 13020\\n'; else echo 'sha256:offline true'; fi ;;
  'compose --project-name')
    case "$*" in
      *' ps -q server') echo server ;;
      *' ps -q worker') echo worker ;;
      *' ps') ;;
      *' port server 3000') echo 127.0.0.1:13020 ;;
      *' redis redis-cli ping') echo PONG ;;
      *' server jq '*) cat >/dev/null ;;
      *databaseSchema*) echo workspace_offline ;;
      *'SELECT count('* ) echo 1 ;;
      *) echo 'UNEXPECTED MUTATION' >&2; exit 91 ;;
    esac ;;
  *) echo 'UNEXPECTED MUTATION' >&2; exit 91 ;;
esac
''', newline='\n')
            curl = temporary / 'curl'
            curl.write_text('''#!/usr/bin/env bash
case "${!#}" in
  */healthz) echo '{"status":"ok"}' ;;
  */client-config) echo '{"serverUrl":"http://localhost:13020"}' ;;
  *) echo '<html>offline</html>' ;;
esac
''', newline='\n')
            curl.chmod(0o755)
            completed = subprocess.run([bash, '-c', prefix, 'offline', str(installer), 'status', 'ci'],
                                       env=environment, capture_output=True, text=True)
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            self.assertIn('HTTP, PostgreSQL fixture, Redis and running worker verified', completed.stdout)


if __name__ == '__main__':
    unittest.main()
