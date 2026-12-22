# django-query-contract

Captures every statement a Django connection executes, with a normalised fingerprint, the call
stack that emitted it and, on request, PostgreSQL's plan, and reads that capture back as a
diagnosis. A pytest plugin does this around each test. A CI report and a runtime budget
middleware are meant to read the same capture, and are not written yet.

It depends on Django alone. **pytest is not a dependency, on purpose**: only pytest reads the
`pytest11` entry point, and declaring it would install a test runner in production. Only
`plugin.py` may import it.

Two claims decide the design questions:

- **An assertion that mentions a duration is a flaky test.** Assert on counts, growth and plans.
  `QueryRecord` has no duration field, and plans are taken with `TIMING OFF`.
- **An assertion that passes because the measurement stopped working is worse than none.**
  Django's query log is a bounded deque, so past its limit `django_assert_num_queries` counts
  too few, or zero. The capture counts through `connection.execute_wrapper`, which has no bound,
  and reports the limit when a block passes it.

Out of scope: a count assertion of its own (it diagnoses pytest-django's), query-sequence
snapshots, forbidding queries in a block, timing, and a profiler UI.

## Commands

- What CI checks, except the version matrix, the lowest declared versions, PostgreSQL, the
  scan of the history for secrets and the version bump of a release branch:
  `make lint format-check test docs-build && uv run pre-commit run --all-files`
- One test file: `uv run pytest tests/capture/test_query_capture.py --no-cov`. Without
  `--no-cov` it fails the 100% coverage gate, which counts the whole package.
- After a change to plan capture, with a PostgreSQL server:
  `QUERY_CONTRACT_TEST_DATABASE=postgres PGHOST=... PGUSER=... PGPASSWORD=... uv run pytest --no-cov`.
  Elsewhere `tests/capture/test_plan_capture_postgres.py` skips, so a green run says nothing
  about it.
- The lowest declared versions: `uv lock --resolution lowest-direct --refresh`, then
  `uv sync --frozen --all-groups` and `uv run --no-sync pytest`. Restore `uv.lock` afterwards,
  because it records the resolution mode and every later sync would use it.

Style, layering, comment length and the like are checks, in `pyproject.toml` and
`.pre-commit-config.yaml`; their messages say what to do.

## Where code goes

- `types/` holds value types: a dataclass or an enum, and arithmetic over its own fields.
  `capture/` produces a capture. `source_location/` says where a statement came from.
  `analysis/` reads a capture back. `reporting/` renders it as text and decides nothing.
- A new subpackage is named for a concern, never `helpers/` or `core/`, and holds three modules
  or more. A new module at the package root is a structural decision:
  `tests/test_package_layout.py` and the import contract both refuse it.
- `plugin.py` stays thin: whatever can run without pytest goes into a subpackage.
- `utils.py` holds what several subpackages must agree on. Its two frame walks are the only
  places that decide which frame asked for a query and which one is the project's. Extend them;
  a second copy lets a record and a finding disagree about one statement. For the same reason
  `in_project_tree` and `relative_to_cwd` are public: a consumer's report uses them too.
- A new public name is exported from the package root, whose `__init__.py` holds no logic, and has
  an entry in `docs/reference.md`. It is a noun for what is recorded, a verb for what is done to it.
- `find_` returns findings. `group_by_` files the same records under a display rule and claims
  no defect. Nothing public is named after pytest.

## Decisions that look like mistakes

- **An N+1 is the same fingerprint from the same whole call stack, more than once.** There is no
  threshold, exemption list or other setting that says which repetitions count. Two callers of
  one helper are two findings. The connection alias is not part of the identity, and a record
  with no stack is never a finding.
- **`group_by_call_site` merges what a finding keeps apart**, which is safe only because it
  claims no defect. Never let the call site into a finding's identity.
- **Nothing fails on a finding.** It appears under a failure that another assertion produced, or
  in the `--n-plus-one` listing. A batched `bulk_create` is reported like any other repetition.
- **Growth rules are exact integer comparisons.** Do not add a tolerance or fit a curve.
- **`QueryRecord` is a public contract**: in `0.x` a field may be added, never removed and never
  given a new meaning.
- **No bound parameters are kept**, only their count, because a runtime middleware would hold
  customer data. That is why a plan is taken when the statement runs, and why a failed `EXPLAIN`
  reports the exception's name without its message.
- **A capture with gaps says so, but plan capture refuses.** One rebuilt from a
  `CaptureQueriesContext` has no stacks and still counts. An empty plan capture would look like
  a healthy one, so `PlanCapture` raises `PlansUnsupported` and the `query_plans` fixture skips.
- **`unanalyzed_relations` does not say whether a table is big enough**: that needs a threshold.
- **No SQL parser.** Statements reach the wrapper with Django's `%s` placeholders, which a
  PostgreSQL grammar rejects.

## Traps in the capture

- `EXPLAIN` goes out on the driver's cursor, `connection.connection.cursor()`. Through
  `connection.cursor()` this package would capture its own `EXPLAIN`, and
  `django_assert_num_queries` would count it.
- `EXPLAIN` runs under a savepoint, because a failed one aborts the transaction, and only inside
  a transaction, because PostgreSQL refuses a savepoint outside one.
- `EXPLAIN ANALYZE` executes the statement, so only one that begins with `SELECT` is explained.
  "Does not begin with `INSERT`" is not enough: a CTE can write.
- A statement on the raw driver connection, or psycopg's `cursor.copy()`, is not captured.
  Django's own log misses it too.
- The plugin reads the log's limit and length just before the test body, so a test that changes
  either does it in a fixture.

## Tests

- **The suite runs with this package's plugin disabled** (`-p no:django_query_contract`).
  pytest imports an entry-point plugin before coverage starts, so with it on, lines that ran are
  reported as missed. `tests/test_plugin.py` runs pytest inside pytest with the plugin on;
  `tests/test_plugin_hooks.py` calls each hook with real pytest objects.
- So `tests/conftest.py` registers the plugin's options without its hooks.
- An inner pytest run must not inherit `COV_CORE_*`: it would write statement data into this
  run's branch data, and the combine fails, at the lowest declared versions only.
- A hook test that uses the database uses the live item, never a second `Config`, which has its
  own pytest-django database blocker and leaves the connection shut.
- The coverage gate runs on SQLite. A new refusal or plan reader must therefore be reachable from
  a vendor string or a payload; the `pretend_postgres` fixture is an alias with no server.
- Two tests at the end of `tests/capture/test_query_capture.py` fill Django's log to its real
  limit. Anywhere else, use the `tiny_query_log` fixture.
- `pytest.TerminalReporter` does not exist in pytest 8.0, the lowest declared version. Take the
  reporter from the plugin manager and annotate it `Any`.

## Releasing

- A merge to `main` publishes only when the version in `version.py` has no tag yet. A release
  is a PR from `release/X.Y.Z` that includes `make release-bump VERSION=X.Y.Z`.
- If the upload or the push of the tag fails, re-run the job. Never push the tag by hand: once
  it exists, a re-run publishes nothing and is green. If a later step fails, do what is missing by
  hand: the GitHub release (`gh release create`), the docs (`mkdocs gh-deploy`), or both.
- PyPI trusts the workflow file `release.yml` and the environment `pypi` by name. Renaming
  either breaks the next release, and no check here fails first.
