# Snowflake CI/CD Pipeline — Semantic Views & Cortex Agents

A production-ready CI/CD pipeline for deploying [Snowflake Semantic Views](https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst/semantic-view) and [Cortex Agents](https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-agent) via Azure DevOps.

## What It Does

```
Developer edits YAML → Push to Azure Repos → Pipeline triggers
    → Validate (dry-run) → Deploy DEV (auto) → Approve → Deploy PROD
```

- **Validate** — Runs `SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML` in dry-run mode (`verify_only=TRUE`) on every push. No objects created — just syntax and schema validation.
- **Deploy to DEV** — Automatically deploys semantic views and agents to the DEV schema after validation passes.
- **Deploy to PROD** — Requires manual approval via Azure DevOps environment gates before promoting to production.

## Repository Structure

```
├── semantic-views/
│   └── ar_invoice_analysis.yaml    # Semantic view definition (environment-templated)
├── agents/
│   └── ar_demo_agent.yaml          # Cortex Agent specification (environment-templated)
├── scripts/
│   ├── deploy.py                   # Deploys semantic views + agents to target environment
│   └── validate.py                 # Validates YAML via dry-run (no objects created)
├── azure-pipelines.yml             # 3-stage pipeline: Validate → DEV → PROD
└── requirements.txt                # Python dependencies
```

## Prerequisites

| Requirement | Details |
|-------------|---------|
| Snowflake account | Any edition (Standard, Enterprise, Business Critical) |
| Azure DevOps | Free organization at [dev.azure.com](https://dev.azure.com) |
| OpenSSL | Pre-installed on Mac/Linux |
| Python 3.11+ | Used by the pipeline agent (configured in `azure-pipelines.yml`) |

## Quick Start

### 1. Snowflake Setup

Run the following in a Snowflake worksheet:

```sql
-- Database and schemas
CREATE DATABASE IF NOT EXISTS CICD_DEMO_DB;
CREATE SCHEMA IF NOT EXISTS CICD_DEMO_DB.DEV;
CREATE SCHEMA IF NOT EXISTS CICD_DEMO_DB.PROD;

-- Sample data
CREATE OR REPLACE TABLE CICD_DEMO_DB.DEV.AR_INVOICES (
  INVOICE_ID VARCHAR(20),
  INVOICE_DATE DATE,
  CUSTOMER_NAME VARCHAR(100),
  BUSINESS_UNIT VARCHAR(50),
  INVOICE_AMOUNT_USD NUMBER(18,2),
  PAYMENT_STATUS VARCHAR(20),
  DAYS_OUTSTANDING NUMBER(10,0)
);

INSERT INTO CICD_DEMO_DB.DEV.AR_INVOICES VALUES
('INV-001', '2026-01-15', 'Acme Corp', 'New Equipment', 125000.00, 'PAID', 0),
('INV-002', '2026-02-01', 'BuildCo Ltd', 'Service', 45000.00, 'PAID', 0),
('INV-003', '2026-02-20', 'Metro Properties', 'Modernization', 320000.00, 'OVERDUE', 95);

CREATE OR REPLACE TABLE CICD_DEMO_DB.PROD.AR_INVOICES AS
SELECT * FROM CICD_DEMO_DB.DEV.AR_INVOICES;

-- Service role and user
CREATE ROLE IF NOT EXISTS CICD_DEPLOY_ROLE;
GRANT USAGE ON DATABASE CICD_DEMO_DB TO ROLE CICD_DEPLOY_ROLE;
GRANT USAGE ON SCHEMA CICD_DEMO_DB.DEV TO ROLE CICD_DEPLOY_ROLE;
GRANT USAGE ON SCHEMA CICD_DEMO_DB.PROD TO ROLE CICD_DEPLOY_ROLE;
GRANT CREATE SEMANTIC VIEW ON SCHEMA CICD_DEMO_DB.DEV TO ROLE CICD_DEPLOY_ROLE;
GRANT CREATE SEMANTIC VIEW ON SCHEMA CICD_DEMO_DB.PROD TO ROLE CICD_DEPLOY_ROLE;
GRANT CREATE AGENT ON SCHEMA CICD_DEMO_DB.DEV TO ROLE CICD_DEPLOY_ROLE;
GRANT CREATE AGENT ON SCHEMA CICD_DEMO_DB.PROD TO ROLE CICD_DEPLOY_ROLE;
GRANT SELECT ON ALL TABLES IN SCHEMA CICD_DEMO_DB.DEV TO ROLE CICD_DEPLOY_ROLE;
GRANT SELECT ON ALL TABLES IN SCHEMA CICD_DEMO_DB.PROD TO ROLE CICD_DEPLOY_ROLE;
GRANT SELECT ON FUTURE TABLES IN SCHEMA CICD_DEMO_DB.DEV TO ROLE CICD_DEPLOY_ROLE;
GRANT SELECT ON FUTURE TABLES IN SCHEMA CICD_DEMO_DB.PROD TO ROLE CICD_DEPLOY_ROLE;
GRANT USAGE ON WAREHOUSE COMPUTE_WH TO ROLE CICD_DEPLOY_ROLE;

CREATE USER IF NOT EXISTS CICD_DEPLOYER
  TYPE = SERVICE
  DEFAULT_ROLE = CICD_DEPLOY_ROLE
  DEFAULT_WAREHOUSE = COMPUTE_WH;

GRANT ROLE CICD_DEPLOY_ROLE TO USER CICD_DEPLOYER;
```

### 2. Key Pair Authentication

Run in your local terminal:

```bash
# Generate private key (unencrypted)
openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out rsa_key.p8 -nocrypt

# Extract public key
openssl rsa -in rsa_key.p8 -pubout -out rsa_key.pub

# Get key body for Snowflake (copy the output)
grep -v "BEGIN\|END" rsa_key.pub | tr -d '\n'
```

Assign to the service user in Snowflake:

```sql
ALTER USER CICD_DEPLOYER SET RSA_PUBLIC_KEY = '<paste key body>';
```

Base64-encode the private key for Azure DevOps (critical — see [Gotchas](#gotchas)):

```bash
cat rsa_key.p8 | base64 | tr -d '\n'
```

### 3. Azure DevOps Setup

**Variable Groups** (Pipelines → Library):

| Group | Variables |
|-------|-----------|
| `snowflake-credentials` | `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`, `SNOWFLAKE_PRIVATE_KEY_RAW` (base64, mark as secret) |
| `snowflake-dev` | `SF_DATABASE=CICD_DEMO_DB`, `SF_SCHEMA=DEV`, `SF_WAREHOUSE=COMPUTE_WH`, `SF_ROLE=CICD_DEPLOY_ROLE` |
| `snowflake-prod` | `SF_DATABASE=CICD_DEMO_DB`, `SF_SCHEMA=PROD`, `SF_WAREHOUSE=COMPUTE_WH`, `SF_ROLE=CICD_DEPLOY_ROLE` |

**Environments** (Pipelines → Environments):
- Create `dev` (no gates)
- Create `prod` (add yourself as approver under Approvals and checks)

### 4. Push and Run

```bash
git remote add origin https://dev.azure.com/<org>/<project>/_git/snowflake-cicd-demo
git push -u origin main
```

Create pipeline: Pipelines → New → Azure Repos Git → Existing YAML → `/azure-pipelines.yml`

### 5. Verify

```sql
SHOW SEMANTIC VIEWS IN SCHEMA CICD_DEMO_DB.PROD;
SHOW AGENTS IN SCHEMA CICD_DEMO_DB.PROD;
-- Both should show OWNER = CICD_DEPLOY_ROLE
```

## How Environment Templating Works

The YAML files use `${DATABASE}` and `${SCHEMA}` placeholders:

```yaml
base_table:
  database: ${DATABASE}
  schema: ${SCHEMA}
  table: AR_INVOICES
```

At deploy time, `deploy.py` substitutes these with the environment-specific values from the variable group (e.g., `CICD_DEMO_DB` + `DEV` or `CICD_DEMO_DB` + `PROD`). One source file deploys to any environment.

## Gotchas

### PEM Key Corruption in Azure DevOps

Azure DevOps secret variables **strip newlines**. A raw PEM key becomes corrupted, causing:

```
ValueError: Unable to load PEM file. MalformedFraming
```

**Fix:** Base64-encode the entire PEM file before storing as a secret. The deploy script auto-detects and decodes:

```python
if not private_key_raw.startswith('-----'):
    private_key_raw = base64.b64decode(private_key_raw).decode('utf-8')
```

### Network Policy with Hosted Agents

Azure DevOps hosted agents use **rotating IPs** (different each run). If your Snowflake account has a network policy, you'll see:

```
Incoming request with IP/Token X.X.X.X is not allowed to access Snowflake
```

**Options:**
- **Production:** Self-hosted agent with a fixed IP
- **Long-term:** Workload Identity Federation (OIDC)

### Object Ownership

`CREATE OR REPLACE` requires ownership. If an object was created by a different role:

```sql
GRANT OWNERSHIP ON AGENT CICD_DEMO_DB.PROD.MY_AGENT
  TO ROLE CICD_DEPLOY_ROLE COPY CURRENT GRANTS;
```

## Extending This Pipeline

- **Evaluation gates** — Run verified queries post-deploy, block promotion if accuracy drops
- **Three environments** (DEV → QA → PROD) — Add a `snowflake-qa` variable group and stage
- **Workload Identity Federation** — Replace stored keys with OIDC tokens
- **Rollback** — On failure, re-deploy the previous Git tag automatically

## License

MIT

## Related

- [Medium Article: How to Build a CI/CD Pipeline for Snowflake Semantic Views and Cortex Agents]([https://medium.com/@amarrtyajana](https://medium.com/@amarrtyajana2512/how-to-build-a-ci-cd-pipeline-for-snowflake-semantic-views-and-cortex-agents-with-azure-devops-adcc0b96fc05))
- [Snowflake Semantic Views Documentation](https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst/semantic-view)
- [Snowflake Cortex Agents Documentation](https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-agent)
