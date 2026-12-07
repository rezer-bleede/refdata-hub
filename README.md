<div align="center">

# RefData Hub

### Open-source reference data management and master data management

**Harmonize, standardize, and govern reference data across every source system** — with conservative name matching, a reviewer workflow you can trust, and an agent-native API that lets AI agents do the work when you want them to.

[![Documentation](https://img.shields.io/badge/docs-live-4f46e5?style=flat-square)](https://rezer-bleede.github.io/refdata-hub/)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow?style=flat-square)](LICENSE)
[![Python 3.11](https://img.shields.io/badge/python-3.11-blue?style=flat-square)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110-009688?style=flat-square)](https://fastapi.tiangolo.com/)
[![React 18](https://img.shields.io/badge/React-18-61dafb?style=flat-square)](https://react.dev/)
[![Docker](https://img.shields.io/badge/docker-compose-2496ED?style=flat-square&logo=docker&logoColor=white)](docker-compose.yml)
[![PRs welcome](https://img.shields.io/badge/PRs-welcome-brightgreen?style=flat-square)](CONTRIBUTING.md)

[Quickstart](#quickstart) · [Documentation](https://rezer-bleede.github.io/refdata-hub/) · [Agent mode](docs/agent-mode.md) · [Architecture](docs/architecture.md)

<img src="docs/screenshots/demo.gif" alt="RefData Hub reviewer dashboard harmonizing raw source values into approved canonical reference data mappings" width="100%">

</div>

---

## What is RefData Hub?

**RefData Hub is an open-source reference data management (RDM) and master data management (MDM) platform for teams drowning in inconsistent values.** It connects to your source systems, profiles raw values like `Married`, `M`, `wed`, or `common law`, matches them against a curated canonical library, routes the uncertain ones to a reviewer or an AI agent, and publishes approved mappings back to your warehouse, BI layer, or services.

If your analytics says "married", your CRM says "M", and your payroll export says "wed", you already have a reference data problem. RefData Hub gives you one governed place to decide what those values actually mean.

**Jump to:** [Capabilities](#capabilities) · [Agent-native](#agent-native-by-design) · [Quickstart](#quickstart) · [Use cases](#use-cases) · [Architecture](#architecture) · [FAQ](#faq) · [Documentation](#documentation)

## Why teams use it

- **Reference data drifts** between systems, teams, and time zones, and nobody owns the canonical answer.
- **Spreadsheets don't scale**: no source profiling, no audit trail, no review workflow, no API.
- **Commercial MDM suites** are powerful and heavy. Many teams need the governance, not a six-month implementation.
- **AI matching is useful but not proof.** A similarity score should rank candidates, not silently rewrite your data.

RefData Hub is the middle path: a self-hosted, open-source system that profiles your sources, keeps a canonical library, supports human review, and exposes the whole thing to agents over REST and MCP.

## Capabilities

**Matching and harmonization**
Conservative normalized-name similarity (RapidFuzz) ranks candidates by default; optional LLM ranking is opt-in. Suggestions are never treated as identity proof.

**Canonical library and dimensions**
Define dimensions with custom JSON attribute schemas, curate canonical values, and model parent/child relations such as *Country → State → District*.

**Source system integration**
Connect to PostgreSQL, MySQL, ClickHouse, Snowflake, SQL Server, Oracle, MongoDB, SQLite, DuckDB, or a generic SQL driver. Inspect live schemas, map fields to dimensions, and sample distinct raw values with counts.

**Master data management**
Configure entity types with attribute schemas, matching fields, survivorship rules, and quality checks. Maintain versioned golden records, ingest source records idempotently, and merge or unmerge with a full history.

**Agent-native automation**
Hashed API tokens with scopes, an MCP endpoint at `/mcp`, JSON bulk imports, an attributed audit trail, and a built-in LangGraph agent that can approve mappings, link records, or merge golden records when its principal holds the `approve`/`admin` scopes.

**Review, analytics, and audit**
A reviewer UI for the ambiguous cases, match-rate and coverage analytics per field, pending-suggestion queues, and an audit log that records who decided what, when, and in which agent run.

## Agent-native by design

Most "AI features" stop at a chat box. RefData Hub makes the whole application operable by a machine principal:

| Piece | What it gives you |
|---|---|
| **API tokens** | Hashed bearer tokens with actor types (`human`, `agent`, `service`) and scopes: `read`, `write`, `propose`, `approve`, `admin` |
| **MCP endpoint** | The JSON REST surface exposed as MCP tools at `/mcp`, with bearer passthrough |
| **Audit trail** | Every approval, rejection, merge, config change, and agent tool call attributed to an actor and run id |
| **Capability manifest** | `GET /api/agent/manifest` describes the tools, scopes, and current auth mode |
| **Autonomy dial** | The in-app agent is advisory by default; grant `approve`/`admin` for fully autonomous decisions |

```bash
# Bootstrap a token with approval rights
docker compose exec api python -m app.cli tokens create \
  --name harmonizer --actor-type agent \
  --scopes read,write,propose,approve
```

Authentication defaults to `off`, so the reviewer UI works out of the box. Set `REFDATA_AUTH_MODE=required` when you want to enforce tokens. Read the full guide in [Agent Mode](docs/agent-mode.md), or the story behind it in [The Reviewer Is Optional](docs/agentic-refdata-hub.md).

## See it in action

| Match playground | Canonical library |
|---|---|
| <img src="docs/screenshots/demo_semantic_matching.gif" alt="Semantic match playground ranking canonical candidates for a raw marital status value" width="100%"> | <img src="docs/screenshots/demo_canonical_library.gif" alt="Canonical reference library with dimension attributes and curated values" width="100%"> |

<details>
<summary>More screenshots: source profiling and match insights</summary>

| Source connections | Match insights |
|---|---|
| <img src="docs/screenshots/demo_source_connections.gif" alt="Registering a PostgreSQL source connection and profiling its tables and columns" width="100%"> | <img src="docs/screenshots/demo_match_insights.gif" alt="Match insights showing coverage rates and top unmatched raw values" width="100%"> |

</details>

## Quickstart

```bash
git clone https://github.com/rezer-bleede/refdata-hub.git
cd refdata-hub
docker compose up --build
```

| Service | URL |
|---|---|
| Reviewer UI | [http://localhost:5274](http://localhost:5274) |
| REST API + Swagger | [http://localhost:8000/docs](http://localhost:8000/docs) |
| MCP endpoint | `http://localhost:8000/mcp` |
| PostgreSQL | `localhost:5432` |

**First run, end to end:**

1. Open the reviewer UI and create a dimension (for example `marital_status`) with its attribute schema.
2. Add canonical values, or bulk import them from CSV, Excel, or JSON.
3. Register a source connection, map a source field to the dimension, and capture samples.
4. Review the ranked suggestions in the suggestions queue and approve the correct ones.
5. Query or export the approved mappings for your warehouse, BI tool, or downstream service.

The stack runs without an LLM. To use local offline matching, start the optional Ollama profile and pull a small model:

```bash
docker compose --profile ollama up --build
docker compose exec ollama ollama pull smollm:135m
```

> UI note: Docker Compose serves the reviewer UI on **5274**; `npm run dev` serves it on **5173**.

## Use cases

- **Customer and company mastering** across CRM, billing, and support systems.
- **Workforce dimensions** such as marital status, education level, employment status, and nationality.
- **Vendor and supplier reference data** across procurement and finance.
- **Warehouse conformance**: enforce one approved value set before data reaches BI.
- **Golden-record management** for organizations, people, products, or locations.
- **Regulated reference sets** that need an audit trail for every change.

## Architecture

```mermaid
flowchart LR
    subgraph Sources
        S1[Databases]
        S2[REST / files]
    end
    subgraph Hub[RefData Hub]
        C[Connectors and profiling]
        M[Name matching<br/>lexical by default, LLM optional]
        D{Review and decide}
        L[(Canonical library<br/>and master records)]
    end
    subgraph Consumers
        W[Data warehouse]
        B[BI and analytics]
        A[AI agents via MCP]
    end
    S1 --> C
    S2 --> C
    C --> M --> D
    D -->|confident or approved| L
    D -->|uncertain| H[Reviewer UI]
    H --> L
    A --> D
    L --> W
    L --> B
```

1. **Profile:** connectors sample distinct raw values and their record counts.
2. **Match:** normalized names are ranked by character and token similarity; LLM ranking is optional.
3. **Decide:** a reviewer or an authorized agent approves. Suggestions do not resolve themselves by default.
4. **Publish:** approved mappings are served over REST and can be exported or consumed downstream.

## Tech stack

| Component | Technology |
|---|---|
| Backend API | [FastAPI](https://fastapi.tiangolo.com/) + Python 3.11 |
| ORM and database | [SQLModel](https://sqlmodel.tiangolo.com/) + [PostgreSQL 15](https://www.postgresql.org/) |
| Frontend | [React 18](https://react.dev/) + [Vite](https://vitejs.dev/) + [Tailwind CSS](https://tailwindcss.com/) |
| Matching | [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz); optional LLM via any OpenAI-compatible endpoint or [Ollama](https://ollama.com/) |
| Agents | [LangGraph](https://langchain-ai.github.io/langgraph/) + MCP ([fastapi-mcp](https://github.com/tadata-org/fastapi_mcp)) |
| Testing | [Pytest](https://docs.pytest.org/) + [Vitest](https://vitest.dev/) |
| Operations | [Docker](https://www.docker.com/) and Docker Compose |

## How it compares

| Approach | Strength | Trade-off |
|---|---|---|
| Spreadsheet + VLOOKUP | Fast to start | No source profiling, audit trail, or review workflow; breaks at scale |
| One-off scripts | Flexible | Every team rebuilds matching, approval, and history; no canonical library |
| Commercial MDM suite | Deep governance | Heavy, expensive, and often closed; long implementation cycles |
| **RefData Hub** | Open source, agent-native, reviewer workflow, self-hosted | You own the deployment and operations |

## FAQ

### What is reference data management?

Reference data management (RDM) is the discipline of maintaining the shared, slowly changing value sets that other systems depend on: country codes, marital statuses, education levels, industry classifications, and so on. RDM makes sure every system uses the same meaning for the same value.

### What is the difference between RDM and MDM?

Reference data management governs shared code sets and dimensions. Master data management (MDM) governs business entities such as customers, products, suppliers, or people, including duplicate resolution and golden records. RefData Hub supports both: dimensions and canonical values for RDM, plus entity types, source records, and golden records for MDM.

### Is RefData Hub a full MDM platform?

It covers the core MDM workflow: entity configuration, idempotent source ingestion, candidate ranking, stewardship, merge/unmerge with survivorship, and quality scoring. It is deliberately lighter than enterprise suites, and it exposes everything over an API rather than locking you into a proprietary workflow.

### Can AI agents approve mappings?

Yes, if you grant them the `approve` scope. By default the in-app agent has `read,write,propose` and can only record suggestions for review. With `approve` it can approve or reject mappings, link source records, and merge golden records; `admin` additionally allows canonical edits, deletes, and configuration changes. Every action is audited.

### Does it work offline or air-gapped?

The core platform runs fully offline with Docker. For local LLM ranking, use the optional Ollama profile; without an LLM, conservative lexical matching still works.

### Which source systems are supported?

PostgreSQL, MySQL, ClickHouse, Snowflake, SQL Server, Oracle, MongoDB, SQLite, DuckDB, and generic SQL drivers. You can also push records and samples directly through the API.

### Is it production-ready?

The API, database schema, reviewer UI, tests, and Docker deployment are in place, but this is an actively evolving open-source project. Pin a release, run the test suite, and review the [deployment guide](docs/deployment.md) before relying on it in production.

## Documentation

The hosted site is the canonical, always-current version of every guide: **<https://rezer-bleede.github.io/refdata-hub/>**

- **Start here:** [Quickstart](docs/quickstart.md) · [Features](docs/features.md) · [Agent Mode](docs/agent-mode.md)
- **Platform:** [Dimensions](docs/dimensions.md) · [Canonical Library](docs/canonical-library.md) · [Master Data](docs/mdm.md) · [Source Connections](docs/source-connections.md) · [Field Mappings](docs/field-mappings.md)
- **Quality and operations:** [Match Insights](docs/match-insights.md) · [Suggestions](docs/suggestions.md) · [Mapping History](docs/mapping-history.md) · [Settings](docs/settings.md) · [Configuration](docs/configuration.md) · [Deployment](docs/deployment.md) · [Troubleshooting](docs/troubleshooting.md)
- **Reference:** [Architecture](docs/architecture.md) · [Database Schema](docs/database-schema.md) · [API](docs/api.md) · [Development](docs/development.md) · [Testing](docs/testing.md)
- **Writing:** [The Reviewer Is Optional](docs/agentic-refdata-hub.md)

## Local development

```bash
# Backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r api/requirements.txt pytest pytest-cov
export REFDATA_DATABASE_URL="postgresql+psycopg://refdata:refdata@localhost:5432/refdata"
uvicorn app.main:app --app-dir api --reload --port 8000

# Frontend
cd reviewer-ui && npm install && npm run dev

# Tests (in-memory SQLite, no Postgres required)
pytest
cd reviewer-ui && npm test
```

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) for the development setup, coding standards, and pull request checklist. Good places to start: documentation fixes, new source connectors, matcher improvements, and tests.

## Security

Please report vulnerabilities privately through GitHub's [security advisories](https://github.com/rezer-bleede/refdata-hub/security/advisories/new) rather than a public issue. Tokens are stored as SHA-256 digests, and the API supports scoped bearer tokens with an audit trail.

## License

Released under the [MIT License](LICENSE).

---

<div align="center">

**If RefData Hub saves you a migration, a spreadsheet, or a very long meeting, give it a star.**

[Documentation](https://rezer-bleede.github.io/refdata-hub/) · [Report an issue](https://github.com/rezer-bleede/refdata-hub/issues) · [Contributing](CONTRIBUTING.md)

</div>
