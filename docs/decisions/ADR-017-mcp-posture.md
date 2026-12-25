# ADR-017 — MCP is an adapter, not the internal tool abstraction

**Status:** Accepted · 2026-12-06

## Context

The Model Context Protocol is the common way to connect agents to tools. The specification says to support it
where useful, not to make it the only internal abstraction, and that MCP discovery never replaces enterprise
authorization. The protocol itself changed substantially in its 2026-07-28 revision: it became stateless, the
initialisation handshake and session id were removed, and server-initiated sampling and elicitation were
replaced. Dynamic client registration was deprecated in favour of client-id metadata documents.

## Decision

**Internal abstraction:** the platform's own typed tool contract (manifest, JSON Schemas, permission, tier,
egress, idempotency). Every tool — Python, HTTP or MCP — is registered, authorised, executed and audited the
same way.

**Southbound (the platform as an MCP client):**

- An MCP server is registered with a manifest listing each permitted tool and its **descriptor hash**. A
  changed descriptor disables the tool.
- The platform never passes a user's token to an MCP server. It authenticates with a credential issued for that
  server and sends a resource indicator.
- Descriptions shown to a model come from the reviewed capability manifest, not from the server.
- All MCP tool output is treated as untrusted and taints the run.
- Remote servers over Streamable HTTP only. Local stdio servers are not launched by the platform.
- Target: specification revision 2026-07-28 with the `mcp` Python SDK 2.x.

**Northbound (the platform as an MCP server), later:**

- Authorised, routable capabilities are exposed as MCP tools so enterprise assistants and IDEs can use them.
- The endpoint is an OAuth 2.1 resource server: it publishes protected-resource metadata pointing at Keycloak,
  validates the token audience, and applies the same policy path as `POST /v1/requests`.
- Until Keycloak's resource-indicator and client-metadata support leave experimental status, northbound access
  is limited to pre-registered clients.

## Alternatives

| Option | Why not |
|---|---|
| MCP as the internal contract for every tool | Ties policy, idempotency, approval binding and audit to a protocol that carries none of them, and to a specification still moving |
| No MCP | Cuts the platform off from the growing set of systems that expose themselves that way |
| Dynamic discovery of MCP tools at run time | A tool nobody reviewed becomes callable; a changed description becomes a prompt |
| An MCP gateway product in front of everything | A reasonable production component for traffic management; it does not replace per-capability policy and approval, which stay in the platform |

## Consequences

- Onboarding an MCP server is a review task: read descriptors, pin hashes, write capability manifests.
- The adapter is late in the plan so it is built once against the current revision.
- Protocol features with no counterpart in the tool contract (server-driven sampling, prompts, resources) are
  not used.

## Security implications

The named risks in MCP's own guidance — confused deputy, token passthrough, server-side request forgery in
discovery, scope creep — are addressed by audience-bound credentials, the egress allow-list, and least-privilege
registration. Descriptor pinning addresses description tampering, which the protocol leaves to the client.

*Note, 2026-12-23.* [ADR-023](./ADR-023-untrusted-content.md) adds that an MCP tool on a server outside the
enterprise is an *external* capability: an agent that has read untrusted content cannot call it, and in a
workflow it needs approval after such a read.

## Revisit when

- The enterprise-managed authorization extension and identity-provider support for it are both stable (it would
  simplify northbound access for workforce assistants).
- A use case needs long-running MCP operations (the tasks extension).
- Agent-to-agent interoperability (A2A) is required by a partner — a separate adapter with the same posture.
