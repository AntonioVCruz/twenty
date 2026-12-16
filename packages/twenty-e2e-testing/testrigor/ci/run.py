import hashlib
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from urllib.request import Request, build_opener, HTTPRedirectHandler
from xml.etree import ElementTree
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
SUITE_FILES = HERE.parent
POLICY = json.loads((HERE / 'profile.json').read_text())
TARGET = 'http://localhost:13020'
IDENTIFIER = r'[A-Za-z0-9_-]+'
LINK = re.compile(r'https://app\.testrigor\.com/(?:test-suites|suites)/(' + IDENTIFIER + r')/runs/(' + IDENTIFIER + r')')


class VerificationError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise VerificationError(message)


def save(path, value):
    temporary = path.with_suffix('.pending')
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def diagnostic_tail(text, secrets):
    text = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, '[REDACTED]')
    text = re.sub(r'(postgres(?:ql)?://)[^@\s]+@', r'\1[REDACTED]@', text)
    text = re.sub(r'Bearer\s+\S+', 'Bearer [REDACTED]', text, flags=re.I)
    text = re.sub(r'(https?://[^?\s]+)\?\S+', r'\1?[REDACTED]', text)
    lines = [line[:500] for line in text.splitlines() if not re.search(r'build/assets/|gzip:', line)]
    return '\n'.join(lines[-40:]) + '\n'


def trusted(environment):
    return (environment.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
            and environment.get('GITHUB_REF') == 'refs/heads/main'
            and environment.get('GITHUB_RUN_ATTEMPT') == '1')


def readiness(environment):
    if not trusted(environment):
        return False
    if not environment.get('TESTRIGOR_API_KEY') or not environment.get('TESTRIGOR_SUITE_ID'):
        return False
    require(environment['TESTRIGOR_SUITE_ID'] == POLICY['suite'], 'Wrong CI suite')
    return True


def candidate():
    files = sorted(SUITE_FILES.glob('test-cases/*.yaml')) + sorted(SUITE_FILES.glob('rules/*.yaml'))
    hashes = {path.relative_to(SUITE_FILES).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    require(hashes == POLICY['sha256'], 'Candidate file inventory or content drift')
    result = subprocess.run(['node', str(HERE / 'parse.cjs'), 'cases', str(SUITE_FILES)],
                            capture_output=True, check=True)
    parsed = json.loads(result.stdout)
    require(len(parsed['cases']) == 5 and len(parsed['rules']) == 5, 'Wrong case/rule multiplicity')
    require({row['description'] for row in parsed['cases']} == set(POLICY['cases']), 'Wrong selected cases')
    return hashes


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *arguments):
        return None


class Api:
    def __init__(self, token):
        self.token = token
        self.opener = build_opener(NoRedirect())

    def request(self, route, body=None, legacy=False, raw=False):
        host = 'app.testrigor.com' if legacy else 'api2.testrigor.com'
        url = f'https://{host}/api/v1/apps/{POLICY["suite"]}{route}'
        request = Request(url, data=None if body is None else json.dumps(body).encode(),
                          headers={'auth-token': self.token, 'Accept': 'application/json', 'Content-Type': 'application/json',
                                   'User-Agent': 'twenty-e2e-ci/1.0'})
        with self.opener.open(request, timeout=30) as response:
            data = response.read(5_000_001)
            require(len(data) <= 5_000_000, 'Oversized response')
        return data if raw else json.loads(data).get('data')

    def page(self, route):
        rows = []
        for page in range(20):
            result = self.request(f'{route}?page={page}&size=100')
            rows.extend(result['content'])
            if page + 1 >= result['totalPages']:
                require(len(rows) == result['totalElements'], 'Incomplete remote inventory')
                return rows
        raise ValueError('Remote inventory exceeds limit')

    def idle(self):
        result = json.loads(self.request('/status', legacy=True, raw=True))
        require(result.get('status') in {'Finished', 'Failed', 'Canceled', 'Cancelled'},
                'Suite active or ownership ambiguous; no run submitted')
        links = LINK.findall(result.get('detailsUrl', ''))
        return {run for suite, run in links if suite == POLICY['suite']}

    def root(self):
        inventory = {}
        for route in ('test_cases', 'rules'):
            inventory[route] = sorted(self.page('/' + route), key=lambda row: row.get('uuid', row.get('name', '')))
        # Executions can change timestamps; compare only persisted authored content.
        cases = [{key: row.get(key) for key in ('uuid', 'description', 'customSteps', 'disabled', 'labels')}
                 for row in inventory['test_cases']]
        rules = [{key: row.get(key) for key in ('name', 'steps', 'labels', 'autoApplyRule')}
                 for row in inventory['rules']]
        return hashlib.sha256(json.dumps([cases, rules], sort_keys=True).encode()).hexdigest()

    def settings(self, directory):
        receipt = self.request('/exports', {'testCases': 'YAML', 'testData': 'YAML', 'datasets': 'YAML',
                                            'rules': 'YAML', 'settings': 'YAML'})
        require(isinstance(receipt, str) and re.fullmatch(IDENTIFIER, receipt), 'Invalid export receipt')
        for _ in range(40):
            result = self.request('/exports/' + receipt)
            require(result['status'] != 'FAILED', 'Settings readback failed')
            if result['status'] == 'FINISHED':
                from urllib.parse import urlsplit
                url = urlsplit(result['downloadUrl'])
                require(url.scheme == 'https' and url.hostname.endswith('.amazonaws.com'), 'Unexpected export host')
                # Never forward the suite token to the signed download host.
                with self.opener.open(result['downloadUrl'], timeout=30) as response:
                    archive = response.read(5_000_001)
                require(len(archive) <= 5_000_000, 'Oversized settings archive')
                with ZipFile(io.BytesIO(archive)) as source:
                    member = source.getinfo('Settings.yaml')
                    require(member.file_size < 2_000_000, 'Oversized settings entry')
                    path = directory / 'settings.yaml'
                    path.write_bytes(source.read(member))
                parsed = subprocess.run(['node', str(HERE / 'parse.cjs'), 'settings', str(path)],
                                        capture_output=True, check=True)
                path.unlink()
                values = json.loads(parsed.stdout)
                require(values == POLICY['retry_settings'], 'Effective saved retries or parallelism drifted')
                return values
            time.sleep(1)
        raise ValueError('Settings readback timed out')


def run_identity(output, before):
    links = set(LINK.findall(output))
    require(all(suite == POLICY['suite'] for suite, _ in links), 'CLI printed another suite')
    runs = {run for _, run in links if run not in before}
    require(len(runs) <= 1, 'Ambiguous exact run identity')
    return next(iter(runs), None)


def log_link(run, visibility, public_validated, environment):
    if run and visibility == 'public' and public_validated:
        print(f'https://app.testrigor.com/public/{POLICY["suite"]}/runs/{run}', flush=True)
    else:
        print(f'{environment.get("GITHUB_SERVER_URL", "https://github.com")}/{environment.get("GITHUB_REPOSITORY", "")}'
              f'/actions/runs/{environment.get("GITHUB_RUN_ID", "")}', flush=True)
    if not run:
        print('No identified testRigor run: no submission confirmed or exact identity unavailable.', flush=True)


def junit(path, started):
    require(path.is_file() and path.stat().st_mtime_ns >= started, 'Missing or stale JUnit')
    data = path.read_bytes()
    require(len(data) < 2_000_000 and b'<!DOCTYPE' not in data.upper() and b'<!ENTITY' not in data.upper(), 'Unsafe JUnit')
    tree = ElementTree.fromstring(data)
    cases = list(tree.iter('testcase'))
    suites = list(tree.iter('testsuite'))
    require(len(cases) == 5 and len(suites) == 1, 'Wrong JUnit multiplicity')
    summary = suites[0]
    require(int(summary.get('tests', -1)) == 5 and all(int(summary.get(key, 0)) == 0
            for key in ('failures', 'errors', 'skipped')), 'Failing JUnit summary')
    require(not any(element.tag in {'failure', 'error', 'skipped', 'rerunFailure', 'flakyFailure'}
                    for element in tree.iter()), 'Failing, skipped or retried JUnit')
    return data


def verify_audit(audit, run, branch, revision):
    require(audit['run'] == run and audit['state'] == 'Finished' and audit['target'] == TARGET,
            'Run identity, outcome or target mismatch')
    require(audit['branch'] == {'name': branch, 'commit': revision} and audit['junit_exact'], 'Branch/report mismatch')
    rows = audit['cases']
    require(len(rows) == 5 and {row['name'] for row in rows} == set(POLICY['cases'])
            and len({row['uuid'] for row in rows}) == 5, 'Wrong exact executed scope')
    for row in rows:
        require(row['uuid'] and (row['name'] not in POLICY['stable_ids']
                or row['uuid'] == POLICY['stable_ids'][row['name']]), 'Case binding mismatch')
        require(row['status'] == 'Passed' and len(row['flows']) == 1, 'Failed case or retry flow')
        flow = row['flows'][0]
        require(flow['uuid'] and flow['status'] == 'Passed' and flow['steps'] > 0 and flow['statuses']
                and set(flow['statuses']) <= {'NotChanged', 'Fixed'} and flow['warnings'] is False,
                'Failed, empty, retried or warning-bearing flow')


def audit_run(api, run, report):
    metadata = api.request('/runs/' + run)
    require(metadata['id'] == run and metadata['applicationId'] == POLICY['suite'], 'Wrong remote run')
    cases = []
    for row in api.page('/runs/' + run + '/testcases'):
        flows = []
        for flow in row.get('executions', []):
            steps = api.request(f'/runs/{run}/testcases/{row["testCaseUuid"]}/executions/{flow["uuid"]}')
            warnings = any(re.search(r'retr(?:y|ied|ies)|re[- ]?run|warn(?:ing)?', json.dumps(value), re.I)
                           for step in steps
                           for value in (step.get(key) for key in ('status', 'originalStatus', 'errors', 'warnings', 'crashInfo'))
                           if value)
            flows.append({'uuid': flow['uuid'], 'status': flow['status'], 'steps': len(steps),
                          'statuses': sorted({step['status'] for step in steps}), 'warnings': warnings})
        cases.append({'uuid': row['testCaseUuid'], 'name': row.get('description', row.get('name')),
                      'status': row['status'], 'flows': flows})
    return {'run': run, 'state': metadata['status'], 'target': metadata['url'], 'branch': metadata.get('branch'),
            'cases': cases, 'junit_exact': report.is_file() and api.request('/runs/' + run + '/junit_report', raw=True) == report.read_bytes()}


def fixture_snapshot():
    container = 'twenty-e2e-ci-' + os.environ['TWENTY_E2E_JOB_ID'] + '-db-1'
    arguments = ['docker', 'exec', container, 'psql', '-XqAt', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres', '-d', 'default', '-c']
    schema = subprocess.check_output(arguments + ['SELECT "databaseSchema" FROM core.workspace '
                                     "WHERE id = '20202020-1c25-4d02-bf25-6aeccf7ea419'"], timeout=20).decode().strip()
    require(re.fullmatch('workspace_[a-z0-9]+', schema), 'Unexpected fixture schema')
    statements = [f'SELECT \'{table}\' AS kind, id, "deletedAt"::text AS deleted FROM "{schema}"."{table}"'
                  for table in ('task', 'note', 'opportunity', 'taskTarget', 'noteTarget')]
    statements.append('SELECT \'view\' AS kind, id, NULL::text AS deleted FROM core.view '
                      'WHERE "workspaceId" = \'20202020-1c25-4d02-bf25-6aeccf7ea419\'')
    query = "SELECT coalesce(json_agg(records), '[]'::json) FROM (" + ' UNION ALL '.join(statements) + ') records'
    return json.loads(subprocess.check_output(arguments + [query], timeout=20))


def cleanup_counts(before, after):
    previous = {(row['kind'], row['id']) for row in before}
    counts = {}
    for row in after:
        if (row['kind'], row['id']) not in previous and row['deleted'] is None:
            counts[row['kind']] = counts.get(row['kind'], 0) + 1
    return counts


def image_identity(revision):
    identity = subprocess.check_output(['docker', 'image', 'inspect', '--format', '{{.Id}}',
                                        'twenty-e2e:' + revision], timeout=20).decode().strip()
    require(re.fullmatch('sha256:[a-f0-9]{64}', identity), 'Invalid source image identity')
    return identity


def minimal_junit(audit, path):
    rows = audit['cases']
    failed = sum(row['status'] != 'Passed' for row in rows)
    tree = ElementTree.Element('testsuite', tests=str(len(rows)), failures=str(failed), errors='0', skipped='0')
    for row in rows:
        case = ElementTree.SubElement(tree, 'testcase', name=row['name'], testCaseUuid=row['uuid'])
        if row['status'] != 'Passed':
            ElementTree.SubElement(case, 'failure', message='Exact remote case did not pass; see sanitized audit')
    path.write_bytes(ElementTree.tostring(tree))


def execute(directory):
    require(readiness(os.environ), 'Missing configuration or untrusted ref; no submission')
    hashes = candidate()
    revision = os.environ['TWENTY_E2E_SOURCE_SHA']
    require(re.fullmatch('[a-f0-9]{40}', revision), 'Invalid source revision')
    branch = 'twenty-ci-' + os.environ['GITHUB_RUN_ID']
    api = Api(os.environ['TESTRIGOR_API_KEY'])
    output_directory = directory / 'public'
    output_directory.mkdir()
    report = directory / 'junit.xml'
    outcome = {'cli_exit': None, 'run': None, 'status': 'preflight', 'qualification_streak_credit': False}
    root = None
    cli = None
    before = set()
    before_fixture = None
    raw_output = directory / 'cli-output.txt'
    try:
        root = api.root()
        retries = api.settings(directory)
        before = api.idle()
        before_fixture = fixture_snapshot()
        manifest = {'suite': POLICY['suite'], 'source': revision, 'harness': os.environ['GITHUB_SHA'],
                    'image': image_identity(revision),
                    'branch': branch, 'target': TARGET, 'sha256': hashes, 'retry_settings': retries,
                    'cli': '3.0.0', 'node': '22.15.0', 'expected_cases': POLICY['cases'], 'multiplicity': 5,
                    'visibility': POLICY['visibility'], 'root_before_sha256': root,
                    'github_run_id': os.environ['GITHUB_RUN_ID'], 'attempt': 1,
                    'approval': 'One manually dispatched fork-only experiment; no replacement; Phase 4 pending'}
        save(output_directory / 'intent.json', manifest)
        arguments = ['node', str(Path(os.environ['TWENTY_TESTRIGOR_PACKAGE']) / 'bin/run'),
                     'test-suite', 'run', POLICY['suite'], '--localhost', '--url', TARGET,
                     '--min-port', '44345', '--max-port', '44345', '--branch', branch, '--commit', revision,
                     '--test-cases-path', SUITE_FILES.as_posix() + '/test-cases/*.yaml',
                     '--rules-path', SUITE_FILES.as_posix() + '/rules/*.yaml', '--junit-report-save-path', str(report)]
        environment = {key: value for key, value in os.environ.items() if key not in {'TR_BRANCH', 'TR_COMMIT', 'NODE_OPTIONS'}}
        environment['TESTRIGOR_CLI_HOME'] = str(directory / 'cli-home')
        capture = output_directory / 'transport.json'
        environment.update(TWENTY_CI_CAPTURE=str(capture), TWENTY_CI_BRANCH=branch,
                           NODE_OPTIONS='--require=' + str(HERE / 'capture.cjs'))
        started = time.time_ns()
        save(output_directory / 'outcome.json', outcome)
        with raw_output.open('wb') as stream:
            cli = subprocess.Popen(arguments, env=environment, stdout=stream, stderr=subprocess.STDOUT)

            def interrupted(signum, frame):
                cli.terminate()
                raise InterruptedError('CLI interrupted; remote outcome requires read-only recovery')

            signal.signal(signal.SIGTERM, interrupted)
            signal.signal(signal.SIGINT, interrupted)
            while cli.poll() is None:
                identity = run_identity(raw_output.read_text(encoding='utf-8', errors='replace'), before)
                if capture.is_file():
                    identity = identity or json.loads(capture.read_text()).get('identity')
                if identity and outcome['run'] is None:
                    outcome['run'] = identity
                    save(output_directory / 'outcome.json', outcome)
                    log_link(identity, POLICY['visibility'], POLICY['public_url_validated'], os.environ)
                time.sleep(2)
        outcome['cli_exit'] = cli.returncode
        save(output_directory / 'cli-exit.json', {'exit': cli.returncode, 'returned_ns': time.time_ns()})
        outcome['run'] = run_identity(raw_output.read_text(encoding='utf-8', errors='replace'), before)
        require(capture.is_file(), 'No durable CLI capture')
        captured = json.loads(capture.read_text())
        outcome['run'] = outcome['run'] or captured.get('identity')
        require(captured.get('submission') is not None, 'No verified CLI submission')
        save(output_directory / 'outcome.json', outcome)
        require(outcome['run'], 'No identified testRigor run')
        audit = audit_run(api, outcome['run'], report)
        save(output_directory / 'audit.json', audit)
        minimal_junit(audit, output_directory / 'junit.xml')
        require(cli.returncode == 0, 'CLI failed; exact exit retained')
        junit(report, started)
        verify_audit(audit, outcome['run'], branch, revision)
        outcome['status'] = 'passed-experiment'
    except Exception as error:
        outcome['status'] = 'failed-or-inconclusive'
        outcome['error_type'] = type(error).__name__
        if isinstance(error, VerificationError):
            outcome['reason'] = str(error)
        print('Verification failed: ' + type(error).__name__ + '. See minimal outcome artifact.', flush=True)
    finally:
        captured_path = output_directory / 'transport.json'
        if captured_path.is_file() and not outcome['run']:
            try:
                outcome['run'] = json.loads(captured_path.read_text()).get('identity')
            except (ValueError, OSError):
                pass
        if before_fixture is not None:
            try:
                outcome['active_new_fixture_rows'] = cleanup_counts(before_fixture, fixture_snapshot())
            except Exception:
                outcome['active_new_fixture_rows'] = None
            if outcome['active_new_fixture_rows'] != {}:
                outcome['status'] = 'failed-or-inconclusive'
        if root is not None:
            try:
                outcome['root_unchanged'] = api.root() == root
                outcome['retry_settings_unchanged'] = api.settings(directory) == POLICY['retry_settings']
            except Exception:
                outcome['root_unchanged'] = None
                outcome['retry_settings_unchanged'] = None
            if outcome['root_unchanged'] is not True or outcome['retry_settings_unchanged'] is not True:
                outcome['status'] = 'failed-or-inconclusive'
        log_link(outcome['run'], POLICY['visibility'], POLICY['public_url_validated'], os.environ)
        save(output_directory / 'outcome.json', outcome)
    return outcome['cli_exit'] if outcome['cli_exit'] not in (None, 0) else (0 if outcome['status'] == 'passed-experiment' else 1)


def main():
    if sys.argv[1:] == ['gate']:
        ready = readiness(os.environ)
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            output.write('ready=' + str(ready).lower() + '\n')
        print('Ready for one experiment.' if ready else 'Skipped: missing configuration or untrusted ref; no E2E ran.')
        return 0
    require(sys.argv[1:] == ['run'], 'Unknown operation')
    os.umask(0o077)
    parent = Path(os.environ['RUNNER_TEMP'])
    directory = parent / ('twenty-testrigor-' + os.environ['GITHUB_RUN_ID'])
    directory.mkdir()
    return execute(directory)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        print('Preflight failed: ' + type(error).__name__ + '; no E2E pass established.', file=sys.stderr)
        log_link(None, POLICY['visibility'], POLICY['public_url_validated'], os.environ)
        sys.exit(1)
