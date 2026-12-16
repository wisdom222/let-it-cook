"""Choose the OS input backend: dry-run records events, live posts them."""

from __future__ import annotations


from .quartz import DryRunBackend


def live_backend():
    from .quartz import QuartzBackend

    return QuartzBackend()


def make_input_backend(live: bool):
    return live_backend() if live else DryRunBackend()
