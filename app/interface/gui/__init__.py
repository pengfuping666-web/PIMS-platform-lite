"""NiceGUI interface package with a lazy service container."""

from __future__ import annotations

from app.services import ServiceContainer

_SERVICES: ServiceContainer | None = None


def get_services() -> ServiceContainer:
    """Build the container on first use (never at module import time)."""

    global _SERVICES
    if _SERVICES is None:
        _SERVICES = ServiceContainer.build()
    return _SERVICES


def reset_services() -> None:
    """Close and drop the cached container (tests and shutdown)."""

    global _SERVICES
    if _SERVICES is not None:
        _SERVICES.close()
        _SERVICES = None