"""Kestrel: a local-first agent harness for small local models."""

from kestrel.__about__ import __version__
from kestrel.runtime import run
from kestrel.team import TeamResult, run_team

__all__ = ["TeamResult", "__version__", "run", "run_team"]
