"""Native workflow package with lazily loaded CLI convenience exports."""

__all__ = ["main", "generate_single_plist"]


def __getattr__(name):
    if name in __all__:
        from . import cli

        return getattr(cli, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()) | set(__all__))
