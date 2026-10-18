"""
Manhattan-AI terminal agent.

Layering (strictly one-directional):

    manhattan.cli      ->  manhattan.agent  ->  knowledge.gateway
    (terminal I/O)         (orchestration)      (security boundary)

``manhattan.agent`` never imports from ``manhattan.cli``. The agent core is
therefore reusable by any future front-end (editor bridge, IPC service)
without dragging terminal code along.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.2.0"
