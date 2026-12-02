# my-workflow

My workflow configuration, kept in one place: the tools, settings and notes that shape how
I work with coding agents. Each top-level folder is one piece.

| Folder | What it holds |
| --- | --- |
| [`herdr/`](herdr/) | **herdr-kit**: `herdr-orq` (plans a task, runs parallel `herdr-flow` worktree flows, verifies the result) and `herdr-flow` (findings relay with a hard round cap). See [`herdr/README.md`](herdr/README.md). |
| [`skills/`](skills/) | Agent skills: review gates for herdr-flow, plus Spanish copy and short-form video skills under [`skills/content/`](skills/content/). |

More folders with other configuration will be added alongside `herdr/`.

## Skills

Reusable agent skills live under `skills/`. `scripts/sync-herdr` only replaces `herdr/`; it does not touch this folder.

| Path | What it is |
| --- | --- |
| [`skills/review-correctness/`](skills/review-correctness/) | Pre-commit review of an uncommitted diff for correctness, security and tests. Used by the herdr-flow QA gate. |
| [`skills/review-design/`](skills/review-design/) | Pre-commit review for design and simplicity (SOLID, DRY, blast radius). Used by the herdr-flow review gate. |
| [`skills/content/`](skills/content/) | Copy and short-form video skills in Rioplatense Spanish, adapted from upstream MIT work. |

### Content origins and licenses

These are adaptations, not the original English skills. Each folder keeps `LICENSE-ORIGINAL` (MIT) and a credit section in `SKILL.md`:

- `copywriting`, `copy-editing`, `social-content`: © 2025 Corey Haines, [coreyhaines31/marketingskills](https://github.com/coreyhaines31/marketingskills)
- `humanizer`: © 2025 Siqi Chen, [blader/humanizer](https://github.com/blader/humanizer)
- `hook-writer`, `reels-script`, `short-form-video-script`, `tiktok-script`: © 2026 Frank Heijdenrijk, [social-media-skills/skills](https://github.com/social-media-skills/skills)

### Install

Symlink or copy a skill folder into the agent directory you use, for example:

```bash
ln -s "$PWD/skills/review-correctness" ~/.agents/skills/review-correctness
ln -s "$PWD/skills/review-design" ~/.agents/skills/review-design
ln -s "$PWD/skills/content/copywriting" ~/.agents/skills/copywriting
```

The same idea works for `~/.claude/skills`, `~/.codex/skills` or `~/.config/opencode/skills`. Or, with the skills CLI:

```bash
npx skills add niico09/my-workflow --skill review-correctness
npx skills add niico09/my-workflow --skill copywriting
```

Repeat `--skill` for each name you want (`review-design`, `copy-editing`, `social-content`, `humanizer`, `hook-writer`, `reels-script`, `short-form-video-script`, `tiktok-script`).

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
