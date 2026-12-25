"""What makes Vocenna an assistant and not a command runner: what it remembers about the user and
how it learns from finished tasks. Modelled on the harness of the owner's phone agent, Mode."""

from .memory import Memory, MemoryItem

__all__ = ["Memory", "MemoryItem"]
