"""InitWorkspace with fake ports: plan, apply, idempotency, LLM fallbacks and secrets."""

from __future__ import annotations

import json
from datetime import timedelta

from support.harness import builtin_harness
from support.workspace_fakes import (
    SECRET_CONTENT,
    FakeDocs,
    FakeRepo,
    FakeRunner,
    FakeScanner,
    FakeStore,
    FixedClock,
    node_repo,
)

from herdr_kit.shared.ports.agent_runner import AgentRequest, ToolPolicy
from herdr_kit.workspace.application.init_workspace import (
    Action,
    InitWorkspace,
    WorkspacePorts,
)
from herdr_kit.workspace.application.llm_steps import LlmSteps
from herdr_kit.workspace.application.ports import GitState
from herdr_kit.workspace.domain.classification import RepoKind
from herdr_kit.workspace.domain.docs import DocCategory
from herdr_kit.workspace.domain.file_policy import SECRET_GLOBS
from herdr_kit.workspace.domain.manifest import SummarySource

PARENT = "/work/Acme"


def scanner() -> FakeScanner:
    return FakeScanner(
        {
            "Acme-be": node_repo("firebase.json", "functions/", deps=("firebase-functions",)),
            "Acme-fe": node_repo(
                "e2e.config.ts", deps=("expo", "react"), scripts=("start", "test", "test:e2e")
            ),
        }
    )


def docs() -> FakeDocs:
    return FakeDocs(
        {
            "AuthKey_TEST.p8": SECRET_CONTENT,
            "roadmap.md": b"# Roadmap\n\nShip v2.",
            "web/README.md": b"# Acme web\n\nStatic site of the properties.",
            "web/build.mjs": b"import fs from 'fs';",
            "web/index.html": b"<html>HTML-BODY</html>",
            "web/propiedades/casa-1.html": b"<html>CASA</html>",
            "web/AuthKey_W.p8": SECRET_CONTENT,
            "shots/home.png": b"\x89PNG",
        }
    )


class World:
    def __init__(self, *, runner: FakeRunner | None = None) -> None:
        self.scanner = scanner()
        self.scanner.repos["Acme-be"].tracked = {
            "README.md": b"# Acme backend\n\nCloud functions of Acme.",
            "package.json": b'{"name": "acme-be"}',
            "functions/index.ts": b"export const api = onRequest(app);",
            "functions/service-account.json": SECRET_CONTENT,
            ".env.production": SECRET_CONTENT,
            "assets/logo.png": b"\x89PNG",
        }
        self.docs = docs()
        self.store = FakeStore()
        self.runner = runner if runner is not None else FakeRunner()
        self.clock = FixedClock()

    def use_case(self, *, llm: bool = True) -> InitWorkspace:
        ports = WorkspacePorts(self.scanner, self.docs, self.store, self.scanner)
        steps = LlmSteps(self.runner, builtin_harness()) if llm else None
        return InitWorkspace(PARENT, ports, self.clock, steps)


def test_apply_writes_profiles_digests_and_a_doc_index() -> None:
    world = World()

    report = world.use_case().run()

    manifest = world.store.manifest
    assert manifest is not None
    assert report.written
    assert manifest.parent == "Acme"
    assert manifest.generated_at == "2026-11-26T12:00:00+00:00"
    fe = manifest.repo("Acme-fe")
    assert fe is not None
    assert fe.kinds == (RepoKind.FRONTEND, RepoKind.E2E)
    assert fe.commands.e2e == "npm run test:e2e"
    assert fe.head_sha == "sha-1"
    assert fe.digest_path == "context/Acme-fe.md"
    assert fe.digest_source is SummarySource.LLM
    assert world.store.digests["Acme-fe"] == "# Digest\nLLM digest.\n"
    roadmap = manifest.doc("roadmap.md")
    assert roadmap is not None
    assert roadmap.category is DocCategory.EVOLUTIVO
    assert roadmap.summary == "LLM summary."
    assert [d.path for d in manifest.docs] == sorted(d.path for d in manifest.docs)


def test_repo_digests_run_read_only_in_the_repo_with_secrets_denied() -> None:
    world = World()

    world.use_case().run()

    digest_requests = [r for r in world.runner.requests if r.tools is ToolPolicy.READ_ONLY]
    assert sorted(r.cwd for r in digest_requests) == [f"{PARENT}/Acme-be", f"{PARENT}/Acme-fe"]
    assert all(r.denied_paths == SECRET_GLOBS for r in digest_requests)


def test_doc_summaries_run_without_tools_and_only_for_prose() -> None:
    world = World()

    world.use_case().run()

    summary_requests = [r for r in world.runner.requests if r.tools is ToolPolicy.NONE]
    documents = [r for r in summary_requests if "Summarize this document" in r.prompt]
    assert len(documents) == 1
    assert "Ship v2." in documents[0].prompt


def test_non_repo_folders_are_indexed_as_one_entry_each() -> None:
    world = World()

    report = world.use_case().run()

    manifest = world.store.manifest
    assert manifest is not None
    assert [d.path for d in manifest.docs] == ["AuthKey_TEST.p8", "roadmap.md", "shots/", "web/"]
    web = manifest.doc("web/")
    assert web is not None
    assert (web.category, web.summary, web.summary_source) == (
        DocCategory.FOLDER,
        "LLM folder summary.",
        SummarySource.LLM,
    )
    assert web.content_hash is not None
    assert "web/" in report.regenerated_docs


def test_folder_summaries_get_a_bundle_of_names_and_prose_only() -> None:
    world = World()

    world.use_case().run()

    folder = [r for r in world.runner.requests if "Summarize this folder `web/`" in r.prompt]
    assert len(folder) == 1
    prompt = folder[0].prompt
    assert folder[0].tools is ToolPolicy.NONE
    assert "Static site of the properties." in prompt
    assert "- web/propiedades/casa-1.html" in prompt
    assert "HTML-BODY" not in prompt
    assert "SECRET-CONTENT-XYZ" not in prompt
    assert "AuthKey_W" not in prompt
    assert "web/index.html" not in world.docs.touched
    assert "web/AuthKey_W.p8" not in world.docs.touched


def test_without_llm_folders_get_a_deterministic_description() -> None:
    world = World()

    world.use_case(llm=False).run()

    assert world.store.manifest is not None
    web = world.store.manifest.doc("web/")
    assert web is not None
    assert web.summary_source is SummarySource.DETERMINISTIC
    assert web.summary is not None
    assert web.summary.startswith("Folder with 5 files: 2 .html")


def test_a_folder_is_resummarized_only_when_its_listing_or_prose_changes() -> None:
    world = World()
    world.use_case().run()
    world.runner.requests.clear()
    world.docs.files["web/index.html"] = b"<html>changed</html>"

    assert world.use_case().run().regenerated_docs == ()
    assert world.runner.requests == []

    world.docs.files["web/propiedades/casa-2.html"] = b"<html></html>"

    assert world.use_case().run().regenerated_docs == ("web/",)
    world.docs.files["web/README.md"] = b"# Acme web v2"
    assert world.use_case().run().regenerated_docs == ("web/",)


def test_secret_files_are_listed_but_never_read_sent_or_stored() -> None:
    world = World()

    world.use_case().run()

    assert "AuthKey_TEST.p8" not in world.docs.touched
    assert "shots/home.png" not in world.docs.touched
    for request in world.runner.requests:
        assert "SECRET-CONTENT-XYZ" not in request.prompt
        assert "AuthKey_TEST.p8" not in request.prompt
    assert world.store.manifest is not None
    entry = world.store.manifest.doc("AuthKey_TEST.p8")
    assert entry is not None
    assert (entry.category, entry.summary, entry.content_hash) == (DocCategory.SECRET, None, None)
    serialized = json.dumps(world.store.manifest.to_document())
    assert "SECRET-CONTENT-XYZ" not in serialized


def test_no_llm_writes_deterministic_digests_and_summaries() -> None:
    world = World()

    world.use_case(llm=False).run()

    assert world.runner.requests == []
    manifest = world.store.manifest
    assert manifest is not None
    fe = manifest.repo("Acme-fe")
    assert fe is not None
    assert fe.digest_source is SummarySource.DETERMINISTIC
    assert "npm run test:e2e" in world.store.digests["Acme-fe"]
    roadmap = manifest.doc("roadmap.md")
    assert roadmap is not None
    assert (roadmap.summary, roadmap.summary_source) == ("Roadmap", SummarySource.DETERMINISTIC)


def test_plan_reads_but_writes_nothing_and_calls_no_llm() -> None:
    world = World()

    plan = world.use_case().plan()

    assert [r.action for r in plan.repos] == [Action.NEW, Action.NEW]
    assert world.store.manifest_writes == 0
    assert world.store.digests == {}
    assert world.runner.requests == []


def test_a_second_run_with_nothing_changed_writes_nothing() -> None:
    world = World()
    world.use_case().run()
    calls = len(world.runner.requests)
    world.clock.current += timedelta(hours=1)

    report = world.use_case().run()

    assert not report.written
    assert world.store.manifest_writes == 1
    assert len(world.runner.requests) == calls
    assert all(r.action is Action.UNCHANGED for r in world.use_case().plan().repos)


def test_only_the_repo_whose_head_moved_is_regenerated() -> None:
    world = World()
    world.use_case().run()
    world.runner.requests.clear()
    world.scanner.repos["Acme-be"].git = GitState("sha-2", "main", "main")

    report = world.use_case().run()

    assert report.regenerated_repos == ("Acme-be",)
    assert [r.cwd for r in world.runner.requests] == [f"{PARENT}/Acme-be"]
    assert world.store.manifest is not None
    be = world.store.manifest.repo("Acme-be")
    assert be is not None
    assert be.head_sha == "sha-2"


def test_a_changed_doc_is_resummarized_alone() -> None:
    world = World()
    world.use_case().run()
    world.runner.requests.clear()
    world.docs.files["roadmap.md"] = b"# Roadmap\n\nShip v3."

    report = world.use_case().run()

    assert report.regenerated_docs == ("roadmap.md",)
    assert len(world.runner.requests) == 1


def test_force_regenerates_everything() -> None:
    world = World()
    world.use_case().run()
    world.runner.requests.clear()

    report = world.use_case().run(force=True)

    assert report.regenerated_repos == ("Acme-be", "Acme-fe")
    assert report.regenerated_docs == ("roadmap.md", "shots/", "web/")


def test_a_missing_digest_file_regenerates_its_repo() -> None:
    world = World()
    world.use_case().run()
    del world.store.digests["Acme-fe"]

    assert world.use_case().run().regenerated_repos == ("Acme-fe",)


def test_a_failed_digest_falls_back_to_a_deterministic_one_and_is_retried_later() -> None:
    world = World(runner=FakeRunner(fail_for={"Acme-be"}))

    report = world.use_case().run()

    assert report.warnings == ("Acme-be: LLM digest failed, wrote a deterministic one: fake: boom",)
    assert world.store.manifest is not None
    be = world.store.manifest.repo("Acme-be")
    assert be is not None
    assert be.digest_source is SummarySource.DETERMINISTIC
    world.runner.fail_for.clear()
    assert world.use_case().run().regenerated_repos == ("Acme-be",)


def test_low_confidence_repos_are_refined_by_the_llm_from_names_only() -> None:
    world = World(runner=FakeRunner(kinds_answer='{"kinds": ["infra"]}'))
    world.scanner.repos["tools"] = node_repo("README.md", deps=("lodash",))

    world.use_case().run()

    assert world.store.manifest is not None
    tools = world.store.manifest.repo("tools")
    assert tools is not None
    assert tools.kinds == (RepoKind.INFRA,)
    assert tools.evidence[-1] == "llm: refined from library to infra"
    refine = [r for r in world.runner.requests if "Return only JSON" in r.prompt]
    assert len(refine) == 1
    assert refine[0].tools is ToolPolicy.NONE


def test_an_invalid_refinement_keeps_the_deterministic_kinds_with_a_warning() -> None:
    world = World(runner=FakeRunner(kinds_answer='{"kinds": ["spaceship"]}'))
    world.scanner.repos["tools"] = FakeRepo(node_repo("README.md").signals)

    report = world.use_case().run()

    assert world.store.manifest is not None
    tools = world.store.manifest.repo("tools")
    assert tools is not None
    assert tools.kinds == (RepoKind.LIBRARY,)
    assert any(w.startswith("tools: LLM classification ignored") for w in report.warnings)


def test_a_repo_that_disappeared_is_dropped() -> None:
    world = World()
    world.use_case().run()
    del world.scanner.repos["Acme-be"]

    report = world.use_case().run()

    assert report.written
    assert world.store.manifest is not None
    assert [r.name for r in world.store.manifest.repos] == ["Acme-fe"]


def test_an_untrusted_stored_manifest_is_rebuilt_with_a_warning() -> None:
    world = World()
    world.store.broken = True

    report = world.use_case().run()

    assert report.written
    assert report.warnings[0].startswith("stored manifest ignored, rebuilding it:")
    assert report.regenerated_repos == ("Acme-be", "Acme-fe")


def test_a_prose_file_the_source_refuses_is_listed_without_summary() -> None:
    world = World()
    world.docs.refused.add("roadmap.md")

    report = world.use_case().run()

    assert world.store.manifest is not None
    roadmap = world.store.manifest.doc("roadmap.md")
    assert roadmap is not None
    assert roadmap.summary is None
    assert any(w.startswith("roadmap.md: not summarized:") for w in report.warnings)


def digest_requests(runner: FakeRunner, repo: str) -> list[AgentRequest]:
    return [r for r in runner.requests if r.cwd == f"{PARENT}/{repo}" and "digest" in r.prompt]


def assert_bundled_digest(request: AgentRequest) -> None:
    assert request.tools is ToolPolicy.NONE
    assert "Cloud functions of Acme." in request.prompt
    assert "export const api" in request.prompt
    assert "- functions/index.ts" in request.prompt
    assert "SECRET-CONTENT-XYZ" not in request.prompt
    assert ".env.production" not in request.prompt


def test_a_backend_without_path_denies_digests_from_a_bundle_without_tools() -> None:
    world = World(runner=FakeRunner(path_denies=False))

    report = world.use_case().run()

    [request] = digest_requests(world.runner, "Acme-be")
    assert_bundled_digest(request)
    assert world.store.manifest is not None
    be = world.store.manifest.repo("Acme-be")
    assert be is not None
    assert be.digest_source is SummarySource.LLM
    assert report.warnings == ()


def test_a_path_deny_refusal_mid_run_falls_back_to_the_bundle() -> None:
    world = World(runner=FakeRunner(refuses_denies=True))

    report = world.use_case().run()

    [request] = digest_requests(world.runner, "Acme-be")
    assert_bundled_digest(request)
    assert report.warnings == ()
