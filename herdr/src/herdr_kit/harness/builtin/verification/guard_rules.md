## Rules (checked on the host after you finish; any breach gets the test rejected)

Your test later runs on the host. A guard checks it first; if it breaks any rule, your changes are reverted, nothing runs and the verification fails.

- Only `$test_file` may change. Do not touch application code, `package.json`, lock files, `e2e.config.ts`, other tests or helpers; do not add, delete or link files.
- Import only from `e2e`, `@e2e-dev/*` and existing helpers inside `tests/` (relative paths). No `node:*` or other packages, no `import(...)`, no `require`.
- No access to the environment, files or network beyond the app under test: never use `process`, `globalThis`, `global`, `Buffer`, `module`, `__dirname`, `eval`, `Function`, `.constructor`, `Reflect`/`Proxy`, `fetch`, `XMLHttpRequest`, `WebSocket`, `EventSource` or `sendBeacon`.
- URLs are relative routes, or `http://localhost` / `http://127.0.0.1` with a port.
- No computed member access with a variable key (`obj[key]`): use `.nth(i)`, `.at(i)`, a `Map` or destructuring. No encoded strings (`atob`, `fromCharCode` on variables), no string arguments to timers, no string literal over 2 KiB.

