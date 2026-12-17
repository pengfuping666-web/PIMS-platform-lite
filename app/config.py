"""Environment-driven application settings.

All paths default to locations inside the project root so that a copied
project directory remains self-contained and portable.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _env_path(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    return Path(value).expanduser().resolve() if value else default.resolve()


@dataclass(frozen=True)
class AppSettings:
    """Runtime settings, all overridable through environment variables."""

    mech_hub_dir: Path
    pics_db_path: Path
    workspace_dir: Path
    species_anchor_path: Path
    app_host: str
    app_port: int
    max_workers: int

    @classmethod
    def from_env(cls) -> "AppSettings":
        cpu = os.cpu_count() or 1
        workspace = _env_path("WORKSPACE_DIR", PROJECT_ROOT / "workspace")
        # This runtime exports a generic WORKSPACE_DIR that may point outside
        # the project.  Keep artifacts inside the project unless an external
        # Docker-style volume is explicitly authorised.
        if not workspace.is_relative_to(PROJECT_ROOT) and os.environ.get(
            "PICS_ALLOW_EXTERNAL_WORKSPACE"
        ) != "1":
            workspace = (PROJECT_ROOT / "workspace").resolve()
        return cls(
            mech_hub_dir=_env_path("MECH_HUB_DIR", PROJECT_ROOT / "mech_hub"),
            pics_db_path=_env_path("PICS_DB_PATH", PROJECT_ROOT / "local_db" / "pics.sqlite"),
            workspace_dir=workspace,
            species_anchor_path=_env_path(
                "SPECIES_ANCHOR_PATH", PROJECT_ROOT / "scripts" / "species_canonical_anchor.json"
            ),
            app_host=os.environ.get("APP_HOST", "127.0.0.1"),
            app_port=int(os.environ.get("APP_PORT", "8080")),
            max_workers=int(os.environ.get("MAX_WORKERS", str(max(1, min(4, cpu))))),
        )

    def ensure_workspace(self) -> None:
        (self.workspace_dir / "runs").mkdir(parents=True, exist_ok=True)