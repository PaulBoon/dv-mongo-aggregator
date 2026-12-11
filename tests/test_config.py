from dvagg.config import Settings


SETTING_ENV_VARS = (
    "DVAGG_MONGO_URI",
    "DVAGG_DB_NAME",
    "DVAGG_COLL_NAME",
    "DVAGG_MAX_TIME_MS",
    "DVAGG_CONFIG_FILE",
)


def clear_setting_env(monkeypatch):
    for name in SETTING_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_defaults(monkeypatch, tmp_path):
    clear_setting_env(monkeypatch)
    monkeypatch.chdir(tmp_path)

    assert Settings().model_dump() == {
        "mongo_uri": "mongodb://localhost:27017",
        "db_name": "dv_metadata",
        "coll_name": "docs",
        "max_time_ms": 300_000,
    }


def test_settings_load_yaml_file(monkeypatch, tmp_path):
    clear_setting_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text(
        "mongo_uri: mongodb://mongo.example:27018\n"
        "db_name: archive\n"
        "coll_name: records\n"
        "max_time_ms: 1234\n"
    )

    settings = Settings()

    assert settings.model_dump() == {
        "mongo_uri": "mongodb://mongo.example:27018",
        "db_name": "archive",
        "coll_name": "records",
        "max_time_ms": 1234,
    }


def test_environment_variables_override_yaml(monkeypatch, tmp_path):
    clear_setting_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text(
        "mongo_uri: mongodb://from-file\n"
        "db_name: from_file\n"
        "coll_name: from_file\n"
        "max_time_ms: 1234\n"
    )
    monkeypatch.setenv("DVAGG_MONGO_URI", "mongodb://from-env")
    monkeypatch.setenv("DVAGG_DB_NAME", "from_env")
    monkeypatch.setenv("DVAGG_COLL_NAME", "from_env")
    monkeypatch.setenv("DVAGG_MAX_TIME_MS", "5678")

    settings = Settings()

    assert settings.model_dump() == {
        "mongo_uri": "mongodb://from-env",
        "db_name": "from_env",
        "coll_name": "from_env",
        "max_time_ms": 5678,
    }


def test_config_file_environment_variable_selects_yaml(monkeypatch, tmp_path):
    clear_setting_env(monkeypatch)
    config_file = tmp_path / "custom.yaml"
    config_file.write_text("db_name: custom\n")
    monkeypatch.setenv("DVAGG_CONFIG_FILE", str(config_file))

    assert Settings().db_name == "custom"
