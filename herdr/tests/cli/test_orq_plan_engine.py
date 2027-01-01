"""CLI parser and wiring tests for ``herdr-orq plan --engine langgraph`` and ``plan-threads``."""

from __future__ import annotations

from herdr_kit.cli.orq import build_parser


def test_plan_engine_defaults_to_default_and_accepts_langgraph_checkpoint_flags() -> None:
    default_args = build_parser().parse_args(["plan", "add favorites"])
    assert default_args.engine == "default"
    assert default_args.resume is False
    assert default_args.thread_id is None
    assert default_args.checkpoint_db is None

    lg_args = build_parser().parse_args(
        [
            "plan",
            "--engine",
            "langgraph",
            "--thread-id",
            "plan-custom",
            "--resume",
            "--checkpoint-db",
            "state/test.sqlite",
            "add favorites",
        ]
    )
    assert lg_args.engine == "langgraph"
    assert lg_args.thread_id == "plan-custom"
    assert lg_args.resume is True
    assert lg_args.checkpoint_db == "state/test.sqlite"


def test_plan_threads_parser_supports_list_and_prune() -> None:
    list_args = build_parser().parse_args(["plan-threads", "--json"])
    assert list_args.command == "plan-threads"
    assert list_args.prune is False
    assert list_args.json is True

    prune_args = build_parser().parse_args(["plan-threads", "--prune", "--keep", "5"])
    assert prune_args.prune is True
    assert prune_args.keep == 5
