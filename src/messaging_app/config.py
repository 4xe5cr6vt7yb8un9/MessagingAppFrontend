"""Application configuration loader from .env file."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from dotenv import load_dotenv


@dataclass(frozen=True)
class AppConfig:
    """Strongly typed application configuration settings."""

    server_ip: str
    server_port: int
    local_db_path: Path = Path("data/chat_cache.db")
    client_user_id: str = ""
    client_username: str = ""
    client_display_name: str = ""

    @classmethod
    def from_env(cls, env_path: Path | None = None) -> AppConfig:
        """Load connection and storage configuration from .env or environment variables."""
        if env_path is not None:
            if env_path.exists():
                load_dotenv(env_path, override=True)
        else:
            load_dotenv(override=False)

        server_port_str = os.getenv("SERVER_PORT", "9000")
        try:
            server_port = int(server_port_str)
        except ValueError:
            server_port = 9000

        return cls(
            server_ip=os.getenv("SERVER_IP", "127.0.0.1"),
            server_port=server_port,
            local_db_path=Path(os.getenv("LOCAL_DB_PATH", "data/chat_cache.db")),
        )

    def user_db_path(self, username: str) -> Path:
        """Derive a per-user SQLite cache path scoped to the authenticated @username."""
        clean = username.strip().lstrip("@").lower()
        safe = re.sub(r"[^a-z0-9_-]", "_", clean) or "user"
        base = self.local_db_path
        suffix = base.suffix or ".db"
        return base.with_name(f"{base.stem}_{safe}{suffix}")
