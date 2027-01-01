"""Use case: mine real bug-fix/revert PRs and comparable clean PRs into a ReviewCase dataset."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from herdr_kit.evals.domain.dataset_builder import (
    BlameHit,
    BuildDatasetResult,
    DatasetBuildConfig,
    DatasetBuildStats,
    DiffHunk,
    FixKind,
    MergedPR,
    assign_split,
    comparable_churn_bounds,
    is_fix_or_revert_pr,
    is_noise_pr,
    is_touched_by_later_fix,
    make_case_id,
    parse_unified_diff_hunks,
    pick_introducing_commit,
    strip_lockfile_diffs,
)
from herdr_kit.evals.domain.review_case import (
    Label,
    LineSpan,
    RecordedReview,
    ReviewCase,
    ReviewInput,
    RootCause,
)

if TYPE_CHECKING:
    from herdr_kit.evals.application.ports import Redactor, ReviewDatasetSource

type _BugBucket = tuple[MergedPR, list[RootCause], list[FixKind]]


@dataclass(frozen=True, slots=True)
class _CleanContext:
    introducer_numbers: set[int]
    bug_churns: list[int]
    bug_count: int
    later_fix_files: list[tuple[MergedPR, frozenset[str]]]


class BuildReviewDataset:
    """Constructs a redacted train/holdout JSONL dataset of bug-introducing and clean PRs."""

    def __init__(
        self,
        source: ReviewDatasetSource,
        *,
        redactor: Redactor = lambda text: text,
    ) -> None:
        self._source = source
        self._redact = redactor

    def build(self, config: DatasetBuildConfig) -> BuildDatasetResult:
        prs = self._source.list_merged_prs(config.repo, since=config.since, limit=config.limit)
        by_commit = {pr.merge_commit: pr for pr in prs if pr.merge_commit}
        discarded: Counter[str] = Counter()

        fix_entries, clean_pool = self._partition_prs(prs)
        later_fix_files, bug_buckets = self._mine_bug_buckets(
            config.repo, fix_entries, by_commit, discarded
        )
        bug_cases, bug_churns = self._materialize_bug_cases(config, bug_buckets, discarded)
        clean_ctx = _CleanContext(
            introducer_numbers=set(bug_buckets.keys()),
            bug_churns=bug_churns,
            bug_count=len(bug_cases),
            later_fix_files=later_fix_files,
        )
        clean_cases = self._select_clean_cases(config, clean_pool, clean_ctx, discarded)

        all_cases = tuple(sorted([*bug_cases, *clean_cases], key=lambda c: c.id))
        work_count = sum(c.split == "work" for c in all_cases)
        stats = DatasetBuildStats(
            repo=config.repo,
            scanned_prs=len(prs),
            fix_prs_found=len(fix_entries),
            bug_cases=len(bug_cases),
            clean_cases=len(clean_cases),
            work_split=work_count,
            holdout_split=len(all_cases) - work_count,
            discarded=dict(discarded),
        )
        return BuildDatasetResult(cases=all_cases, stats=stats)

    @staticmethod
    def _partition_prs(
        prs: list[MergedPR],
    ) -> tuple[list[tuple[MergedPR, FixKind]], list[MergedPR]]:
        fix_entries: list[tuple[MergedPR, FixKind]] = []
        clean_pool: list[MergedPR] = []
        for pr in prs:
            kind = is_fix_or_revert_pr(pr)
            if kind is not None:
                fix_entries.append((pr, kind))
            elif not is_noise_pr(pr):
                clean_pool.append(pr)
        return fix_entries, clean_pool

    def _mine_bug_buckets(
        self,
        repo: str,
        fix_entries: list[tuple[MergedPR, FixKind]],
        by_commit: dict[str, MergedPR],
        discarded: Counter[str],
    ) -> tuple[list[tuple[MergedPR, frozenset[str]]], dict[int, _BugBucket]]:
        later_fix_files: list[tuple[MergedPR, frozenset[str]]] = []
        bug_buckets: dict[int, _BugBucket] = {}
        for fix_pr, kind in fix_entries:
            matched = self._trace_one_fix(repo, fix_pr, by_commit, later_fix_files, discarded)
            if matched is None:
                continue
            intro_pr, cause = matched
            bucket = bug_buckets.get(intro_pr.number)
            if bucket is None:
                bug_buckets[intro_pr.number] = (intro_pr, [cause], [kind])
            else:
                bucket[1].append(cause)
                bucket[2].append(kind)
        return later_fix_files, bug_buckets

    def _trace_one_fix(
        self,
        repo: str,
        fix_pr: MergedPR,
        by_commit: dict[str, MergedPR],
        later_fix_files: list[tuple[MergedPR, frozenset[str]]],
        discarded: Counter[str],
    ) -> tuple[MergedPR, RootCause] | None:
        fix_diff = self._load_diff(repo, fix_pr)
        if not fix_diff:
            discarded["fix_empty_diff"] += 1
            return None
        hunks = parse_unified_diff_hunks(fix_diff)
        later_fix_files.append((fix_pr, frozenset(h.file for h in hunks)))
        if not hunks:
            discarded["fix_no_blameable_hunks"] += 1
            return None
        intro_sha = self._blame_introducer(fix_pr, hunks, discarded)
        if intro_sha is None:
            return None
        intro_pr = self._resolve_introducer_pr(repo, fix_pr, intro_sha, by_commit, discarded)
        if intro_pr is None:
            return None
        spans = tuple(
            LineSpan(file=h.file, start_line=h.blame_start, end_line=h.blame_end) for h in hunks
        )
        cause = RootCause(
            id=f"fix-pr-{fix_pr.number}",
            summary=self._redact(fix_pr.title.strip()),
            spans=spans,
            fix_pr=fix_pr.number,
            fix_commit=fix_pr.merge_commit,
            fix_url=fix_pr.url or None,
        )
        return intro_pr, cause

    def _resolve_introducer_pr(
        self,
        repo: str,
        fix_pr: MergedPR,
        intro_sha: str,
        by_commit: dict[str, MergedPR],
        discarded: Counter[str],
    ) -> MergedPR | None:
        intro_pr = by_commit.get(intro_sha) or self._source.find_pr_for_commit(repo, intro_sha)
        if intro_pr is None:
            discarded["introducer_pr_not_found"] += 1
            return None
        if intro_pr.number == fix_pr.number:
            discarded["self_introducing"] += 1
            return None
        if is_noise_pr(intro_pr):
            discarded["introducer_is_noise_pr"] += 1
            return None
        return intro_pr

    def _blame_introducer(
        self,
        fix_pr: MergedPR,
        hunks: list[DiffHunk],
        discarded: Counter[str],
    ) -> str | None:
        if not fix_pr.merge_commit:
            discarded["no_merge_commit"] += 1
            return None
        if not self._source.commit_exists_locally(fix_pr.merge_commit):
            discarded["commit_not_in_local_git"] += 1
            return None
        parent = self._source.parent_commit(fix_pr.merge_commit)
        if not parent:
            discarded["no_parent_commit"] += 1
            return None
        hits: list[BlameHit] = []
        for hunk in hunks:
            hits.extend(
                self._source.blame_lines(parent, hunk.file, hunk.blame_start, hunk.blame_end)
            )
        intro_sha, reason = pick_introducing_commit(hits, fix_commit=fix_pr.merge_commit)
        if intro_sha is None:
            discarded[reason or "ambiguous_blame"] += 1
        return intro_sha

    def _materialize_bug_cases(
        self,
        config: DatasetBuildConfig,
        bug_buckets: dict[int, _BugBucket],
        discarded: Counter[str],
    ) -> tuple[list[ReviewCase], list[int]]:
        bug_cases: list[ReviewCase] = []
        bug_churns: list[int] = []
        for pr_num in sorted(bug_buckets):
            intro_pr, causes, kinds = bug_buckets[pr_num]
            case = self._build_bug_case(config, intro_pr, causes, kinds, discarded)
            if case is not None:
                bug_cases.append(case)
                bug_churns.append(intro_pr.churn)
        return bug_cases, bug_churns

    def _select_clean_cases(
        self,
        config: DatasetBuildConfig,
        clean_pool: list[MergedPR],
        ctx: _CleanContext,
        discarded: Counter[str],
    ) -> list[ReviewCase]:
        if config.clean_ratio <= 0:
            return []
        target_clean = (
            round(ctx.bug_count * config.clean_ratio)
            if ctx.bug_count
            else max(1, round(config.clean_ratio))
        )
        churn_bounds = comparable_churn_bounds(ctx.bug_churns)
        clean_cases: list[ReviewCase] = []
        for cand in clean_pool:
            if len(clean_cases) >= target_clean:
                break
            if cand.number in ctx.introducer_numbers:
                continue
            if churn_bounds is not None and cand.churn > 0:
                low, high = churn_bounds
                if not (low <= cand.churn <= high):
                    discarded["clean_size_out_of_range"] += 1
                    continue
            cand_files = frozenset(
                self._source.get_pr_files(config.repo, cand.number, cand.merge_commit)
            )
            if is_touched_by_later_fix(
                cand, cand_files, ctx.later_fix_files, window_days=config.clean_window_days
            ):
                discarded["clean_touched_by_later_fix"] += 1
                continue
            case = self._build_clean_case(config, cand, discarded)
            if case is not None:
                clean_cases.append(case)
        return clean_cases

    def _load_diff(self, repo: str, pr: MergedPR) -> str | None:
        raw: str | None = None
        if pr.merge_commit and self._source.commit_exists_locally(pr.merge_commit):
            raw = self._source.get_commit_diff(pr.merge_commit)
        if not raw:
            raw = self._source.get_pr_diff(repo, pr.number)
        if not raw:
            return None
        cleaned = strip_lockfile_diffs(raw)
        return cleaned if cleaned.strip() else None

    def _build_bug_case(
        self,
        config: DatasetBuildConfig,
        intro_pr: MergedPR,
        causes: list[RootCause],
        kinds: list[FixKind],
        discarded: Counter[str],
    ) -> ReviewCase | None:
        diff_text = self._load_diff(config.repo, intro_pr)
        if not diff_text:
            discarded["introducer_empty_diff"] += 1
            return None
        if len(diff_text.encode("utf-8")) > config.max_diff_bytes:
            discarded["diff_too_large"] += 1
            return None
        diff_stat = self._source.get_pr_diff_stat(
            config.repo, intro_pr.number, intro_pr.merge_commit
        )
        case_id = make_case_id(config.repo, intro_pr.number)
        reverted = "revert" in kinds
        tags = ("mined-revert",) if reverted else ("mined-bug",)
        why_parts = [f"Fix PR #{c.fix_pr}: {c.summary}" for c in causes]
        evidence = tuple(c.fix_url for c in causes if c.fix_url)
        return ReviewCase(
            schema_version=1,
            id=case_id,
            role=config.role,
            skill=config.skill,
            source=config.source,
            split=assign_split(case_id, config.holdout),
            tags=tags,
            reverted=reverted,
            repo=config.repo,
            pr_number=intro_pr.number,
            root_causes=tuple(causes),
            input=ReviewInput(
                diff_stat=self._redact(diff_stat or f"PR #{intro_pr.number}"),
                diff_excerpt=self._redact(diff_text),
                base=intro_pr.merge_commit,
            ),
            review=RecordedReview(verdict="pass", findings=()),
            label=Label(
                verdict="fail",
                why=self._redact("; ".join(why_parts)),
                evidence=evidence,
                label_status="provisional",
            ),
        )

    def _build_clean_case(
        self,
        config: DatasetBuildConfig,
        cand: MergedPR,
        discarded: Counter[str],
    ) -> ReviewCase | None:
        diff_text = self._load_diff(config.repo, cand)
        if not diff_text:
            discarded["clean_empty_diff"] += 1
            return None
        if len(diff_text.encode("utf-8")) > config.max_diff_bytes:
            discarded["clean_diff_too_large"] += 1
            return None
        diff_stat = self._source.get_pr_diff_stat(config.repo, cand.number, cand.merge_commit)
        case_id = make_case_id(config.repo, cand.number)
        return ReviewCase(
            schema_version=1,
            id=case_id,
            role=config.role,
            skill=config.skill,
            source=config.source,
            split=assign_split(case_id, config.holdout),
            tags=("clean-pr",),
            reverted=False,
            repo=config.repo,
            pr_number=cand.number,
            root_causes=(),
            input=ReviewInput(
                diff_stat=self._redact(diff_stat or f"PR #{cand.number}"),
                diff_excerpt=self._redact(diff_text),
                base=cand.merge_commit,
            ),
            review=RecordedReview(verdict="pass", findings=()),
            label=Label(
                verdict="pass",
                why=f"Clean merged PR #{cand.number} with no subsequent fix in window",
                evidence=(cand.url,) if cand.url else (),
                label_status="provisional",
            ),
        )
