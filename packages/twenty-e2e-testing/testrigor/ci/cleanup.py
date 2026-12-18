import json
import os
from pathlib import Path
import re
import subprocess
import sys

from run import POLICY, diagnostic_tail, log_link, require, save

os.umask(0o077)
temporary = Path(os.environ['RUNNER_TEMP']).resolve()
output = temporary / ('twenty-testrigor-' + os.environ['GITHUB_RUN_ID']) / 'public'
output.mkdir(parents=True, exist_ok=True)
state_root = Path(os.environ['TWENTY_E2E_STATE_ROOT']).resolve()
require(state_root.is_relative_to(temporary), 'Fixture state must stay inside runner temporary directory')
require(re.fullmatch(r'[0-9]+-[0-9]+', os.environ['TWENTY_E2E_JOB_ID']), 'Invalid fixture identity')
state = state_root / ('twenty-e2e-ci-' + os.environ['TWENTY_E2E_JOB_ID'])
installer = Path(__file__).resolve().parents[2] / 'install-twenty.sh'
receipt = {'fixture_present': state.exists(), 'destroy_exit': None}
if (state / 'fixture.env').is_file():
    logs = subprocess.run(['bash', str(installer), 'logs', 'ci'], capture_output=True)
    # Keep classifications only; container messages may contain data or secrets.
    receipt['container_diagnostics'] = {
        'exit': logs.returncode,
        'lines': len(logs.stdout.splitlines()),
        'error_lines': sum(bool(re.search(rb'error|fatal|oom|timeout', line, re.I)) for line in logs.stdout.splitlines()),
    }
    secrets = [line.split('=', 1)[1] for line in (state / 'fixture.env').read_text().splitlines()
               if line.startswith(('APP_SECRET=', 'PG_DATABASE_PASSWORD='))]
    install_log = temporary / 'twenty-install.log'
    (output / 'container-tail.txt').write_text(diagnostic_tail(logs.stdout.decode('utf-8', errors='replace'), secrets), encoding='utf-8')
    if install_log.is_file():
        (output / 'installer-tail.txt').write_text(diagnostic_tail(install_log.read_text(encoding='utf-8', errors='replace'), secrets), encoding='utf-8')
    destroyed = subprocess.run(['bash', str(installer), 'destroy', 'ci'], capture_output=True)
    receipt['destroy_exit'] = destroyed.returncode
    receipt['credentials_removed'] = not (state / 'fixture.env').exists()
else:
    receipt['credentials_removed'] = True
save(output / 'cleanup.json', receipt)
outcome_file = output / 'outcome.json'
outcome = json.loads(outcome_file.read_text()) if outcome_file.is_file() else {}
log_link(outcome.get('run'), POLICY['visibility'], POLICY['public_url_validated'], os.environ)
print(json.dumps(receipt))
sys.exit(0 if receipt['destroy_exit'] in (None, 0) and receipt['credentials_removed'] else 1)
