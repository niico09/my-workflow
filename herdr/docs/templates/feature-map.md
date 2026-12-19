# Feature Map

Use this map to connect user-visible behavior to its implementation and deterministic
verification. Keep it in the repository and update it whenever a flow or invariant changes.

## Flow registry

| Flow | Entrypoints, routes, or APIs | Invariants | Verification command |
| --- | --- | --- | --- |
| `<flow name>` | `<path>, route, or operation` | `<invariant IDs>` | `<verify command>` |

## `<flow name>`

- **User outcome:** `<observable result for the user>`
- **Entrypoints:** `<screen, CLI command, job, or other entrypoint>`
- **Routes/APIs:** `<HTTP route, RPC, event, or internal interface>`
- **Invariants:**
  - **I1:** `<condition that must remain true before and after the flow>`
  - **I2:** `<forbidden transition or failure-handling guarantee>`
- **Verification command:** `<command that exercises the real UI or API>`
- **Expected evidence:** `<artifact paths or result fields that prove the outcome>`

Repeat the per-flow section for every row in the registry. Prefer observable outcomes and
state transitions over implementation details; each invariant should have at least one check.
