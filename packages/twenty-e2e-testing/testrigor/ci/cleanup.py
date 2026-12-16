import json
import os
from pathlib import Path
import re
import subprocess
import sys

from run import require, save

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
    diagnostic_lines = []
    install_log = temporary / 'twenty-install.log'
    combined = logs.stdout.decode('utf-8', errors='replace')
    if install_log.is_file():
        combined += '\n' + install_log.read_text(encoding='utf-8', errors='replace')
    for line in combined.splitlines():
        if re.search(r'error|fatal|oom|timeout|refusing|failed', line, re.I):
            for secret in secrets:
                if secret:
                    line = line.replace(secret, '[REDACTED]')
            line = re.sub(r'(postgres(?:ql)?://)[^@\s]+@', r'\1[REDACTED]@', line)
            line = re.sub(r'Bearer\s+\S+', 'Bearer [REDACTED]', line, flags=re.I)
            line = re.sub(r'(https?://[^?\s]+)\?\S+', r'\1?[REDACTED]', line)
            diagnostic_lines.append(line[:500])
    if diagnostic_lines:
        (output / 'failure-diagnostics.txt').write_text('\n'.join(diagnostic_lines[-20:]) + '\n', encoding='utf-8')
    destroyed = subprocess.run(['bash', str(installer), 'destroy', 'ci'], capture_output=True)
    receipt['destroy_exit'] = destroyed.returncode
    receipt['credentials_removed'] = not (state / 'fixture.env').exists()
else:
    receipt['credentials_removed'] = True
save(output / 'cleanup.json', receipt)
print(json.dumps(receipt))
sys.exit(0 if receipt['destroy_exit'] in (None, 0) and receipt['credentials_removed'] else 1)
