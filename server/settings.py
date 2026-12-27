"""Settings from the environment: KAVALIS_<NAME> first, else the older HAANJI_<NAME>."""
import os


def setting(name: str) -> str | None:
    return os.environ.get(f"KAVALIS_{name}") or os.environ.get(f"HAANJI_{name}")
