"""Errors of the flow domain.

Every error here is a usage or configuration problem the human can fix; the CLI maps
the whole family to exit code 1, so subclasses only add precision for callers that
want to tell them apart.
"""

from __future__ import annotations


class FlowError(Exception):
    """Configuration or usage problem."""


class ConfigError(FlowError):
    """``flow.json`` is missing, malformed or has an invalid entry."""


class UnknownRepoError(ConfigError):
    """A flow key or command names a repo that ``flow.json`` does not configure."""


class AgentNameTooLongError(FlowError):
    """A flow key's suffix would push an agent name past herdr's length limit."""


class InvalidAgentSuffixError(FlowError):
    """An agent suffix is not lowercase ``[a-z0-9]+``."""


class AlreadyArmedError(FlowError):
    """``arm`` refused because the flow's agents are alive; nothing was applied."""


class AgentSuffixInUseError(FlowError):
    """Another live flow of the same repo already drives agents with this suffix."""


class CorruptStateError(FlowError):
    """A flow's persisted state holds a value that cannot be read back."""


class TaskFileError(FlowError):
    """The task file given to ``arm --task-file`` is missing, unreadable or blank."""


class InvalidWaitError(FlowError):
    """``wait`` was asked for a negative timeout or a non-positive poll interval."""
