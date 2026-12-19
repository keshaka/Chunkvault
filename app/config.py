"""Settings: defaults < config.yaml < environment variables."""

import os
from pathlib import Path
from typing import Literal

from pydantic import ByteSize, Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

MIB = 1024 * 1024


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHUNKVAULT_", extra="forbid")

    placement_strategy: Literal["best_fit"] = "best_fit"
    replication_factor: int = Field(default=2, ge=1)
    safety_margin: ByteSize = Field(default=ByteSize(200 * MIB), ge=0)
    credentials_file: Path = Path("credentials.json")
    token_dir: Path = Path("tokens")
    drive_folder: str = Field(default="chunkvault-data", min_length=1)
    database_url: str = "sqlite:///data/chunkvault.db"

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
        return init_settings, env_settings, yaml_settings
