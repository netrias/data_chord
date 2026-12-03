# Deploy Data Chord

Data Chord has three deployment offers:

| Offer | Data profile | Data Chord creates | Customer creates |
| --- | --- | --- | --- |
| Portable | `portable` | One container image | Compute, one `/data` volume, network, TLS, and access control |
| Customer platform | `hosted` | Workflow S3 storage and three DynamoDB tables | Registry, compute, network, TLS, authentication, logs, and workload roles |
| Full AWS | `hosted` | The complete AWS application stack | The account foundation and external prerequisites |

Portable does not use the foundation repository. Customer platform and full
AWS use the state bucket and deployer role from the foundation handoff. Do not
use customer platform and full AWS for the same target and stage.

## Portable container

Use this offer when the customer owns the container platform and wants to keep
reference data and workflow files on one persistent volume.

The portable profile needs one Docker image, one persistent `/data` volume,
and AWS credentials that can call the required Bedrock models. The customer
owns TLS, authentication, and network access to the container.

Run exactly one container replica with one Uvicorn worker. Portable workflow
files and locks do not support concurrent application processes.

### Get the image

Use an image for an exact, reviewed Git commit. The application provider can
supply this image. To build it from source instead, check out the reviewed
commit and run:

```bash
git checkout <full-git-commit>
GITHUB_TOKEN=$(gh auth token)
export GITHUB_TOKEN
docker buildx build --pull --no-cache \
  --secret id=github_token,env=GITHUB_TOKEN \
  --tag data-chord:<full-git-commit> \
  --load .
```

The GitHub account must have read access to the private
`netrias/agentic_harmonization` repository. The token is a build secret and is
not stored in an image layer.

### Load reference data

Load an approved reference-data export into the volume before the first run:

```bash
# macOS
shasum -a 256 approved-reference-data.json

# Linux
sha256sum approved-reference-data.json
```

Compare the result with the approved digest. Then copy that digest into the
load command:

```bash
docker run --rm \
  --mount type=volume,src=data-chord,dst=/data \
  --mount type=bind,src="$(pwd)/approved-reference-data.json",dst=/import/reference.json,readonly \
  data-chord:<full-git-commit> \
  python -m scripts.reference_data load-sqlite \
    --input /import/reference.json \
    --expected-sha256 <approved-sha256> \
    --database /data/standards.sqlite
```

### Run on your own machine

On AWS, use a workload role. Run the application with the same volume:

```bash
docker run --rm \
  --mount type=volume,src=data-chord,dst=/data \
  --env DATA_CHORD_PROFILE=portable \
  --env DATA_CHORD_WORKFLOW_STORAGE_LIMIT_GB=10 \
  --env AWS_REGION=us-east-2 \
  --publish 127.0.0.1:8000:8000 \
  data-chord:<full-git-commit>
```

The AWS SDK uses its standard credential chain. For local Docker testing, use
short-lived credentials from the host:

```bash
docker run --rm \
  --mount type=volume,src=data-chord,dst=/data \
  --env DATA_CHORD_PROFILE=portable \
  --env DATA_CHORD_WORKFLOW_STORAGE_LIMIT_GB=10 \
  --env AWS_REGION=us-east-2 \
  --env AWS_ACCESS_KEY_ID \
  --env AWS_SECRET_ACCESS_KEY \
  --env AWS_SESSION_TOKEN \
  --publish 127.0.0.1:8000:8000 \
  data-chord:<full-git-commit>
```

Do not put credentials in the image.

### Share one portable installation with signed-in users

Use the reviewed image digest, the approved catalog JSON and its SHA-256, and
[`compose.portable.yaml`](compose.portable.yaml). A team can use one container and
one `/data` volume. Data Chord stores a workflow under the account that uploaded
it and checks that account on every workflow read or write.

1. Create a dedicated Docker bridge with `docker network create data-chord-proxy`.
   Connect only the app and your HTTPS login proxy to this bridge. Point your
   proxy to `http://app:8000` on the bridge. Publish only the proxy. The app
   needs outbound connectivity to Bedrock through the bridge.
2. Configure the proxy to require login, discard any incoming
   `X-Data-Chord-User-ID`, and set one value from the authenticated account.
   Use a stable ID such as `sso:company:<subject>`, scoped to the identity
   provider, and use the same ID across sessions. Reserve `local-user`,
   `programmatic-api`, and `programmatic-org:` for Data Chord. Turn off shared
   caching of authenticated workflow responses. Keep the app port inaccessible
   to clients and the Docker host and volume under administrator control.
3. Supply a runtime workload role or export short-lived AWS credentials as in
   the previous example. Set `DATA_CHORD_IMAGE` to the digest-pinned image
   reference. Pick an unused Compose project name to create a fresh volume.
   Use that name for both the catalog import and startup:

   ```bash
   export DATA_CHORD_IMAGE='registry.example.com/data-chord@sha256:<image-digest>'
   export DATA_CHORD_CATALOG_SHA256='<approved-catalog-sha256>'
   docker compose --project-name data-chord-team -f compose.portable.yaml run --rm --no-deps \
     --volume "$PWD/approved-reference-data.json:/import/reference.json:ro" app \
     python -m scripts.reference_data load-sqlite \
       --input /import/reference.json --expected-sha256 "$DATA_CHORD_CATALOG_SHA256" \
       --database /data/standards.sqlite
   docker compose --project-name data-chord-team -f compose.portable.yaml up -d
   ```

If you switch from shared identity, export the workflows you need first, then
keep the old volume offline. Those workflows belong to the shared owner.
Users of the new instance share the workflow disk quota and job limit. The
default allows one active harmonization job at a time.

#### Verify isolation with two accounts

1. In separate signed-in browser sessions, upload two distinct synthetic CSVs.
   Harmonize them one at a time. Reopen each result and verify that the ZIP
   contains the right file's data. Sign out and back in once to check that the
   account can still open its workflow.
2. In each owner's browser, record the workflow ID, job ID, and successful
   requests from the Network panel. Save a review edit and reload Stage 4 to
   get the current ETag from the `POST /stage-4/rows` response.
3. In each direction, open the other account's workflow URL and repeat the
   requests below from that browser session, using the owner's IDs and valid
   payloads. Expect `403 Forbidden` with no workflow data or file bytes for each
   request. The Stage 4 or 5 page can load its shell before requesting data.

   | Check | Request |
   | --- | --- |
   | Restore upload and analysis | `GET /stage-1?file_id=<id>&reselect_model=true`, `GET /stage-1/analysis/<id>` |
   | Read review rows | `POST /stage-4/rows` |
   | Read the summary and export | `POST /stage-5/summary`, `POST /stage-5/review`, `POST /stage-5/download` |
   | Change a review edit | `POST /stage-4/overrides` with the owner's valid edit payload and current `If-Match` ETag |

   For the standalone summary and download requests, send JSON with the
   `file_id`. Use the other account's session credentials and try changing a
   saved correction to a different valid value. After the denied edit, reload
   as the owner and confirm the saved value is intact.
4. Verify that a signed-out browser is sent to login and that the client
   network cannot reach the app port directly. From the proxy network, a
   protected app route without a valid identity should return `401`. Verify
   that the proxy still uses the signed-in account when the client supplies
   its own identity header.

### Use local harmonization models

Local harmonization is a separate method from agentic harmonization. The image
must be built with `--build-arg DATA_CHORD_INCLUDE_LOCAL_INFERENCE=true`. This
keeps the large Torch and NVIDIA libraries out of images that use only agentic
harmonization. Use the same checked build command above with this one additional
argument.

The local-model image
contains `/app/config/local_models.json`. Edit `config/local_models.json` in the
repository and build a new image when model assignments or inference settings
change. Put only the large model directories on the mounted `/models` volume.
The model path in the JSON file is relative to `/models` and is also its identity:

```json
{
  "models": [
    {
      "path": "gpt2-cell-type-v1",
      "cdes": ["cell_type"],
      "batch_size": 8,
      "strong_confidence": 0.9
    },
    {
      "path": "biobert-disease-v1",
      "cdes": ["human_diseases", "medical_history"],
      "batch_size": 16,
      "strong_confidence": 0.85
    }
  ]
}
```

Use the exact CDE keys from the standard. One CDE can use only one model. One
model can own many CDEs. The application finds the model type from its Hugging
Face configuration. GPT-2 and BERT sequence-classification exports are
supported. Their output labels must be exact permissible values. A model can
also contain the `NO_MATCH` label. Batch size and the threshold for a strong
match can differ for each model.

Each model receives one string in this exact form:

```text
CDE: <CDE key>
Source value: <uploaded value>
```

The model training input must use the same form. A model trained with a different
input form can load correctly but return incorrect results.

Mount the same directory and set one variable when the application runs:

```bash
docker run --rm \
  --mount type=volume,src=data-chord,dst=/data \
  --mount type=bind,src="$(pwd)/models",dst=/models,readonly \
  --env DATA_CHORD_PROFILE=portable \
  --env DATA_CHORD_HARMONIZATION_METHOD=local \
  --env AWS_REGION=us-east-2 \
  --publish 127.0.0.1:8000:8000 \
  data-chord:<full-git-commit>
```

All mounted model files must be readable by the image's non-root `appuser`.

Before delivery, run `just verify-local-inference-container`. This builds both
image forms and runs a complete local-model job with generated GPT-2 and BERT
models. It does not use Bedrock or store test models in the repository.

The application converts the complete JSON file to typed configuration and
checks every model directory at startup. During Stage 3 it groups all terms for
the same model, loads that model once, runs the group, and releases the model
before it loads the next one. Local mode does not fall back to Bedrock. A CDE
without a model assignment causes the harmonization job to fail.

Portable workflow files are temporary. After a successful upload, the app
checks workflow storage in the background. At 80% of
`DATA_CHORD_WORKFLOW_STORAGE_LIMIT_GB`, it removes the least recently accessed
workflows until use is at or below 70%. A workflow accessed during the last 24
hours is not removed. The default limit is 10 GB. Cleanup does not remove
`/data/standards.sqlite`.

Run the same `load-sqlite` command to add a new standard version. To correct an
existing model version, add `--replace-existing`. Replacement is
transactional. New reference-data reads use the correction immediately. A
completed harmonization keeps its saved permissible-value snapshot. Rerun
harmonization to apply the correction to an existing workflow.

## Customer-platform deployment

Use this offer when the end provider already owns its application platform and
authentication system.

### AWS resources created

The customer-platform OpenTofu root creates exactly five managed AWS
resources. They use only two AWS services:

- Amazon S3: one private workflow bucket and its public-access block.
- Amazon DynamoDB: one reference and permissible-values table, one
  harmonization-cache table, and one CDE-recommendation-cache table.

It does not create IAM roles or policies, ECR, ECS, EC2, Lambda, VPC resources,
load balancers, API Gateway, Route 53, ACM, Cognito, Secrets Manager,
CodeBuild, or CloudWatch log groups. It outputs policy JSON. The customer can
attach this JSON to customer-owned roles.

### Plan and deploy the data plane

Create the foundation first. Use its schema-v2 handoff file directly:

```bash
AWS_PROFILE=example-admin just customer-plan \
  example staging ../datachord-infrastructure/.plans/example-foundation-handoff.json

AWS_PROFILE=example-admin just customer-deploy \
  example staging ../datachord-infrastructure/.plans/example-foundation-handoff.json
```

The state key is
`datachord/example/staging/customer-platform/tofu.tfstate`. The deploy command
stops if full-deployment state exists at
`datachord/example/staging/tofu.tfstate`.

After deployment, read the saved
`.plans/example-staging-customer-platform-outputs.json` file. It contains:

- `runtime_environment`: the complete non-secret container configuration;
- `runtime_data_policy_json`: S3 and DynamoDB access for the workload role;
- `bedrock_policy_json`: optional Bedrock Mantle access; and
- `reference_loader_policy_json`: write access for a separate data-loader role.

### Host and run the image

The end provider should host the image in a registry that its compute platform
can read. In AWS, use a customer-owned ECR repository. Kubernetes can also use
a customer-owned private OCI registry. The registry does not need network
access to S3 or DynamoDB. The running workload needs that access.

Build the exact reviewed commit and push it to the customer registry:

```bash
GITHUB_TOKEN=$(gh auth token)
export GITHUB_TOKEN
docker buildx build --pull --no-cache \
  --secret id=github_token,env=GITHUB_TOKEN \
  --tag 123456789012.dkr.ecr.us-east-2.amazonaws.com/data-chord:<full-git-commit> \
  --push .
```

Use short-lived registry credentials. The token is a build secret and must not
be stored in an image layer.

Run one container replica with one Uvicorn worker. The customer must provide:

- a workload role with the output policies;
- network routes or private endpoints for S3, DynamoDB, STS, and required
  Bedrock services;
- writable temporary storage;
- TLS, request limits, logs, monitoring, and restart behavior; and
- an authentication proxy that removes any client-supplied
  `X-Data-Chord-User-ID` header, authenticates the request, and sets exactly
  one trusted header value. The value must be a stable, immutable subject, not
  an email address or display name.

The container must accept inbound application traffic only from this proxy. A
client must not have any direct network path to the container.

The application uses `DATA_CHORD_IDENTITY_SOURCE=trusted_proxy`. It rejects a
missing, blank, duplicate, comma-separated, or control-character identity.
Only `/healthz` works without identity.

The customer owns S3 backup and recovery. The two durable DynamoDB tables use
point-in-time recovery and deletion protection. The CDE cache uses expiry and
can be rebuilt.

Load and verify the approved reference data with the command in section 6
before you expose the service. Use a separate customer-owned loader role and
the table name from `runtime_environment`.

## Full AWS deployment

The rest of this guide describes the full AWS offer. It uses one complete
example so that you can see each file name and command.

The example uses:

| Name | Example value |
| --- | --- |
| Foundation target | `example` |
| Application stage | `staging` |
| AWS Region | `us-east-2` |
| Operator AWS profile | `example-admin` |
| Application URL | `data-chord-staging.apps.example.org` |

Replace these values with the values for your environment.

## 1. Prepare AWS

Create the AWS foundation first. Follow the
[foundation deployment guide](https://github.com/netrias/datachord-infrastructure/blob/main/DEPLOYMENT.md).
Keep the handoff file in the foundation repository:

```text
.plans/example-foundation-handoff.json
```

Prepare these account resources before the first application plan:

- A public Route 53 hosted zone with working DNS delegation. The example uses
  `apps.example.org`.
- A Secrets Manager secret named `data-chord/build/github-app`. Its JSON value
  must contain `app_id`, `installation_id`, and `private_key`. The GitHub App
  must have read access to `netrias/data_chord` and the private `netrias/agentic_harmonization`
  repository. The build also downloads the public `netrias/netrias_client`
  repository. Follow the AWS
  [secret creation procedure](https://docs.aws.amazon.com/secretsmanager/latest/userguide/create_secret.html)
  and select **Other type of secret**.
- A Secrets Manager secret for the programmatic API key. Store one random plain
  string with at least 32 characters. Do not store JSON. Use the default
  AWS-managed Secrets Manager encryption key. The example name is
  `data-chord/staging/programmatic-api-key`.
- Access to GPT-5.6 Luna in the account's default Bedrock Mantle project, with
  enough inference quota for Data Chord.
- An AWS profile that can assume the `deployer_role_arn` in the foundation
  handoff.

The GitHub App secret lets the checked worker fetch the exact Data Chord source
and install the private dependency. ECS reads the API
key secret when it starts the application. Do not put a credential or secret
value in an environment file.

### Organization API keys

Set `programmatic_api_key_registry_secret_name` on an environment to load a
second AWS Secrets Manager secret alongside the existing API key. Its JSON
contains a `signing_key` (32 random bytes encoded as lowercase hex) and a
`keys` array. Each entry contains `organization_id`, `key_id` (both opaque,
32-character lowercase hex IDs), and `key_sha256` (the lowercase SHA-256 of
the issued API key). Generate each issued key from at least 32 random bytes.
Keep the original plaintext credential and its existing secret in place.

Keep the organization name, its stable ID, and each issued key's ID and
secret in the approved password vault. Copy only fingerprints and IDs to the
registry. Logs include the organization ID and key ID for authenticated API
requests. Use the request ID to correlate application events. Legacy callers
are labeled `legacy` and retain access to the workflows they already own.
The container's structured request log omits query strings. Treat existing
private load balancer access logs as sensitive because they can include signed
artifact URLs before those URLs expire.

To rotate a key, add a new entry with the same organization ID and a fresh
key ID, roll the ECS tasks, and verify access to an existing job with the
new key. Remove the old entry and roll the tasks again. Retired keys and
their signed artifact links stop working after the old tasks have drained.
Keep each organization ID stable and never reuse a retired key ID.

### Local access to staging AWS services

A local `just app` against staging uses the staging application task role.
People reach it through a role chain:

```text
person -> developer role (private infrastructure repo) -> staging task role
```

The optional `local_developer_role_arn` field in a staging environment file
names the developer role. The deployment adds one trust statement that lets
that role assume the task role. Without the field, the task role trusts ECS
tasks only. Only staging accepts the field. The task execution role always
trusts ECS tasks only.

The private infrastructure repository owns the developer role and the list of
people who can assume it. Deploy that role first. IAM rejects a trust policy
that names a role that does not exist. A role chain session lasts at most one
hour.

Do not edit the task role trust in AWS by hand. The next deployment replaces
it. To revoke local access for everyone, remove the field and deploy the new
plan. To change who has access, change the developer role in the private
repository. IAM binds the trust to the role's internal ID. If the private
repository deletes and recreates the developer role, deploy Data Chord again.

## 2. Install the deployment tools

The CodeBuild project uses `NO_SOURCE`. Its inline bootstrap downloads public
CA data and verifies its reviewed SHA-256 before using it. The separate
read-only checker rejects both distrusted roots from DLA-4845-1 and malformed
trust data. Preparation writes a new store and checks it
again. The bootstrap selects it through explicit tool environment variables and
restarts Docker with the same store. The image-owned store remains unchanged.
A failed audit stops before the new store is selected.

Only after these checks does the worker retrieve the GitHub App token and fetch
the exact full commit from `APP_SOURCE_COMMIT`. Custom installers, private
dependencies, and the image build follow. curl, Git, AWS CLI, Python, and Docker
use the checked trust. The canonical checker runs again from the checked-out
source. This protects application source and build credentials; it does not
attest AWS-managed provisioning or service-role credentials.

Install Git, the GitHub CLI, Python 3.13 or later,
[uv](https://docs.astral.sh/uv/) 0.13.4 or later, [just](https://github.com/casey/just), the AWS
CLI, and OpenTofu 1.10 or later.

Your GitHub account needs read access to Data Chord and
`netrias/agentic_harmonization`. The install also downloads the public
`netrias/netrias_client` repository. Then run:

```bash
git clone https://github.com/netrias/data_chord.git
cd data_chord
gh auth status
gh auth setup-git
uv sync --frozen
```

If `gh auth status` fails, run `gh auth login` and try again. Keep the committed
lock file during deployment. Do not update dependency versions.

## 3. Add the environment file

Create this file for the example:

```text
environments/example/staging.json
```

Copy six values from the foundation repository's
`.plans/example-foundation-handoff.json` file:

| Handoff field | Environment field |
| --- | --- |
| `account_id` | `account_id` |
| `region` | `region` |
| `state_bucket_name` | `state_bucket_name` |
| `deployer_role_arn` | `deployer_role_arn` |
| `application_role_boundary_arn` | `application_role_boundary_arn` |
| `application_role_path` | `application_role_path` |

Add the domain, hosted zone, repository, and secret names. The complete file
looks like this:

```json
{
  "account_id": "123456789012",
  "region": "us-east-2",
  "state_bucket_name": "example-datachord-state-123456789012-us-east-2",
  "deployer_role_arn": "arn:aws:iam::123456789012:role/foundation/example-datachord-deployer",
  "application_role_boundary_arn": "arn:aws:iam::123456789012:policy/example-datachord-application-role-boundary",
  "application_role_path": "/application/",
  "domain_name": "data-chord-staging.apps.example.org",
  "hosted_zone_name": "apps.example.org",
  "application_repository_url": "https://github.com/netrias/data_chord.git",
  "github_app_secret_name": "data-chord/build/github-app",
  "programmatic_api_key_secret_name": "data-chord/staging/programmatic-api-key"
}
```

The file accepts only these eleven fields. The domain must add one lowercase DNS
label to the hosted zone. The repository URL must be an HTTPS URL that ends in
`.git` and contains no credential.

Validate the file without AWS access:

```bash
python3 infra/scripts/environment.py validate environments/example/staging.json example staging
```

The deployment stores OpenTofu state at
`datachord/example/staging/tofu.tfstate`.

## 4. Commit and plan

The deployment builds the exact Git commit that you push. Use a clean worktree.
Commit the environment file first:

```bash
git add environments/example/staging.json
git commit -m "Add example staging environment"
git push --set-upstream origin HEAD
```

Create the plan:

```bash
AWS_PROFILE=example-admin just plan example staging
```

This command validates the environment and foundation. It then shows the AWS
resource changes and saves `.plans/example-staging.json`. It does not build an
image or change application resources.

Read every change. Stop if the plan contains an unexpected resource, deletion,
or replacement.

## 5. Deploy

Deploy the same commit and environment file:

```bash
AWS_PROFILE=example-admin just deploy example staging
```

There is no confirmation prompt. The command applies the build resources, tests
and builds the exact commit in CodeBuild, applies the application plan, and
waits for healthy ECS and load-balancer targets. The image tag is the full Git
commit.

For BDF staging, the application plan uses the exact digest from ECR. The
deploy checks that digest before changing the running app, even when it reuses
an existing image. It waits for a complete scan and starts a new scan when the
last one is missing or more than 24 hours old. A critical finding or unusable
scan blocks deployment. High findings are reported for release review.

If the command changes AWS and then stops, run
`AWS_PROFILE=example-admin just plan example staging` again before you retry
the deployment.

## 6. Load reference data

The deployment creates an empty reference-data table. Data Chord cannot run a
workflow until standards data is published. Auto-Model owns DynamoDB publication;
Data Chord provides the runtime reader for flat schema-2 CDE rows. Auto-Model
must publish the flat CDE rows before Data Chord can read the standards table.
Data Chord no longer provides `export` or `sync` commands for this DynamoDB table.
Schema-2 publications may omit their node list and CDE node relationships.
Data Chord derives an omitted node list from the relationships and treats omitted
relationship lists as empty when it checks the publication digest. Existing
sealed schema-2 publications remain readable as published.

## 7. Invite a user and test one workflow

After you have approval to add a user, invite one Cognito user:

```bash
AWS_PROFILE=example-admin infra/scripts/invite-cognito-user.sh \
  example staging user@example.org
```

Open the application URL printed by the deployment. Sign in with the temporary
password, then:

1. Upload a small CSV, TSV, or XLSX file.
2. Select a model and review the column mappings.
3. Run harmonization and review the results.
4. Download and open the final ZIP file.

This workflow checks more than the web health check. It checks reference data,
Bedrock, durable storage, and download generation.

## Use another target or stage

Use the foundation target as the environment directory name. The stage must be
`dev`, `qa`, `staging`, or `prod`. Replace `example`, `staging`, the profile,
Region, domain, ARNs, bucket, and table name in the examples above.

The foundation supports commercial AWS and AWS GovCloud. The current Data Chord
application deployment supports commercial AWS only because its Application
Load Balancer uses Cognito authentication.

## Adopt the existing BDF production deployment

BDF production uses the full AWS offer. It retains its existing shared VPC,
subnets, ALB, Cognito users, certificate, registry, and workflow bucket.
`environments/bdf/prod.json` records the non-secret resource identifiers.
The optional `existing_network` input selects this existing network; other
environments continue to create their own VPC. The application owns its task
and ALB security groups and preserves the additional client on the shared
Secrets Manager endpoint. It does not manage the shared VPC or subnets.

After the one-time state and data migration, routine production releases use:

```bash
AWS_PROFILE=strides just plan bdf prod
AWS_PROFILE=strides just deploy bdf prod
```

The initial migration must preserve the existing Cognito pool and user subjects.
Back up the versioned legacy infrastructure state within AWS, then transfer
its ownership to `datachord/bdf/prod/tofu.tfstate` in the foundation state bucket.
Retire the legacy deployment entry point. Adopt the existing ALB log bucket,
delivery policy, public-access block, and 30-day expiration at the addresses
defined in `infra/access-logs.tf`. Run `tofu import` once for the existing bucket
and each of its three configurations before reviewing the full plan. Routine
deployments need no import commands. Require no replacement or log-policy change.
In a full deployment, workflow versioning is suspended to stop future history; S3's default SSE-S3
encryption remains active. The foundation state bucket keeps versioning. In a customer-platform deployment, the customer controls workflow bucket versioning. An upgrade relinquishes any previous versioning resource in state without changing the bucket setting.
Remove obsolete ALB bypass rules before exposing the
new application. Keep unrelated clients on shared endpoint security groups.
Review all resource moves and require no VPC, ALB, Cognito, certificate, bucket,
registry, or security-group replacement before the normal deploy.

Create the named production programmatic API key secret as described in
section 1. Load approved reference data into the new production reference
table using section 6. The two caches begin empty. Before cutover, stop new
writes, let active jobs finish, and copy the existing workflow objects within
S3 from `prod/` to `datachord/bdf/prod/`. Preserve every workflow ID, owner
subject, metadata file, edit, job, and export. Check source and destination
object identities before resuming writes. Retire the original prefix only
after the migrated workflows pass the current app's readers and live checks.

Verify the exact running image, login, CSV and XLSX workflows, edits, downloads,
old-workflow reopening, and cross-user access denial. A successful ECS health
check alone does not verify this migration.


During shutdown the job service gives cancelled workers five seconds to finish. A synchronous
provider can continue using its private files after that wait. The worker releases them when the
provider returns. A forced container stop ends the process and its ephemeral storage. An accepted
job interrupted before publication is recoverable through the existing lease-expiry path.
