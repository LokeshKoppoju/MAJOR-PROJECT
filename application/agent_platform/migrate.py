"""Explicit additive agent-platform schema installation (existing business DB untouched)."""

from .store import Store

if __name__ == "__main__":
    Store().migrate()
    print("Agent task and messaging schema installed.")
