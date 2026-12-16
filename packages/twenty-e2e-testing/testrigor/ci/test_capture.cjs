const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const profile = require('./profile.json');

const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'twenty-capture-'));
process.env.TWENTY_CI_CAPTURE = path.join(directory, 'capture.json');
process.env.TWENTY_CI_BRANCH = 'offline-branch';
process.env.TWENTY_E2E_SOURCE_SHA = 'a'.repeat(40);
let requests = 0;
globalThis.fetch = async (url) => {
  requests++;
  return new Response(
    JSON.stringify({
      detailsUrl:
        'https://app.testrigor.com/test-suites/' +
        profile.suite +
        '/runs/exact-run',
    }),
  );
};
require('./capture.cjs');

async function main() {
  const configuration = {
    baselineMutations: profile.cases.map((description) => ({ description })),
    ruleMutations: Array(5).fill({}),
    branch: { name: 'offline-branch', commit: 'a'.repeat(40) },
    settings: { httpProxyString: 'offline-private-tunnel' },
  };
  const url = 'https://app.testrigor.com/api/v1/apps/' + profile.suite;
  await fetch(url + '/retest', {
    method: 'POST',
    body: JSON.stringify(configuration),
  });
  for (const changed of [
    { ...configuration, explicitMutations: true },
    { ...configuration, baselineMutations: [] },
    { ...configuration, branch: { name: 'wrong' } },
    { ...configuration, settings: { maximumNumerOfRetries: 1 } },
  ]) {
    await assert.rejects(
      fetch(url + '/retest', { method: 'POST', body: JSON.stringify(changed) }),
    );
  }
  assert.equal(requests, 1);
  await fetch(url + '/status?branchName=offline-branch');
  const captured = fs.readFileSync(process.env.TWENTY_CI_CAPTURE, 'utf8');
  assert.equal(JSON.parse(captured).identity, 'exact-run');
  assert.equal(JSON.parse(captured).submission.case_count, 5);
  assert.ok(!captured.includes('offline-private-tunnel'));
  console.log(
    'Submitted scope, overrides, identity and credential-free capture fixtures passed.',
  );
}

main()
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(() => {
    for (const name of fs.readdirSync(directory))
      fs.unlinkSync(path.join(directory, name));
    fs.rmdirSync(directory);
  });
