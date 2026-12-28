import pytest

from letitcook.config import ConfigError, load_config


@pytest.mark.parametrize("value", ['"NAME"', "false", "[4]", '[""]', '["  "]', '["A=B"]', '[["A"]]'])
def test_key_names_are_validated_before_lookup(tmp_path, value):
    path = tmp_path / "settings.toml"
    path.write_text(f"[key_envs]\nopenai = {value}")
    with pytest.raises(ConfigError, match="key_envs") as error:
        load_config(path)
    assert str(path) in str(error.value)


def test_variable_lists_keep_order_and_protect_nonstandard_names(tmp_path, monkeypatch):
    from letitcook.redact import redact

    path = tmp_path / "settings.toml"
    path.write_text('[key_envs]\nopenai = ["FIRST_VAR", "SECOND_VAR"]\ngemini = []')
    monkeypatch.setenv("FIRST_VAR", "first-value-for-unit-test")
    monkeypatch.setenv("SECOND_VAR", "second-value-for-unit-test")
    monkeypatch.setenv("GEMINI_API_KEY", "third-value-for-unit-test")
    cfg = load_config(path)
    assert cfg.api_key_source("openai") == "FIRST_VAR" and cfg.api_key("gemini") is None
    assert "value-for-unit-test" not in redact("first-value-for-unit-test and second-value-for-unit-test")
    monkeypatch.delenv("FIRST_VAR")
    assert cfg.api_key_source("openai") == "SECOND_VAR"


def test_do_not_repeat_accidentally_pasted_values_in_errors(tmp_path, monkeypatch):
    from letitcook.cli import _apply_key_envs
    from letitcook.config import Config

    value = "fixture/secret-value-for-unit-test"
    path = tmp_path / "settings.toml"
    for key in ("key_envs", "keys", "max_turns", "risk_threshold"):
        path.write_text(f'{key} = "{value}"')
        with pytest.raises(ConfigError) as error:
            load_config(path)
        assert value not in str(error.value)
    monkeypatch.setenv("LET_IT_COOK_FPS", value)
    path.write_text("")
    with pytest.raises(ConfigError) as error:
        load_config(path)
    assert value not in str(error.value)
    for pair in (value, f"openai={value}"):
        with pytest.raises((ConfigError, SystemExit)) as error:
            _apply_key_envs(Config(), [pair])
        assert value not in str(error.value)


@pytest.mark.parametrize(
    "setting", ['keys = "dummy"', "[keys]\nopenai = false", 'base_urls = ["dummy"]', "[base_urls]\nopenai = 42"]
)
def test_invalid_provider_maps_fail_at_config_load(tmp_path, setting):
    path = tmp_path / "letitcook.toml"
    path.write_text(setting + "\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="keys|base_urls"):
        load_config(path)
