"""Application settings.

Every setting can be overridden with an environment variable prefixed ``PP990_``
(for example ``PP990_DB_PATH=/tmp/test.db``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"


def _env(name: str, default: str) -> str:
    return os.environ.get(f"PP990_{name}", default)


@dataclass(frozen=True)
class Settings:
    """Runtime configuration for the application."""

    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(DEFAULT_DATA_DIR))))
    db_filename: str = field(default_factory=lambda: _env("DB_FILENAME", "propublica.db"))
    api_base_url: str = field(
        default_factory=lambda: _env("API_BASE_URL", "https://projects.propublica.org/nonprofits/api/v2")
    )
    site_base_url: str = field(
        default_factory=lambda: _env("SITE_BASE_URL", "https://projects.propublica.org/nonprofits")
    )
    user_agent: str = field(
        default_factory=lambda: _env("USER_AGENT", "pp990-research-tool/0.1 (python-httpx)")
    )
    timeout_seconds: float = field(default_factory=lambda: float(_env("TIMEOUT", "30")))
    # Minimum pause between requests to ProPublica, to be a polite client.
    min_request_interval: float = field(default_factory=lambda: float(_env("MIN_REQUEST_INTERVAL", "0.5")))

    irs_base_url: str = field(
        default_factory=lambda: _env("IRS_BASE_URL", "https://apps.irs.gov/pub/epostcard/990/xml")
    )
    # Folder scanned by "Import all XML files in a folder" (default: ~/Downloads)
    import_dir: Path = field(default_factory=lambda: Path(_env("IMPORT_DIR", str(Path.home() / "Downloads"))))

    @property
    def db_path(self) -> Path:
        override = os.environ.get("PP990_DB_PATH")
        return Path(override) if override else self.data_dir / self.db_filename

    @property
    def xml_dir(self) -> Path:
        """990 XML files, stored as ``xml/<ein>/<object_id>.xml``."""
        return self.data_dir / "xml"

    @property
    def irs_cache_path(self) -> Path:
        """Which IRS archive holds which return (see ``pp990.irs``)."""
        return self.data_dir / "irs_archive.sqlite"


def get_settings() -> Settings:
    return Settings()
