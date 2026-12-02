# my-workflow

My workflow configuration, kept in one place: the tools, settings and notes that shape how
I work with coding agents. Each top-level folder is one piece.

| Folder | What it holds |
| --- | --- |
| [`herdr/`](herdr/) | **herdr-kit**: `herdr-orq` (plans a task, runs parallel `herdr-flow` worktree flows, verifies the result) and `herdr-flow` (findings relay with a hard round cap). See [`herdr/README.md`](herdr/README.md). |

More folders with other configuration will be added alongside `herdr/`.

## Keeping `herdr/` in sync

`herdr/` is an anonymized snapshot of a local herdr-kit checkout, not a copy of its history.
`scripts/sync-herdr` rebuilds it (Python 3 stdlib only; it reuses the tools of the herdr-kit
virtualenv, nothing is installed):

```bash
scripts/sync-herdr                 # export herdr-kit HEAD, check, commit
scripts/sync-herdr --ref <ref>     # another herdr-kit ref (branch, tag, sha)
scripts/sync-herdr --dry-run       # run everything, never touch this repo
scripts/sync-herdr --push          # also `git push origin main` after the commit
```

Options: `--source` (herdr-kit checkout, default `../herdr-kit`), `--rules` (default
`~/.config/my-workflow/anonymize.rules`), `--tools-bin` (default `<source>/.venv/bin`).

What it does, in order:

1. `git archive` of the ref, without `odd/` (agent work logs), into a temp directory.
2. Applies the renaming rules from the private rules file, then the files under
   `scripts/overlays/` (mirroring `herdr/`).
3. Runs `ruff format`, `ruff check`, `pyright` (strict), `lint-imports` and `pytest` in
   that temp copy.
4. Scans the new tree and the rest of this repo for the sensitive words of the rules file,
   `/home/<user>`, and real-looking tokens or private keys.
5. Only if everything passed: replaces `herdr/` and commits
   `sync(herdr): herdr-kit <sha>`, with the full source SHA in the message. It pushes only
   with `--push`.

Any failure aborts before this repo is touched. The rules file holds private names, so it
lives outside the repository and the script refuses to read one from inside it. Set
`HERDR_KIT_TYPESCRIPT_FROM` to run the TypeScript tests too; otherwise they are skipped.
