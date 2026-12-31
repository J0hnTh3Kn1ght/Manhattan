"""Manhattan agent core: conversation, model transport, tools and the loop.

Front-end independent. It never imports terminal code.
"""

from .loop import Agent
from .model import LlamaServerClient
from .tools import ToolRegistry

__all__ = ["Agent", "LlamaServerClient", "ToolRegistry"]
