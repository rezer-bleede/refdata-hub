# Agent Mode

RefData Hub runs in two modes over one API: the human reviewer workflow in the
Reviewer UI, and a machine workflow for external agents (MCP or REST) and the
built-in harmonization agent. Nothing is forked: both modes call the same
endpoints and services.

## Identity

Agents authenticate with hashed bearer tokens. A token carries an actor type
(`human`, `agent`, or `service`) and a set of scopes. The plaintext token is
shown once at creation; only its SHA-256 digest is stored.

| Scope | Grants |
|---|---|
| `read` | All GET endpoints |
| `write` | Create/update operations (implies `read`) |
| `propose` | Run the harmonization/copilot agents (implies `read`) |
| `approve` | Approve/reject mappings and source records, merge/unmerge, resume interrupts (implies `read`, `write`, `propose`) |
| `admin` | Deletes, configuration, token administration (implies every scope) |

`REFDATA_AUTH_MODE` controls enforcement:

- `off` (default) - tokens are optional and only used for attribution. The UI
  and anonymous callers keep full access.
- `optional` - a token that is presented is enforced; anonymous callers still
  work.
- `required` - every request under `/api` must carry a valid token.

LLM-spending endpoints are stricter than the mode: the agent/copilot/analytics
routes and the semantic matcher endpoints always require a real token (401 for
anonymous), even with `off`, and are throttled per principal (429 with
`Retry-After`). Inference is never anonymous.

## Creating a token

Bootstrap the first token from the API container or a local environment:

```bash
cd api
python -m app.cli tokens create \
  --name harmonizer \
  --actor-type agent \
  --scopes read,write,propose,approve
```

List and revoke tokens:

```bash
python -m app.cli tokens list
python -m app.cli tokens revoke --name harmonizer
```

After bootstrap, admins can manage tokens over the API:

```http
GET    /api/auth/tokens
POST   /api/auth/tokens
DELETE /api/auth/tokens/{token_id}
GET    /api/auth/me
```

Example:

```bash
curl -X POST http://localhost:8000/api/auth/tokens \
  -H "Authorization: Bearer $REFDATA_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name": "loader", "actor_type": "agent", "scopes": ["read", "write"]}'
```

## MCP

The API exposes its JSON operations as MCP tools at:

```
http://localhost:8000/mcp
```

The MCP transport forwards the caller's `Authorization` header to each tool
call, so the same token scopes apply. File upload/download endpoints are
excluded; use the JSON import endpoints instead.

A machine-readable capability manifest is available at:

```http
GET /api/agent/manifest
```

It reports the current auth mode, available scopes, the MCP URL, and the
built-in agent tool catalog with each tool's required scope.

## Built-in agent

The in-app LangGraph agent runs as its own principal:

| Variable | Default | Purpose |
|---|---|---|
| `REFDATA_AGENT_NAME` | `refdata-harmonizer` | Actor name recorded in the audit trail |
| `REFDATA_AGENT_SCOPES` | `read,write,propose` | Scopes granted to agent tool calls |

With the default scopes the agent is advisory: it records pending suggestions
for review. Grant `approve` (and `admin` for canonical/config changes) to let it
complete decisions autonomously:

```bash
REFDATA_AGENT_SCOPES=read,write,propose,approve,admin
```

`REFDATA_AGENT_APPROVAL=on` still pauses mutating proposals at a human interrupt
when a run is configured that way; resume it with `POST /api/agent/resume`.

Agent runs are recorded and can be inspected:

```http
GET /api/agent/runs
GET /api/agent/runs/{thread_id}
```

## Audit trail

Decisions are appended to an attributed audit log:

```http
GET /api/audit/events?action=mapping.approve&actor_id=harmonizer
```

Each event records the actor type/name, action, affected resource, optional
agent run id, and a JSON detail payload. Approvals, rejections, merges,
unmerges, configuration updates, token changes, and deletes are covered.

## JSON bulk imports

Agents that do not speak multipart can import through JSON:

```http
POST /api/reference/canonical/import-json
POST /api/source/value-mappings/import-json
```

Canonical import supports `duplicate_strategy: "skip" | "update"`. Value mapping
import upserts on `(source_connection_id, source_table, source_field, raw_value)`.

## Security notes

- Prefer one token per agent or integration so revocation is scoped.
- Grant `admin` only to agents that must delete or reconfigure data.
- Audit events are the source of truth for who approved what; do not share
  tokens between principals.
- LLM endpoints require a token regardless of `REFDATA_AUTH_MODE`, and are
  rate limited per principal; the limiter is process-local, so a gateway limit
  is the real ceiling across workers.
