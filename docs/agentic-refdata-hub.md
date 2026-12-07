# The Reviewer Is Optional: Running RefData Hub Fully Agentically

*Tokens, scopes, an audit trail, and an MCP endpoint turn a human-in-the-loop reference data platform into something agents can actually operate.*

Reference data has a reputation problem. Not with humans. With agents.

Ask an agent to reconcile marital statuses across five systems and it will happily draft a beautiful mapping table. Then it hits the part where somebody has to approve the mapping, and the whole thing collapses back into a ticket queue. The agent can suggest. A person has to click. Congratulations, you've automated the easy half.

We built RefData Hub around that human-in-the-loop idea, and for a long time that was the correct shape. A reviewer inspects confidence scores, approves the weird edge cases, and the approved mappings get published downstream. It works. It's also a ceiling.

The newest version removes that ceiling. Not by removing the human, but by making the human optional. Every decision a reviewer can make is now available to a machine principal over the same REST API, through an MCP endpoint, with scopes and an audit trail. If you want a human in the loop, keep one. If you want the loop to close itself at 3 a.m., that's a configuration choice now.

Here's what "fully agentic" actually means, and how to run it.

## Agentic isn't a chat box

The word gets used for anything with an LLM in it. That's not what makes a system operable by agents. Four things do:

1. **Identity.** The agent needs to be a principal, not an anonymous API call.
2. **Permission.** It needs exactly the capabilities you meant to give it, and no more.
3. **Accountability.** Every decision it makes needs to be attributable after the fact.
4. **A machine interface.** Something an agent can discover and call without a human translating the docs.

RefData Hub now has all four. Tokens are hashed at rest and shown once. Scopes are `read`, `write`, `propose`, `approve`, and `admin`, and they imply each other sensibly (`admin` can do everything, `approve` can write and propose). Decisions land in an audit log with the actor, the action, the resource, and the agent run id. And the whole JSON surface is exposed over MCP at `/mcp`, generated from the same OpenAPI schema the REST API uses.

That last part matters more than it sounds. There's no second implementation to drift. The agent tool list *is* the API.

## The setup is boring, which is the point

Bring the stack up the way you always would:

```bash
docker compose up -d --build
```

Then decide how much autonomy you actually want. For a fully agentic project, turn enforcement on and give the in-app agent the keys:

```yaml
# docker-compose.yml, api environment
REFDATA_AUTH_MODE: required
REFDATA_AGENT_SCOPES: read,write,propose,approve,admin
```

`REFDATA_AUTH_MODE` has three settings. `off` is the old world: no tokens, full access, the reviewer UI just works. `optional` enforces a token when one is presented. `required` means every call under `/api` needs one. The default is still `off`, because breaking every existing deployment to ship an agent feature would be a bad trade.

Bootstrap your first token from inside the container:

```bash
docker compose exec api python -m app.cli tokens create \
  --name harmonizer \
  --actor-type agent \
  --scopes read,write,propose,approve
```

It prints the token once. Save it. The database only has the SHA-256 digest, so there is no "show me that again" button. After that, admins can mint and revoke tokens over `/api/auth/tokens`, which is a nice detail if you run more than one agent: one token per agent means revoking one doesn't take down the others.

## Point the agent at /mcp

Any MCP-capable client can connect to `http://localhost:8000/mcp` and forward the bearer token. The exact config shape depends on the client, but the idea is always the same:

```json
{
  "mcpServers": {
    "refdata-hub": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer rdh_..." }
    }
  }
}
```

Ask it what it can do:

```bash
curl -s http://localhost:8000/api/agent/manifest \
  -H "Authorization: Bearer $TOKEN" | jq
```

You get the auth mode, the available scopes, the MCP URL, and the built-in agent's tool catalog with the scope each tool requires. That's the discovery layer. No README archaeology.

From there the agent has 80-something tools: list dimensions, create canonical values, ingest source records, rank matches, approve a pending mapping, reject a bad one, merge duplicate golden records, unmerge them if it was wrong, read and write configuration if you gave it `admin`. The same operations you'd do in the UI, minus the clicking.

## The loop that closes itself

Here's the shape of a genuinely agentic reference-data run.

An agent pulls raw values from a source system and posts them as samples or source records. It asks the matcher for candidates. It decides. If the decision is above your confidence bar, it approves the mapping. If it isn't, it flags the value for review and moves on. When it's done, it writes a summary and the run is recorded.

The built-in agent does this in-process, with a tool loop and a ledger:

```bash
curl -X POST http://localhost:8000/api/agent/harmonize \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"raw_text": "Wed", "dimension": "marital_status"}'
```

The default agent scopes are still `read,write,propose`, which keeps it advisory: it records suggestions, a human approves. Add `approve` and it can close the loop. Add `admin` and it can change canonical data and configuration too. That's not a slippery slope; it's a deliberate dial. Most teams should stop at `approve`.

And because every decision is audited, you can ask the uncomfortable questions later:

```bash
curl -s "http://localhost:8000/api/audit/events?action=mapping.approve" \
  -H "Authorization: Bearer $TOKEN"
```

Who approved this? Which run? What confidence did it claim? The audit event has the answers, including the run id that ties back to the agent's thread.

## Keep the humans for the weird stuff

The reviewer UI didn't go anywhere. That's the other half of the design, and it's the half people skip when they get excited about autonomy.

Agent mode is not "remove the reviewer". It's "route the reviewer to the 5% that actually needs a human". The agent handles the long tail of obvious matches; the UI handles the ambiguous one where `Married`, `Common-law`, and `Domestic partnership` all look plausible. You can run with auth off and no agent at all. You can run with a fully autonomous agent and no UI open. Most real deployments will be somewhere in the middle, and the switch is configuration, not a rewrite.

The rule I'd steal for your own project: autonomy is a per-capability decision, not a per-system one. Approving a value mapping is reversible and low-stakes. Merging two golden records is neither. Separate tokens, separate scopes, separate blast radii.

## What actually makes it work

A few things I'd insist on in any agentic data project, not just this one:

**One token per agent.** Shared credentials turn an audit trail into fiction. If two agents act as one principal, you've learned nothing.

**Scopes over prompts.** Telling a model "please don't delete anything" is a suggestion. Not giving it the `admin` scope is a guarantee. The agent can only call the tools its principal is allowed to call.

**Audit as a product surface.** If the log is an afterthought, nobody trusts the agent. If you can query it by actor, action, resource, and run, you can debug it like any other system.

**Idempotent ingestion.** Source records are keyed by connection, table, and primary key. Re-running an agent shouldn't create a second copy of the world. It should update the one you have.

**JSON in, JSON out.** File uploads are great for humans. Agents want structured payloads. The canonical and value-mapping import endpoints take rows as JSON, which means an agent can bulk-load without pretending to be a browser.

## The bigger picture

A fully agentic data project isn't one agent doing everything. It's a stack where each service is operable by a machine and accountable to a human. dbt runs the transformations. An orchestrator runs the schedule. RefData Hub owns the reference layer: what `Married` means, which raw strings map to it, which golden record a source row belongs to.

For that to work, the reference layer can't be a UI with an API bolted on. It has to be an API with a UI on top, and the API has to be legible to an agent: discoverable, scoped, audited, idempotent.

That's the version we just shipped. The reviewer is still welcome. They're just no longer the bottleneck.
