const fs = require('node:fs');
const path = require('node:path');

const profile = require('./profile.json');
const destination = process.env.TWENTY_CI_CAPTURE;
const branch = process.env.TWENTY_CI_BRANCH;
const originalFetch = globalThis.fetch;
const captured = { responses: [], identity: null, submission: null };

function save() {
  fs.writeFileSync(destination + '.pending', JSON.stringify(captured));
  fs.renameSync(destination + '.pending', destination);
}

globalThis.fetch = async function (input, options) {
  const url = new URL(
    typeof input === 'string' || input instanceof URL ? input : input.url,
  );
  if (!['app.testrigor.com', 'api2.testrigor.com'].includes(url.hostname)) {
    return originalFetch(input, options);
  }
  const method = options?.method ?? input.method ?? 'GET';
  if (method === 'POST' && url.pathname.endsWith('/retest')) {
    const configuration = JSON.parse(options.body);
    const names = configuration.baselineMutations
      .map((row) => row.description)
      .sort();
    if (
      JSON.stringify(names) !== JSON.stringify([...profile.cases].sort()) ||
      configuration.ruleMutations?.length !== 5 ||
      configuration.explicitMutations ||
      configuration.branch?.name !== branch ||
      configuration.branch?.commit !== process.env.TWENTY_E2E_SOURCE_SHA ||
      Object.keys(configuration.settings).some(
        (key) => key !== 'httpProxyString',
      )
    ) {
      throw new Error(
        'Submitted scope or settings differ from the approved branch experiment',
      );
    }
    captured.submission = {
      case_count: names.length,
      rule_count: configuration.ruleMutations.length,
      branch: configuration.branch,
      settings_keys: Object.keys(configuration.settings),
      explicit_mutations: Boolean(configuration.explicitMutations),
    };
    save();
  }
  const started = performance.now();
  const response = await originalFetch(input, options);
  captured.responses.push({
    host: url.hostname,
    method,
    path: url.pathname,
    status: response.status,
    milliseconds: Math.round(performance.now() - started),
  });
  if (
    url.pathname.endsWith('/status') &&
    url.searchParams.get('branchName') === branch
  ) {
    try {
      const body = await response.clone().json();
      const match = body.detailsUrl?.match(
        /^https:\/\/app\.testrigor\.com\/(?:suites|test-suites)\/([\w-]+)\/runs\/([\w-]+)$/,
      );
      if (match && match[1] === profile.suite) {
        if (captured.identity && captured.identity !== match[2])
          throw new Error('Ambiguous run identity');
        captured.identity = match[2];
      }
    } catch (error) {
      if (error.message === 'Ambiguous run identity') throw error;
    }
  }
  save();
  return response;
};
