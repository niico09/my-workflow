"""``herdr-flow wait <key> --until pr|approved|capped``: block until a flow milestone.

Exit codes: 0 the target was reached, 3 the round cap was reached while waiting for
``pr`` or ``approved``, 7 the timeout expired, 1 usage or configuration error.
With ``--json`` stdout is exactly one JSON object with ``key``, ``until``, ``state``
(``reached``, ``capped`` or ``timeout``), ``pr_url`` (only when the flow has one),
``round``, ``elapsed_s`` and, when the PR was found but not accepted as the delivery,
``delivery_issue`` (what to run to fix it).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from herdr_kit.adapters.flow_config_file import load_flow_config
from herdr_kit.adapters.fs_flow_state import FilesystemFlowStore
from herdr_kit.adapters.system_clock import SystemClock
from herdr_kit.cli.exit_codes import EXIT_CAP, EXIT_OK, EXIT_TIMEOUT
from herdr_kit.flow.application.wait import FlowWaiter, WaitRequest, WaitResult
from herdr_kit.flow.domain.flow_key import FlowKey, resolve_agents
from herdr_kit.flow.domain.progress import WaitState, WaitTarget

if TYPE_CHECKING:
    import argparse

    from herdr_kit.shared.ports.clock import Clock
    from herdr_kit.shared.ports.flow_state import FlowStateStore

DEFAULT_POLL_S = 5.0
EXIT_BY_STATE = {
    WaitState.REACHED: EXIT_OK,
    WaitState.CAPPED: EXIT_CAP,
    WaitState.TIMEOUT: EXIT_TIMEOUT,
}


# argparse exposes no public type for the object add_subparsers() returns.
type SubParsers = argparse._SubParsersAction[argparse.ArgumentParser]  # pyright: ignore[reportPrivateUsage]


def add_wait_parser(sub: SubParsers) -> None:
    """Register the ``wait`` subcommand on herdr-flow's subparsers."""
    wait = sub.add_parser("wait", help="block until a flow has a PR, is approved, or is capped")
    wait.add_argument("key", help="flow key repo[@branch][#instance]")
    wait.add_argument("--until", required=True, choices=[target.value for target in WaitTarget])
    wait.add_argument("--timeout", type=float, help="give up after SECONDS (default: never)")
    wait.add_argument(
        "--poll",
        type=float,
        default=DEFAULT_POLL_S,
        help=f"seconds between checks (default {DEFAULT_POLL_S:g})",
    )
    wait.add_argument("--json", action="store_true", help="print one JSON object")
    wait.set_defaults(func=cmd_wait)


def cmd_wait(args: argparse.Namespace) -> int:
    return run_wait(args, FilesystemFlowStore(args.state_dir), SystemClock())


def run_wait(args: argparse.Namespace, store: FlowStateStore, clock: Clock) -> int:
    """Resolve the flow key against the config, wait, print, map the state to an exit code."""
    config = load_flow_config(args.config)
    key = FlowKey.parse(args.key)
    settings = config.repo_settings(key.repo)
    gates = config.repo_gates(key.repo)
    state = store.for_key(args.key)
    # The same key checks every command applies, with the suffix the flow was armed with.
    resolve_agents(key, settings.worker, gates, state.agent_suffix())
    request = WaitRequest(
        key=args.key,
        target=WaitTarget(args.until),
        gates=tuple(gates),
        max_rounds=settings.max_rounds,
        timeout_s=args.timeout,
        poll_s=args.poll,
    )
    result = FlowWaiter(state, clock).wait(request)
    print(render_json(result) if args.json else render_text(result))
    return EXIT_BY_STATE[result.state]


def render_json(result: WaitResult) -> str:
    payload: dict[str, object] = {
        "key": result.key,
        "until": result.target.value,
        "state": result.state.value,
    }
    if result.pr_url is not None:
        payload["pr_url"] = result.pr_url
    payload["round"] = result.round
    if result.delivery_issue is not None:
        payload["delivery_issue"] = result.delivery_issue
    payload["elapsed_s"] = round(result.elapsed_s, 3)
    return json.dumps(payload, ensure_ascii=False)


def render_text(result: WaitResult) -> str:
    line = (
        f"{result.key}: {result.state.value} (until {result.target.value}), "
        f"round {result.round}/{result.max_rounds}"
    )
    line = f"{line}, PR {result.pr_url}" if result.pr_url else line
    if result.delivery_issue:
        line = f"{line}\n  delivery not accepted: {result.delivery_issue}"
    return line
