# Twenty testRigor candidate

These cases use the source-built local fixture and its seeded workspace. Start the fixture with the installer in the parent directory. Use the workspace's seed data when running the cases. Keep credentials, exported suite archives, and run evidence outside this directory.

- **Twenty Companies saved filter smoke** creates a uniquely named view, verifies that its filter survives reload, and removes that view. Google and Microsoft provide the matching and nonmatching controls.
- **Twenty Person opens the linked company** follows a seeded person-to-company relationship, checks the company domain and reverse relationship, and returns to the person. This case reads fixture data.
- **TC-03 Twenty related task completion and reopening survive reload** creates a task related to Mark Young, checks the checkbox and saved status after completing and reopening it, and deletes the owned task.
- **TC-04 Twenty related note edits survive reload** creates a note related to Google, verifies the original and replacement bodies after reload, and deletes the owned note.
- **TC-05 Twenty opportunity stage persists across record and board** creates an opportunity in New, changes its Stage field to Screening, verifies its destination and absence from the original board column after reload, and deletes it.

All five cases use the workspace sign-in rule. The note case uses four rules for opening its company, creating and reopening notes, and checking cleanup. The case and rule files are the complete candidate inventory. The Companies case UUID binds the existing case on the project primary suite; the existing People case retains its saved name.

Write cases generate unique names on each execution. Cleanup uses the application's soft deletion, so owned deleted rows remain in the fixture. TC-05 covers a Stage field change, with the board card checked below the destination column heading; it does not exercise dragging cards.

The verified primary profile uses Desktop Chrome with zero failed-test reruns, previous-click retries disabled, parallel testing disabled, and email notifications disabled. The suite settings, execution outcomes, and saved case inventory each have their own verification.

## Experimental hosted verification

The `Experimental testRigor E2E` workflow is manual, advisory and restricted to `main`. It builds the checked-out source with Twenty's native Dockerfile, seeds a fresh disposable Compose fixture, and runs all five cases through a localhost tunnel. It uses Node 22.15.0 and CLI 3.0.0; the application builds separately inside its pinned Node 26.13.1 container. A four-core runner with at least 14 GB of memory and 20 GB free disk is required. BuildKit runs one build step at a time to limit memory use. This hosted resource profile is experimental.

Create a GitHub environment named `testrigor-ci`, restrict it to `main`, and configure secret `TESTRIGOR_CI_TOKEN` and variable `TESTRIGOR_SUITE_ID`. The approved suite and exact file hashes are recorded in `ci/profile.json`. Changing suite ownership requires a separately reviewed profile and execution grant. Missing configuration skips execution; a wrong suite fails. The configured CI token must allow status, case/rule inventory, settings export and exact execution evidence reads as well as execution. No PAT is required for these REST operations. Neither the token nor private exports belong in the repository.

Reserve the suite with its owner before dispatch. The workflow serializes this repository's access with cancellation disabled, checks remote status before submitting, and refuses workflow reruns. GitHub may replace pending runs in a concurrency group. This group cannot exclude local clients or another repository; do not start those while CI owns the suite. Each approved dispatch permits one five-case branch execution, without root replacement or automatic resubmission. A single hosted pass does not establish a reliability streak or authorize baseline replacement. Upstream activation and recurring execution require maintainer agreement on suite ownership, token rotation and failure triage. Disable the workflow and remove its environment configuration to retire it.

The runner checks saved retries before execution and inspects submitted settings. It records source/harness revisions, exact run/case/flow identity and the numeric CLI exit, checks fresh matching JUnit, checks saved root content, and audits new fixture IDs independently of titles. Public run URLs are printed on success or failure after first-use logged-out validation; private/unknown profiles use the Actions URL. When no exact identity is available, the log says so. Minimal artifacts expire after seven days; raw CLI output, settings exports, fixture credentials and database rows are excluded. The final cleanup destroys only resources with this job's ownership marker. An interrupted install cannot be reused.

Run the offline helper checks from the repository root with Python 3.10+ and Bash (Git Bash on Windows). They use fake Docker, API and CLI responses and require no token or cloud execution:

```bash
python packages/twenty-e2e-testing/testrigor/ci/test_ci.py
```

For a clean source-fixture check, use the parent README's local installer instructions. Running the hosted workflow additionally requires the configured suite/account and explicit execution approval. Installer or offline passes do not establish browser E2E success. Record local execution, saved-root synchronization and hosted execution against their exact candidate and resource profile; a local pass does not establish hosted success.
