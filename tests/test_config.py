"""Unit tests for AppConfig and environment configuration loader."""

from dataclasses import FrozenInstanceError
import os
from pathlib import Path
import pytest
from messaging_app.config import AppConfig

CONFIG_ENV_VARS = [
    "SERVER_IP",
    "SERVER_PORT",
    "LOCAL_DB_PATH",
]


@pytest.fixture(autouse=True)
def isolate_config_env():
    """Ensure AppConfig-related environment variables do not leak across tests."""
    original_values = {
        key: os.environ[key] for key in CONFIG_ENV_VARS if key in os.environ
    }
    yield
    for key in CONFIG_ENV_VARS:
        if key in original_values:
            os.environ[key] = original_values[key]
        else:
            os.environ.pop(key, None)


def test_config_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    empty_env = tmp_path / ".empty_env"
    empty_env.write_text("", encoding="utf-8")

    for key in CONFIG_ENV_VARS:
        monkeypatch.delenv(key, raising=False)

    config = AppConfig.from_env(env_path=empty_env)
    assert config.server_ip == "127.0.0.1"
    assert config.server_port == 9000
    assert config.client_user_id == ""
    assert config.client_username == ""
    assert config.client_display_name == ""
    assert config.local_db_path == Path("data/chat_cache.db")


def test_config_custom_values_ignore_env_user(tmp_path: Path):
    custom_env = tmp_path / ".custom_env"
    custom_env.write_text(
        "SERVER_IP=192.168.1.50\n"
        "SERVER_PORT=8080\n"
        "CLIENT_USER_ID=user_charlie\n"
        "CLIENT_USERNAME=charlie\n"
        "CLIENT_DISPLAY_NAME=Charlie Brown\n"
        "LOCAL_DB_PATH=data/custom.db\n",
        encoding="utf-8",
    )
    config = AppConfig.from_env(env_path=custom_env)
    assert config.server_ip == "192.168.1.50"
    assert config.server_port == 8080
    assert config.local_db_path == Path("data/custom.db")
    # User identity is supplied via login screen, not .env
    assert config.client_user_id == ""
    assert config.client_username == ""
    assert config.client_display_name == ""


def test_config_user_db_path():
    config = AppConfig(
        server_ip="127.0.0.1",
        server_port=9000,
        local_db_path=Path("data/chat_cache.db"),
    )
    assert config.user_db_path("@Alice") == Path("data/chat_cache_alice.db")
    assert config.user_db_path("bob_1") == Path("data/chat_cache_bob_1.db")


def test_config_invalid_port_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SERVER_PORT", raising=False)
    invalid_env = tmp_path / ".invalid_port_env"
    invalid_env.write_text("SERVER_PORT=not_a_number\n", encoding="utf-8")
    config = AppConfig.from_env(env_path=invalid_env)
    assert config.server_port == 9000


def test_config_immutable():
    config = AppConfig(
        server_ip="127.0.0.1",
        server_port=9000,
        local_db_path=Path("data/chat_cache.db"),
    )
    with pytest.raises(FrozenInstanceError):
        config.server_ip = "10.0.0.1"  # type: ignore[misc]
