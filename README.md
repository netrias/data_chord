# Data Chord

Data Chord is a data harmonization workflow application that helps data
curators turn CSV, TSV, or XLSX tabular data into reviewed, standardized
datasets. It recommends Bedrock Common Data Element (CDE) mappings and value
changes. The curator reviews those recommendations before export.

The final ZIP file contains the standardized data, the harmonization manifest,
and the column-mapping audit document.

## Choose your path

| Goal | Start here |
| --- | --- |
| Try the complete workflow with sample data | [Run the demo](#run-the-demo) |
| Use an application that my organization hosts | [Use Data Chord](#use-data-chord) |
| Run a tagged version from source | [Run a tagged version from source](#run-a-tagged-version-from-source) |
| Change the application | [Develop Data Chord](#develop-data-chord) |
| Deploy or operate the application | [Deployment options](#deployment-options) |
| Understand the product or code structure | [Product guide](app.md) and [architecture guide](ARCHITECTURE.md) |

## Browser upload verification

For browser uploads, Data Chord verifies the saved file's byte count and SHA-256
checksum against values computed by the browser from the selected file. Uploads
are accepted only when both match. This verifies transfer integrity relative to
the selected file; it does not establish that the source dataset was complete or
correct before upload. File-format and readability checks are separate.

The Stage 1 multipart endpoint requires `file`, `expected_sha256` (64 hexadecimal
characters), and `expected_size_bytes` (a nonnegative integer for the file's bytes,
excluding the multipart envelope). Successful responses include `verification`
with the server-verified `sha256` and `size_bytes`. Missing or malformed fields
return 422, mismatching file fingerprints return 400, and files exceeding the
25 MiB limit return 413. Rejected fingerprints create no workflow or durable
upload artifacts.

Browser verification uses native Web Crypto, so use HTTPS or localhost with a
supported browser. Reload older open upload pages after deploying this contract.
Existing workflows remain readable; files without a verification receipt are
not retrospectively marked verified. The versioned programmatic API has its own
submission contract and is unaffected by this browser endpoint change.

## Run the demo

Choose the demo that matches the work you are doing:

| Command | Use it for | Needs Docker | Reloads working-tree changes |
| --- | --- | --- | --- |
| `just demo-local` | Fast application and design iteration | No | Yes |
| `just demo-docker` | Checking the complete container build | Yes | No |
| `just demo` | Compatibility alias for `demo-docker` | Yes | No |

Both demos open Stage 1 with the same packaged sample file and synthetic
reference data. The sample is already selected and cannot be changed. Use the
normal five stages to review its fixed mappings, correct the remaining
unmatched value, and download the final ZIP file. Neither demo needs an `.env`
file, AWS credentials, Bedrock, or a database service.

### Run directly from the working tree

Install the locked development environment once, then start the local demo:

```bash
just sync
just demo-local
```

The first sync needs read access to the private harmonization library. The
local demo does not install or update packages when it starts. It runs the
current working tree with reload, creates temporary demo data, and removes that
data after all server processes stop. Press `Ctrl+C` to stop it.

### Run the Docker image

The Docker demo needs Docker, `just`, and read access to the private
harmonization library through an existing GitHub CLI sign-in:

```bash
just demo-docker
```

The command builds the current working tree, starts a disposable container,
and opens Stage 1. Docker layer caching keeps repeat builds fast. Press
`Ctrl+C` to stop the demo and remove the container and its workflow data.

Set another host port when port 8000 is in use:

```bash
DATA_CHORD_DEMO_PORT=8010 just demo-local
DATA_CHORD_DEMO_PORT=8011 just demo-docker
```

## Use Data Chord

You do not need to install Data Chord when your organization hosts it. Ask your
deployment owner for the application URL and access instructions.

The application guides you through five stages:

1. Upload a CSV, TSV, or XLSX file. For XLSX files, select the worksheet to use.
2. Review the recommended CDE mapping for each source column.
3. Run value harmonization with the confirmed mapping.
4. Review the results and apply manual value changes when needed.
5. Review the summary and download the final ZIP file.

See the [product guide](app.md) for the full workflow, output contents, and
behavior that affects review decisions.

### Optional Auto-Model downloads

Standard downloads contain the reviewed dataset and available manifest and CDE
mapping JSONs. Deployments using Auto-Model node relationships can opt in to
additional files by setting `DATA_CHORD_ADDITIONAL_EXPORTER=auto_model` in the
application environment. The integration requires the DynamoDB reference
repository and adds `nodes/<node-name>.csv` and `node_suggestions.json`.
The setting is disabled by default and ignored in demo mode.

If an optional export fails, the standard download remains available with
`AUDIT-WARNING.txt` and no partial additional files. Refresh the Review page to
regenerate the ZIP; clicking Download again saves the package already cached
by the browser.

## Run a tagged version from source

This option runs the hosted data profile on your computer. It is for licensed
users who have:

- Git, the [GitHub CLI](https://cli.github.com/), and
  [uv](https://docs.astral.sh/uv/) 0.13.4 or later;
- Python 3.13 or later;
- read access to `netrias/data_chord` and the private
  `netrias/agentic_harmonization` repository;
- AWS credentials that can use the required Amazon Bedrock models, read the
  reference-data table, and read and write the two cache tables; and
- one populated reference-data table and two DynamoDB cache tables. The cache
  tables can start empty.

Authenticate Git, clone the repository, and select a version from the
[repository tags](https://github.com/netrias/data_chord/tags):

```bash
gh auth status
gh auth setup-git
git clone https://github.com/netrias/data_chord.git
cd data_chord
git checkout vX.Y.Z
uv sync --frozen
```

Create the local configuration file. Set the AWS Region and the three DynamoDB
table names in `.env`:

```bash
cp .env.example .env
```

Start the application, then open <http://localhost:8000>:

```bash
uv run uvicorn backend.app.main:app --host localhost --port 8000
```

To update, fetch the tags, select another version, and install its locked
dependencies:

```bash
git fetch --tags
git checkout vX.Y.Z
uv sync --frozen
```

## Develop Data Chord

Development also needs [just](https://github.com/casey/just), Node.js 24 LTS
(24.22.1 or later in the 24.x line), and npm 11.10 or later. Keep your
development branch checked out instead of a version tag. CI uses the exact
Node version in `.nvmrc`; with nvm, run `nvm install` and `nvm use` from the
repository root to match it. Node 25 and later are outside the supported range.

The Node 24.22.1 minimum includes the
[October 2026 security fixes](https://nodejs.org/en/blog/vulnerability/october-2026-security-releases).

Python typechecking uses the npm-managed Basedpyright 1.33.0 on the exact Node
version in `.nvmrc`, rather than a separate Python-packaged Node binary. Run
`just typecheck` or `npm run typecheck:py`; the command asks uv for the project's
Python interpreter, including a custom `UV_PROJECT_ENVIRONMENT`, and fails if
that environment cannot be selected. CodeBuild downloads the same Node release
and verifies its committed SHA-256 before extraction. Update
`config/node-runtime-sha256.txt` whenever the Node pin changes.
After updating an existing checkout, run `just sync` to remove the former Python
checker and its bundled Node from the environment; `uv run` alone can retain
packages that are no longer declared.

CI also runs Astral ty on `src/` and `backend/`. Run the same check locally with
`just typecheck-ty`. Both warnings and errors fail the check.
`ty-baseline.json` records existing diagnostics from the stricter rules.
A baseline entry can also match a replacement diagnostic with the same rule
and span shape in the same file. After fixing a baseline entry, run the check
before refreshing with `uv run --frozen --all-extras ty check --update-baseline`.
`unsound-return` flags code that returns a value with an unknown or dynamic
type where the function promises a concrete type.

From the repository root, install the locked Python and JavaScript dependencies
and create your local configuration:

```bash
just sync
cp .env.example .env
# Set the AWS Region and DynamoDB table names in .env.
just app-reload
```

Run `just --list` to see all shortcuts. These are the main development checks:

| Command | Scope |
| --- | --- |
| `just test` | Python tests |
| `just js-test` | JavaScript unit tests |
| `just lint` | Repository pre-commit checks |
| `just complexity` | Application complexity, branches, and statements |
| `just typecheck` | Python type check with Basedpyright |
| `just typecheck-ty` | Python type check with Astral ty |
| `npm run typecheck` | JavaScript and TypeScript type check |
| `just test-e2e` | Local browser tests |
| `just infra-test` | OpenTofu and deployment-script tests |

Application functions in `src/` and `backend/` must have at most 8 cyclomatic
complexity, 8 branches, and 20 statements. `just complexity` and the pre-commit
checks enforce these limits, including functions with `noqa` comments. Tests
and tooling retain the general lint rules.

Pull requests from forks run the infrastructure tests, JavaScript syntax check,
and JavaScript unit tests. GitHub does not give private dependency credentials
to forks. A maintainer must review an external change before running the Python,
type, lint, security, and browser checks on a branch in this repository.

### Measure browser performance

Run the local performance journey while you develop:

```bash
just perf-e2e
```

Run the deployed journey after the timing code is deployed and you are on the
company VPN. BDF staging is the default target:

```bash
just perf-staging-login
just perf-staging
# Or use a specific URL.
just perf-staging-login https://your-staging-host.example.com
just perf-staging https://your-staging-host.example.com
```

The login command opens a browser. Log in, open Stage 1, and close that browser.
This saves private login state in `.auth/bdf-staging.json`. The directory is
ignored by Git. Never commit, share, or attach this file. Failed remote runs can
also contain private application data in traces and screenshots. Keep all
Playwright output private. Set `PERF_STORAGE_STATE_PATH` to use another private
state file.

Set `PERF_REMOTE_ROWS=50` to change the generated CSV row count.
Each journey uses three fresh-browser samples and ten warm-browser samples by
default. Set `PERF_COLD_RUNS` or `PERF_WARM_RUNS` to change those counts. The
Playwright result contains `performance-report.json`; set `PERF_REPORT_PATH` to
also write the report to a specific local path. A cold sample means a fresh
browser context against the same completed workflow. It does not restart the
deployed service.

## Deployment options

Data Chord supports three deployment offers:

| Offer | Use this offer when | Data Chord provides |
| --- | --- | --- |
| Portable container | You own the container platform and want local SQLite reference data | One application image |
| Customer platform | You own the application platform and authentication | An AWS S3 and DynamoDB data plane |
| Full AWS | You want Data Chord to create the full application stack | ECS Fargate, load balancing, Cognito, storage, logs, and build resources |

The [deployment guide](DEPLOYMENT.md) contains the requirements and procedures
for all three offers. The [infrastructure guide](infra/README.md) defines AWS
resource ownership and deployment safety rules.
