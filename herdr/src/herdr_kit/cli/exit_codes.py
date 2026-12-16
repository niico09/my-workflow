"""herdr-kit exit codes (herdr-flow, herdr-init, herdr-orq), in one place so none collide.

2 is argparse's own code for a command line it cannot parse; 97 is reserved by the test
suite's fake tools for "no canned answer"; 130 follows the shell's Ctrl-C convention.
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_USAGE = 1
"""Usage or configuration error (any FlowError)."""
EXIT_CAP = 3
"""Round cap reached: the relay stopped and a human decides."""
EXIT_GATE = 4
"""Pre-commit gate refused the commit."""
EXIT_HERDR = 5
"""herdr refused a command or is unreachable."""
EXIT_LOCKED = 6
"""Another drain holds the flow's lock."""
EXIT_TIMEOUT = 7
"""``wait`` gave up before the flow reached its target."""
EXIT_PARTIAL = 8
"""``herdr-init`` finished, but some LLM steps fell back to deterministic output."""
EXIT_PLAN_INVALID = 9
"""``herdr-orq``: the planner's answer was still invalid after the repair round."""
EXIT_AGENT = 10
"""``herdr-orq``: the LLM backend failed (after any fallback)."""
EXIT_RUN_FAILED = 11
"""``herdr-orq``: a task's flow was capped or failed, so the run cannot integrate."""
EXIT_ALREADY_ARMED = 12
"""``herdr-flow arm``: the flow's agents are alive; nothing was applied."""
EXIT_VERIFY_FAILED = 13
"""``herdr-orq``: verification failed (merge conflict, QA stack or E2E); see report.md."""
EXIT_CHECK_FAILED = 14
"""``herdr-orq eval-traces``: a trace check failed, or a case did not give what it expects."""
EXIT_INTERRUPTED = 130
"""``herdr-orq``: interrupted (Ctrl-C); the run is persisted and resumable."""
EXIT_NOT_PROMOTED = 14
"""``herdr-orq gate``: the candidate harness regressed a failure rate or improved none."""
EXIT_INSUFFICIENT = 15
"""``herdr-orq gate``: a harness has fewer runs than ``--min-runs``; nothing was decided."""
EXIT_NOTHING_TO_PROPOSE = 16
"""``herdr-orq propose``: the harness has no failures in the journals; no LLM was called."""
