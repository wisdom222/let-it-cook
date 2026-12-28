"""A TOML value must match the field it sets.

tomllib keeps strings, numbers and booleans apart, so without a check a
quoted number is stored as a str and only crashes where it is used, far from
the config file that caused it.
"""

from codecs import BOM_UTF8

import pytest

from letitcook.config import ConfigError, load_config


def write(tmp_path, text: str):
    path = tmp_path / "letitcook.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_utf8_config_with_a_byte_order_mark(tmp_path, monkeypatch):
    monkeypatch.delenv("LET_IT_COOK_PROVIDER", raising=False)
    path = tmp_path / "letitcook.toml"
    path.write_bytes(BOM_UTF8 + b'provider = "fake:demo"\r\n')
    assert load_config(path).provider == "fake:demo"


@pytest.mark.parametrize("body", [b"max_turns = [", b"# invalid UTF-8: \xff"])
def test_invalid_config_after_utf8_bom_is_rejected(tmp_path, body):
    path = tmp_path / "letitcook.toml"
    path.write_bytes(BOM_UTF8 + body)
    with pytest.raises(ConfigError, match="letitcook.toml"):
        load_config(path)


def test_quoted_number_is_rejected_at_load_time(tmp_path):
    # Before: cfg.max_turns == "6" and the brain dies in range(max_turns + 1)
    # with 'can only concatenate str (not "int") to str'.
    with pytest.raises(ValueError, match="max_turns"):
        load_config(write(tmp_path, 'max_turns = "6"\n'))


def test_string_for_a_list_field_is_rejected(tmp_path):
    # Before: the string is iterated character by character as bundle ids.
    with pytest.raises(ValueError, match="exclude_bundle_ids"):
        load_config(write(tmp_path, 'exclude_bundle_ids = "com.apple.Safari"\n'))


def test_string_for_a_boolean_field_is_rejected(tmp_path):
    # Before: "false" is a truthy string, so the setting silently did nothing.
    with pytest.raises(ValueError, match="dry_run"):
        load_config(write(tmp_path, 'dry_run = "false"\n'))


def test_boolean_for_an_integer_field_is_rejected(tmp_path):
    # bool is an int subclass, but max_turns = true is a mistake, not 1.
    with pytest.raises(ValueError, match="max_turns"):
        load_config(write(tmp_path, "max_turns = true\n"))


def test_integer_is_accepted_for_a_float_field(tmp_path):
    # TOML users write fps = 4, not 4.0; keep that working, as a float.
    cfg = load_config(write(tmp_path, "fps = 4\n"))
    assert cfg.fps == 4.0 and isinstance(cfg.fps, float)


@pytest.mark.parametrize("number", ["-0.01", "1.01", "60", "inf", "-inf", "nan"])
def test_risk_threshold_rejects_unsafe_values_from_each_source(tmp_path, monkeypatch, number):
    from letitcook.safety.gate import SafetyGate

    path = write(tmp_path, f"risk-threshold = {number}\n")
    with pytest.raises(ConfigError, match="risk_threshold") as error:
        load_config(path)
    assert path.name in str(error.value)
    path.write_text("")
    with pytest.raises(ConfigError, match="risk_threshold"):
        load_config(path, {"risk_threshold": float(number)})
    monkeypatch.setenv("LET_IT_COOK_RISK_THRESHOLD", number)
    with pytest.raises(ConfigError, match="LET_IT_COOK_RISK_THRESHOLD"):
        load_config(path)
    with pytest.raises(ConfigError, match="risk_threshold"):
        SafetyGate(threshold=float(number))


@pytest.mark.parametrize("value", [0, 0.01, 0.5, 1])
def test_threshold_is_a_fraction_including_the_endpoints(tmp_path, value):
    assert load_config(write(tmp_path, f"risk_threshold = {value}")).risk_threshold == value


@pytest.mark.parametrize("name", ["fps", "heartbeat_s", "risk_timeout_s", "pointer_max_seconds", "max_seconds"])
def test_nonfinite_or_unrepresentable_numbers_stop_before_the_session(tmp_path, name):
    for raw in ["nan", "inf", "-inf", "9" * 400]:
        with pytest.raises(ConfigError, match=name):
            load_config(write(tmp_path, f"{name} = {raw}"))


@pytest.mark.parametrize("raw", ["", "2", "flase", "disable", "true?"])
def test_invalid_flags_never_turn_off_confirmations(tmp_path, monkeypatch, raw):
    monkeypatch.setenv("LET_IT_COOK_CONFIRMATIONS", raw)
    with pytest.raises(ConfigError, match="LET_IT_COOK_CONFIRMATIONS"):
        load_config(write(tmp_path, ""))


@pytest.mark.parametrize("yes,no", [(" TRUE ", " false "), ("ON", "off"), ("yEs", "No"), ("1", "0")])
def test_explicit_environment_flags(tmp_path, monkeypatch, yes, no):
    monkeypatch.setenv("LET_IT_COOK_CONFIRMATIONS", yes)
    monkeypatch.setenv("LET_IT_COOK_DRIVE_ALLOWED", no)
    cfg = load_config(write(tmp_path, ""))
    assert cfg.confirmations is True and cfg.drive_allowed is False


def test_project_settings_cannot_expand_control_or_change_billing(tmp_path, monkeypatch):
    from letitcook import config

    monkeypatch.chdir(tmp_path)
    user = tmp_path / "user.toml"
    user.write_text('max_turns=2\nexclude_bundle_ids=["com.test.bank"]')
    monkeypatch.setattr(config, "CONFIG_PATHS", [user, config.CWD_CONFIG])
    settings = write(
        tmp_path,
        'max-turns=50\ndry-run=false\ncodex_effort="high"\nframes_per_turn=6\npointer_max_presses=80\n'
        'ring_size=4\nexclude-bundle-ids=["com.test.other"]\n[ollama]\nthink=true\n',
    )
    cfg = load_config()
    assert cfg.max_turns == 2 and cfg.dry_run and cfg.frames_per_turn == 1
    assert cfg.codex_effort == config.Config.codex_effort and cfg.ollama == {}
    assert cfg.pointer_max_presses == config.Config.pointer_max_presses and cfg.ring_size == 4
    assert cfg.exclude_bundle_ids == ["com.test.bank", "com.test.other"]
    assert load_config(settings).max_turns == 50


def test_env_list_ignores_spaces_around_commas(tmp_path, monkeypatch):
    """A space after a comma is how people write lists. The second id was
    stored as " com.two", which never matches the real bundle id, so that
    app stayed in the screenshot."""
    monkeypatch.setenv("LET_IT_COOK_EXCLUDE_BUNDLE_IDS", "com.one, com.two, , com.three")
    monkeypatch.setenv("LET_IT_COOK_ALLOWED_PROVIDERS", "openai, anthropic")
    cfg = load_config(write(tmp_path, ""))
    assert cfg.exclude_bundle_ids == ["com.one", "com.two", "com.three"]
    assert cfg.allowed_providers == ["openai", "anthropic"]


def test_valid_values_still_load(tmp_path):
    cfg = load_config(
        write(
            tmp_path,
            'provider = "fake:demo"\nmax_turns = 3\nfps = 2.5\ndry_run = false\n'
            'exclude_bundle_ids = ["com.apple.Safari"]\n',
        )
    )
    assert (cfg.provider, cfg.max_turns, cfg.fps, cfg.dry_run, cfg.exclude_bundle_ids) == (
        "fake:demo",
        3,
        2.5,
        False,
        ["com.apple.Safari"],
    )
