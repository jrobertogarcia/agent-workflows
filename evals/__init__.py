"""Zero-dependency behavioral evaluation harness for agent-workflows."""

from __future__ import annotations

from typing import Any

from evals.adapters import AdapterRequest, AdapterResult, EvalAdapter

__version__ = "0.1.0"

__all__ = [
    "AdapterRequest",
    "AdapterResult",
    "EvalAdapter",
    "__version__",
    "run_suite",
]


def __getattr__(name: str) -> Any:
    if name == "run_suite":
        from evals.runner import run_suite

        return run_suite
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
