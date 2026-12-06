# Helpdesk KB Draft Pipeline

CS432/CY-421 Cloud Computing final project, Fall 2026 · Liam Murphy · Sacred Heart University

A cloud-native REST API on Azure Functions (Python 3.12) that stores help desk **tickets** and a **drafts** review queue in Azure SQL Database. When the same category of problem keeps getting closed with no knowledge-base article behind it, `PATCH /api/drafts/validate` drafts an article stub into the queue, and a technician triages, rewrites and approves it. The same call flags drafts that have been pending for more than two days as `stale = 1`.

The API key lives in Azure Key Vault. The API reads it with `DefaultAzureCredential` and its managed identity, and a scheduled Logic App reads it with its own managed identity before calling the validation endpoint. Application Insights and the Azure Dashboard `FinalProject-LiamMurphy` monitor the deployment.

All data in this repository and in the screenshots is seeded test data. No real SHU ticket data is used.

- **Deployed base URL:** https://liam-helpdesk-final-2026-ddb3dzhsg6febcfm.northcentralus-01.azurewebsites.net
- **Final report:** submitted separately to the instructor (Word/PDF). It is kept out of this public repository because its access-control screenshots show the instructor's account.
- **Shared Azure Dashboard (read-only):** https://portal.azure.com/#@mail.sacredheart.edu/dashboard/arm/subscriptions/892f0b42-d854-45f4-bb72-6f7112c74c1d/resourcegroups/rg-cs432-final/providers/microsoft.portal/dashboards/9160d000-8ea5-41c9-ac51-58e1147faa88
- **Azure DevOps work items:** https://dev.azure.com/murphyl12/helpdesk-kb-pipeline/_workitems

## Architecture

![Architecture diagram](docs/architecture.png)

### Labelled flows

| \#  | From → to                                           | What travels                                                                                                   | Flow             |
|-----|-----------------------------------------------------|----------------------------------------------------------------------------------------------------------------|------------------|
| ①   | Client → API                                        | HTTPS request with the x-api-key header                                                                        | API request      |
| ②   | Logic App → Key Vault                               | Get secret helpdesk-api-key, signed in with the Logic App's managed identity                                   | Secret retrieval |
| ③   | Logic App → API                                     | PATCH /api/drafts/validate, with the value from ② in x-api-key                                                 | API request      |
| ④   | API → Key Vault                                     | DefaultAzureCredential and the Function App's managed identity read helpdesk-api-key and sql-connection-string | Secret retrieval |
| ⑤   | API ↔ Azure SQL                                     | Parameterized reads and writes; each validation run's changes commit as one transaction                        | Data changes     |
| ⑥   | API → Application Insights                          | Requests, custom events, SQL dependencies, exceptions and log traces                                           | Monitoring       |
| ⑦   | Logic App → Office 365 Outlook                      | Success or failure email with the status code, the API's response and the run ID                               | Notification     |
| ⑧   | App Insights, SQL, Key Vault, Logic App → Dashboard | Platform metrics for four tiles, plus one KQL query over customEvents                                          | Monitoring       |

### Azure resources

| Component        | Azure resource                                                                    | Role                                                                               |
|------------------|-----------------------------------------------------------------------------------|------------------------------------------------------------------------------------|
| API              | Function App liam-helpdesk-final-2026 (North Central US)                           | 12 HTTP endpoints; each checks x-api-key before anything else                      |
| Persistent store | Azure SQL Database helpdeskdb on server liam-helpdesk-sql-2026 (Belgium Central)  | The tickets and drafts tables                                                      |
| Secrets          | Key Vault liam-helpdesk-kv-2026 (Azure RBAC model)                                | The API key and the SQL connection string; no secret lives in app settings or code |
| Automation       | Logic App liam-helpdesk-validate-2026 (Consumption)                               | Calls the validation endpoint daily at 2:00 AM Eastern, or on demand               |
| Monitoring       | Application Insights, linked to the Function App                                  | The API's telemetry                                                                |
| Dashboard        | FinalProject-LiamMurphy                                                           | Five labelled tiles, shared read-only with the instructor                          |
| Notification     | School Outlook inbox (Office 365 Outlook connector, SHU account)                   | Receives the success and failure emails                                            |

Everything runs in resource group `rg-cs432-final`. The SQL server is in Belgium Central because the student subscription's region policy and SQL capacity blocked US regions; the other resources are in North Central US.

## Repository layout

| Path | What it is |
| --- | --- |
| `function_app.py` | Ticket endpoints; registers the drafts blueprint |
| `drafts_api.py` | Blueprint: `PATCH /api/drafts/validate`, `GET/PUT/DELETE /api/drafts/{id}`, `GET /api/drafts`, `GET /api/stats` |
| `db.py` | Azure SQL data layer: pyodbc, parameterized queries, one transaction per request |
| `api_common.py` | API key check (`hmac.compare_digest`), JSON and error responses, body parsing |
| `vault.py` | Key Vault reads through `DefaultAzureCredential`, cached per warm instance |
| `telemetry.py` | `track_event()` for Application Insights custom events |
| `requirements.txt` | Python dependencies |
| `host.json` | Azure Functions host settings |
| `local.settings.example.json` | Sample local settings, placeholders only |
| `sql/schema.sql` | Creates the `tickets` and `drafts` tables and their indexes |
| `docs/` | Architecture diagram (`architecture.png`) |

`local.settings.json` holds real local settings and is excluded by `.gitignore`.

## Setup

### Prerequisites

- Python 3.12, Azure Functions Core Tools v4, Azure CLI, VS Code with the Azure Functions extension
- An Azure subscription with: an Azure SQL Database, a Key Vault (Azure RBAC permission model), a Python 3.12 Function App (Flex Consumption) with a system-assigned managed identity, and Application Insights linked to the Function App

### Azure configuration

1. **Database:** open the database in the Azure portal → **Query editor**, sign in, and run `sql/schema.sql`. On the SQL server's **Networking** page, add a firewall rule for your IP and allow Azure services and resources to access the server.
2. **Key Vault secrets:** create `helpdesk-api-key` (the key clients send) and `sql-connection-string` (the ODBC connection string for the database).
3. **Access:** give the Function App's managed identity the **Key Vault Secrets User** role on the vault. Give your own account the same role for local runs.
4. **App settings** on the Function App: `KEY_VAULT_URL` = `https://<your-vault-name>.vault.azure.net/` and `PYTHON_APPLICATIONINSIGHTS_ENABLE_TELEMETRY` = `true`. No key or connection string goes in app settings.

### Run locally

```powershell
git clone <this repository's URL>
cd helpdesk-kb-pipeline
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy local.settings.example.json local.settings.json   # then set KEY_VAULT_URL
az login                                               # DefaultAzureCredential uses this login locally
func start
```

### Deploy

From VS Code: **Azure** panel → right-click the Function App → **Deploy to Function App**. Or from a terminal in the project folder:

```powershell
func azure functionapp publish liam-helpdesk-final-2026
```

### Logic App

A Consumption Logic App, `liam-helpdesk-validate-2026`: **Recurrence** (daily, 2:00 AM Eastern) → **Azure Key Vault: Get secret** `helpdesk-api-key` with its managed identity, Secure Inputs and Outputs on → **HTTP** `PATCH https://liam-helpdesk-final-2026-ddb3dzhsg6febcfm.northcentralus-01.azurewebsites.net/api/drafts/validate` with the `x-api-key` header set to the secret's value, Secure Inputs and Outputs on → **Condition** status code = 200, set to run after success, failure or timeout → success or failure email through **Office 365 Outlook** to the SHU mailbox. Its managed identity holds only **Key Vault Secrets User** on the vault.

## API reference

### Basics

- **Base URL:** https://liam-helpdesk-final-2026-ddb3dzhsg6febcfm.northcentralus-01.azurewebsites.net

- **Authentication:** every endpoint, including validation, requires the header x-api-key. The key is stored in Key Vault as helpdesk-api-key and is never sent in the URL or body.

- **Format:** JSON in and out. Ids are server-generated UUIDs. Timestamps are ISO 8601 in UTC with the Z zone marker, for example 2026-12-04T07:00:00Z.

- **Errors:** {"error": "\<message\>"}, plus a details list when there is more than one thing to report.

- **Check order:** key (401), then body (400), then whether the record exists (404), then the draft state rules (409).

### Status codes

| Code                      | When                                                                                                |
|---------------------------|-----------------------------------------------------------------------------------------------------|
| 200 OK                    | A read, update, delete, review or validation succeeded                                              |
| 201 Created               | A ticket was saved; the body is the ticket with its server-set id                                   |
| 400 Bad Request           | The body or a query value broke a field rule; details lists every problem                           |
| 401 Unauthorized          | x-api-key missing (Missing API key. Send it in the 'x-api-key' header.) or wrong (Invalid API key.) |
| 404 Not Found             | No ticket or draft has that id, including ids that aren't UUIDs                                     |
| 409 Conflict              | An illegal draft transition, or the draft changed during the review                                 |
| 500 Internal Server Error | The API couldn't read its key from Key Vault: Server misconfigured: no API key is available.        |

### Endpoints

| Method | Route                | Required input                                                            | Success                                                  | Errors             |
|--------|----------------------|---------------------------------------------------------------------------|----------------------------------------------------------|--------------------|
| POST   | /api/tickets         | Body with title; other fields optional                                    | 201, the ticket                                          | 400, 401           |
| GET    | /api/tickets         | None. Optional filters: ?status=, ?category=, ?needsKbArticle=true\|false | 200, {"count", "tickets"}                                | 400, 401           |
| GET    | /api/tickets/{id}    | Ticket id                                                                 | 200, the ticket                                          | 401, 404           |
| PUT    | /api/tickets/{id}    | Ticket id, and a body with at least one field                             | 200, the updated ticket                                  | 400, 401, 404      |
| DELETE | /api/tickets/{id}    | Ticket id                                                                 | 200, {"message": "Ticket deleted.", "ticket"}            | 401, 404           |
| DELETE | /api/tickets         | None; deletes every ticket (test resets)                                  | 200, {"message": "All tickets deleted.", "deletedCount"} | 401                |
| PATCH  | /api/drafts/validate | None: no body and no record ids                                           | 200, the validation summary (3.5)                        | 401                |
| GET    | /api/drafts          | None. Optional filter: ?status=                                           | 200, {"count", "drafts"}, without each draft's long body | 400, 401           |
| GET    | /api/drafts/{id}     | Draft id                                                                  | 200, the full draft                                      | 401, 404           |
| PUT    | /api/drafts/{id}     | Draft id, and a transition body (3.6)                                     | 200, the updated draft                                   | 400, 401, 404, 409 |
| DELETE | /api/drafts/{id}     | Draft id                                                                  | 200, {"message": "Draft deleted.", "draft"}              | 401, 404           |
| GET    | /api/stats           | None                                                                      | 200, counts for both tables (3.7)                        | 401                |

### Ticket fields

| Field                                    | Rule                                                         |
|------------------------------------------|--------------------------------------------------------------|
| title                                    | Required on create; non-empty string, at most 100 characters |
| description                              | String, at most 1000; default empty                          |
| category                                 | Non-empty string, at most 50; default general                |
| priority                                 | low, medium, high or critical; default medium                |
| status                                   | open, in-progress or closed; default open                    |
| assignee, kbArticleId                    | String of at most 50, or null                                |
| id, createdAt, updatedAt, needsKbArticle | Set by the server; sending one returns 400                   |

Unknown fields return 400. A PUT changes only the fields it sends.

**Example:** POST /api/tickets

{"title": "VPN disconnects when laptop wakes", "description": "Seeded test ticket for the final", "category": "network", "priority": "high"}

Returns 201 with the saved ticket: the same fields, plus id, status: "open", assignee: null, kbArticleId: null, needsKbArticle: false, createdAt and updatedAt.

### Validation response

PATCH /api/drafts/validate returns:

{  
"updatedCount": 1,  
"draftsCreated": 0,  
"ticketsFlagged": 0,  
"timestamp": "2026-12-04T07:00:00Z"  
}

- **updatedCount**: how many pending drafts this run marked stale (stale 0 → 1). Drafts that were already stale, under two days old or not pending aren't counted. 0 is a valid result.

- **draftsCreated**: new drafts the sweep added to the review queue.

- **ticketsFlagged**: closed tickets whose needsKbArticle changed from 0 to 1.

- **timestamp**: when the run started, in UTC.

### Draft review transitions

| Move                  | Body                                                                         | The server sets       |
|-----------------------|------------------------------------------------------------------------------|-----------------------|
| pending → rejected    | {"status": "rejected", "reviewedBy": "\<name\>"}                             | reviewedAt, updatedAt |
| pending → in_rewrite  | {"status": "in_rewrite", "reviewedBy": "\<name\>"}                           | reviewedAt, updatedAt |
| in_rewrite → approved | {"status": "approved", "authoredBy": "\<name\>", "body": "\<article text\>"} | updatedAt             |
| approved → published  | {"status": "published", "publishedId": "\<KB id\>"}                          | updatedAt             |

- Any other move returns 409, and details lists the legal moves. rejected and published are terminal.

- A field the move doesn't use returns 400. reviewedBy, authoredBy and publishedId are non-empty strings of at most 50 characters.

- If another request moved the draft first, the PUT returns 409: The draft changed while you were reviewing it. GET it again and retry.

### Stats response

GET /api/stats returns ticket counts by status, draft counts by status, and the number of pending drafts flagged stale:

{  
"tickets": {"total": 7, "open": 1, "in-progress": 0, "closed": 6},  
"drafts": {"pending": 1, "in_rewrite": 0, "approved": 2, "rejected": 1, "published": 0},  
"staleDrafts": 1  
}

## Testing

Every test ran against the deployed Function App with Thunder Client and the Azure portal Query editor. The final report lists each test with its scenario, method and endpoint, expected outcome, actual outcome, PASS or FAIL, and a screenshot.
