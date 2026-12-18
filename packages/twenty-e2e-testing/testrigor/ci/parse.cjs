const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');

const root = process.env.TWENTY_TESTRIGOR_PACKAGE;
const load = createRequire(path.join(root, 'package.json'));
if (
  load('./package.json').version !== '3.0.0' ||
  process.version !== 'v22.15.0'
) {
  throw new Error('Unexpected CLI or runtime version');
}

async function main() {
  const parser = load('./dist/util/parser.js');
  if (process.argv[2] === 'settings') {
    const settings = load('yaml').parse(
      fs.readFileSync(process.argv[3], 'utf8'),
    );
    const keys = [
      'maximumNumerOfRetries',
      'maximumNumberOfPreviousClickRetries',
      'useParallelCombinator',
    ];
    console.log(
      JSON.stringify(
        Object.fromEntries(keys.map((key) => [key, settings[key]])),
      ),
    );
    return;
  }
  const directory = process.argv[3].replaceAll('\\', '/');
  const cases = await parser.parseTestCases(directory + '/test-cases/*.yaml');
  const rules = await parser.parseRules(directory + '/rules/*.yaml');
  if (parser.findDuplicateUuids(cases).length)
    throw new Error('Duplicate case bindings');
  console.log(JSON.stringify({ cases, rules }));
}

main().catch(() => {
  console.error('Pinned CLI parser rejected the input');
  process.exitCode = 1;
});
