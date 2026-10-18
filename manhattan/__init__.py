"""Manhattan-AI terminal agent.

Layering is one-way: manhattan.cli -> manhattan.agent -> knowledge.gateway.
The agent core never imports terminal code.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.2.0"
