# Twenty end-to-end (E2E) Testing

## Local source fixture

The saved-view journey uses a disposable local Compose project with the server
and worker built from a pinned source commit. Use Bash, Git, a local Linux Docker
engine, Docker Compose 2.24.4 or newer, OpenSSL, and curl. On Windows, Git Bash
with the Docker Desktop Linux engine works.

```bash
bash packages/twenty-e2e-testing/install-twenty.sh install primary
bash packages/twenty-e2e-testing/install-twenty.sh status primary
bash packages/twenty-e2e-testing/install-twenty.sh logs primary
bash packages/twenty-e2e-testing/install-twenty.sh restart primary
bash packages/twenty-e2e-testing/install-twenty.sh reset primary --confirm
bash packages/twenty-e2e-testing/install-twenty.sh stop primary
```

| Lane | Browser URL | Assigned demo user |
| --- | --- | --- |
| `primary` | `http://twenty-e2e-primary.localhost:13020` | `tim@apple.dev` |
| `dev-a` | `http://twenty-e2e-dev-a.localhost:13021` | `jony.ive@apple.dev` |
| `dev-b` | `http://twenty-e2e-dev-b.localhost:13022` | `jane.austen@apple.dev` |

The installer uses Twenty's light development seed. Its built-in users are demo
accounts for this loopback-only fixture. Enter the assigned email when the demo
login prefills another account. Each lane has its own workspace ID, application
secret, PostgreSQL and Redis instances, and writable storage.

Set `TWENTY_E2E_STATE_ROOT` to an absolute private path if you need to keep lane
credentials outside the default user state directory. Repeat installation reuses
these credentials and the existing volumes. Reset replaces only the named lane's
database, Redis data and uploaded files, then re-applies the demo seed. Stop
preserves the data. Containers, resources and credentials from this fixture
should be kept local.

## Prerequisite

Installing the browsers:

```
npx nx setup twenty-e2e-testing
```

### Run end-to-end tests

```
npx nx test twenty-e2e-testing
```

### Start the interactive UI mode

```
npx nx test:ui twenty-e2e-testing
```

### Run test in specific file
```
npx nx test twenty-e2e-testing <filename>
```

Example (location of the test must be specified from the root of `twenty-e2e-testing` package):
```
npx nx test twenty-e2e-testing tests/login.spec.ts
```

### Runs the tests in debug mode.
```
npx nx test:debug twenty-e2e-testing
```

### Show report after tests
```
npx nx test:report twenty-e2e-testing
```

## Q&A

#### Why there's `path.resolve()` everywhere?
That's thanks to differences in root directory when running tests using commands and using IDE. When running tests with commands, 
the root directory is `twenty/packages/twenty-e2e-testing`, for IDE it depends on how someone sets the configuration. This way, it
ensures that no matter which IDE or OS Shell is used, the result will be the same.
