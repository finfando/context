"""ctxhub: Python SDK for the open Context Hub.

>>> from ctxhub import Client, FileEntry, SkillEntry
>>> hub = Client("http://localhost:8000")
>>> hub.push_agent("assistant", files={"AGENTS.md": FileEntry(content="You are helpful.")})
>>> hub.pull_agent("assistant:production").text("AGENTS.md")
"""

__version__ = "0.1.0"

from .client import Client  # noqa: E402
from .errors import AuthError, ConflictError, CtxhubError, NotFoundError, ValidationError  # noqa: E402
from .identifiers import Identifier, parse_identifier  # noqa: E402
from .schemas import (  # noqa: E402
    AgentContext,
    AgentEntry,
    Commit,
    CommitResult,
    Diff,
    FileEntry,
    FlatContext,
    Repo,
    SkillContext,
    SkillEntry,
)

__all__ = [
    "AgentContext",
    "AgentEntry",
    "AuthError",
    "Client",
    "Commit",
    "CommitResult",
    "ConflictError",
    "CtxhubError",
    "Diff",
    "FileEntry",
    "FlatContext",
    "Identifier",
    "NotFoundError",
    "Repo",
    "SkillContext",
    "SkillEntry",
    "ValidationError",
    "parse_identifier",
]
