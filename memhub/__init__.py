"""Agent Memory Hub: personal, GitHub-native memory shared by all your agents."""

__version__ = "0.3.0"
__all__ = ["MemoryHub"]


def __getattr__(name: str):
    # Lazy so the per-turn hook (`python -m memhub.hook`) starts without loading the server stack.
    if name == "MemoryHub":
        from .hub import MemoryHub

        return MemoryHub
    raise AttributeError(name)
