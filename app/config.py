"""Settings: defaults < config.yaml < .env < environment variables."""

import os
from pathlib import Path
from typing import Any

from pydantic import ByteSize, Field, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from app.core.crypto import parse_key
from app.core.placement import Strategy

KIB = 1024
MIB = 1024 * KIB


class _SharedDotEnv(DotEnvSettingsSource):
    """Reads .env but ignores entries for other programs, such as Docker Compose."""

    def __call__(self) -> dict[str, Any]:
        known = self.settings_cls.model_fields
        return {name: value for name, value in super().__call__().items() if name in known}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CHUNKVAULT_",
        env_file=".env",
        extra="forbid",
        hide_input_in_errors=True,  # the input may be a secret
    )

    placement_strategy: Strategy = "best_fit"
    chunk_size: ByteSize = Field(default=ByteSize(8 * MIB), ge=256 * KIB)
    replication_factor: int = Field(default=2, ge=1)
    safety_margin: ByteSize = Field(default=ByteSize(200 * MIB), ge=0)
    encrypt_by_default: bool = False
    encryption_key: SecretStr | None = None
    metadata_backups_to_keep: int = Field(default=7, ge=1)
    credentials_file: Path = Path("credentials.json")
    token_dir: Path = Path("tokens")
    cache_dir: Path = Path("cache")
    cache_size: ByteSize = Field(default=ByteSize(1024 * MIB), ge=0)
    metadata_backup_hours: float = Field(default=24, ge=0)
    allowed_hosts: list[str] = ["localhost", "127.0.0.1"]
    drive_folder: str = Field(default="chunkvault-data", min_length=1)
    database_url: str = "sqlite:///data/chunkvault.db"

    @field_validator("encryption_key")
    @classmethod
    def _check_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value:
            parse_key(value.get_secret_value())
        return value

    def key(self) -> bytes | None:
        return parse_key(self.encryption_key.get_secret_value()) if self.encryption_key else None

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        config_file = Path(os.environ.get("CHUNKVAULT_CONFIG", "config.yaml"))
        yaml_settings = YamlConfigSettingsSource(settings_cls, yaml_file=config_file)
        return init_settings, env_settings, _SharedDotEnv(settings_cls), yaml_settings
