"""NiceGUI entry point.

The service container is acquired lazily per request; importing this module
never opens the PICS database or starts worker processes.
"""

from __future__ import annotations

from nicegui import app as nicegui_app
from nicegui import ui
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.interface.gui import get_services
from app.interface.gui.compare_page import build_compare_page
from app.interface.gui.design_page import build_design_page
from app.interface.gui.pics_quant_page import build_pics_quant_page


@ui.page("/")
def home_page() -> None:
    ui.add_head_html("<title>PICS Kinetics Platform</title>")
    services = get_services()
    with ui.column().classes("p-8 gap-4"):
        ui.label("PICS Kinetics Platform").classes("text-3xl font-bold")
        ui.label(
            "Mechanism screening, Cantera reactor simulation, PICS quantification and provenance-aware comparison."
        ).classes("text-base")
        with ui.row().classes("gap-4"):
            ui.link("Experiment design", "design").classes("text-lg")
            ui.link("PICS quantification", "pics").classes("text-lg")
            ui.link("Compare & report", "compare").classes("text-lg")
        ui.label(f"Mechanism hub: {services.settings.mech_hub_dir}").classes("text-sm text-gray-600")
        ui.label(f"PICS database: {services.settings.pics_db_path}").classes("text-sm text-gray-600")


@ui.page("/design")
def design_page() -> None:
    build_design_page()


@ui.page("/pics")
def pics_page() -> None:
    build_pics_quant_page()


@ui.page("/compare")
def compare_page() -> None:
    build_compare_page()


class _RelativeAssetPaths(BaseHTTPMiddleware):
    """Rewrite NiceGUI's absolute ``/_nicegui/...`` URLs to relative ones.

    The preview gateway forwards ``/be-api/cc-preview/<path>`` after stripping
    the prefix.  Relative asset URLs then resolve inside the prefix, so the same
    build works directly on ``127.0.0.1:5005`` and behind the gateway.
    """

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        content_type = response.headers.get("content-type", "")
        if response.status_code == 200 and content_type.startswith("text/html"):
            body = b"".join([chunk async for chunk in response.body_iterator])
            body = body.replace(b'="/_nicegui/', b'="_nicegui/')
            headers = {
                key: value
                for key, value in response.headers.items()
                if key.lower() not in ("content-length", "content-encoding")
            }
            return Response(content=body, status_code=200, headers=headers, media_type="text/html")
        return response


def main() -> None:
    settings = get_services().settings
    nicegui_app.add_middleware(_RelativeAssetPaths)
    ui.run(
        host=settings.app_host,
        port=settings.app_port,
        title="PICS Kinetics Platform",
        reload=False,
        show=False,
        gzip_middleware_factory=None,
    )


if __name__ in {"__main__", "__mp_main__"}:
    main()