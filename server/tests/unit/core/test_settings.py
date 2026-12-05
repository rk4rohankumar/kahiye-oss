import base64
from ipaddress import IPv4Network

import pytest
from dotenv import dotenv_values
from pydantic import SecretStr, ValidationError

import kahiye.core.settings as settings_module
from kahiye.core.settings import DEV_ONLY, SERVER_DIR, Role, Settings, SettingsError, load_settings


def key(start: int = 0, size: int = 32) -> str:
    return base64.b64encode(bytes(range(start, start + size))).decode()


VALUES = {
    "KAHIYE_BASE_DOMAIN": "example.test",
    "KAHIYE_VOICE_BASE_URL": "https://voice.example.test",
    "KAHIYE_REPLICA_ID": "local",
    "KAHIYE_ENGINE_HOST": "h1",
    "KAHIYE_ENGINE_AZ": "ap-south-1a",
    "KAHIYE_DATABASE_URL": "postgresql://app_rw:app_rw_test@127.0.0.1:55432/kahiye",
    "KAHIYE_AUTH_DATABASE_URL": "postgresql://app_auth:app_auth_test@127.0.0.1:55432/kahiye",
    "KAHIYE_TOKEN_KEY_1": key(0),
    "KAHIYE_PHONE_HMAC_KEY": key(1),
    "KAHIYE_CSRF_KEY": key(2),
    "KAHIYE_KMS_KEY_ID": "alias/kahiye-test",
    "KAHIYE_DEV_KMS_KEY": key(3),
    "KAHIYE_S3_ENDPOINT_URL": "http://127.0.0.1:9000",
    "AWS_ACCESS_KEY_ID": "minioadmin",
    "AWS_SECRET_ACCESS_KEY": "minioadmin",
    "KAHIYE_SARVAM_API_KEY": "sarvam-test",
    "KAHIYE_ANTHROPIC_API_KEY": "anthropic-test",
    "KAHIYE_DEEPGRAM_API_KEY": "deepgram-test",
    "KAHIYE_ELEVENLABS_API_KEY": "elevenlabs-test",
    "KAHIYE_SENTRY_DSN": "https://public@sentry.example.test/1",
    "KAHIYE_CARRIER_MEDIA_BASE_URL": "https://media.example.test",
}
COMMON = {"KAHIYE_DATABASE_URL", "KAHIYE_TOKEN_KEY_1", "KAHIYE_PHONE_HMAC_KEY"}
LOCAL = {"KAHIYE_DEV_KMS_KEY", "KAHIYE_S3_ENDPOINT_URL", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}
DEPLOYED = {"KAHIYE_BASE_DOMAIN", "KAHIYE_KMS_KEY_ID", "KAHIYE_SENTRY_DSN"}
PROVIDERS = {"KAHIYE_SARVAM_API_KEY", "KAHIYE_ANTHROPIC_API_KEY", "KAHIYE_ELEVENLABS_API_KEY"}
BY_ROLE = {
    Role.api: {"KAHIYE_AUTH_DATABASE_URL", "KAHIYE_CSRF_KEY"},
    Role.engine: {"KAHIYE_REPLICA_ID"},
    Role.worker: set(),
}
DEPLOYED_BY_ROLE = {
    Role.api: set(),
    Role.engine: PROVIDERS | {"KAHIYE_DEEPGRAM_API_KEY", "KAHIYE_ENGINE_HOST", "KAHIYE_ENGINE_AZ"},
    Role.worker: PROVIDERS,
}


def required(env: str, role: Role) -> set[str]:
    names = COMMON | BY_ROLE[role]
    if env in ("dev", "test"):
        names |= LOCAL
    else:
        names |= DEPLOYED | DEPLOYED_BY_ROLE[role]
    if env == "dev":
        names.add("KAHIYE_VOICE_BASE_URL")
    return names


def set_env(monkeypatch, env: str, **values: str) -> None:
    monkeypatch.setenv("KAHIYE_ENV", env)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def env_file(tmp_path, monkeypatch, text: str) -> None:
    path = tmp_path / ".env"
    path.write_text(text)
    monkeypatch.setattr(settings_module, "ENV_FILE", path)


def test_env_is_required_and_closed(monkeypatch):
    with pytest.raises(ValidationError, match="KAHIYE_ENV must be dev, test, staging or prod"):
        load_settings()
    monkeypatch.setenv("KAHIYE_ENV", "qa")
    with pytest.raises(ValidationError, match="KAHIYE_ENV must be dev, test, staging or prod"):
        load_settings()


def test_unknown_kahiye_variable_refused_from_env_file(tmp_path, monkeypatch):
    env_file(tmp_path, monkeypatch, "KAHIYE_ENV=test\nKAHIYE_NOPE=1\nDEV_PG_PORT=55432\n")
    with pytest.raises(ValidationError) as err:
        load_settings()
    assert [(e["type"], e["loc"]) for e in err.value.errors()] == [
        ("extra_forbidden", ("kahiye_nope",)),
        ("extra_forbidden", ("dev_pg_port",)),
    ]


def test_unknown_kahiye_variable_refused_from_environment(monkeypatch):
    set_env(monkeypatch, "test", KAHIYE_NOPE="1")
    with pytest.raises(ValidationError) as err:
        load_settings()
    assert [(e["type"], e["loc"]) for e in err.value.errors()] == [("extra_forbidden", ("kahiye_nope",))]


def test_empty_values_count_as_unset(tmp_path, monkeypatch):
    set_env(monkeypatch, "test", KAHIYE_SENTRY_DSN="")
    assert load_settings().sentry_dsn is None
    monkeypatch.delenv("KAHIYE_ENV")
    monkeypatch.delenv("KAHIYE_SENTRY_DSN")
    env_file(tmp_path, monkeypatch, "KAHIYE_ENV=test\nKAHIYE_SENTRY_DSN=\nKAHIYE_TOKEN_KEY_1=\n")
    settings = load_settings()
    assert settings.sentry_dsn is None
    assert settings.token_keys == {}


def test_token_keys_fold_from_numbered_variables_environment_wins(tmp_path, monkeypatch):
    env_file(tmp_path, monkeypatch, f"KAHIYE_ENV=test\nKAHIYE_TOKEN_KEY_1={key(0)}\nKAHIYE_TOKEN_KEY_2={key(1)}\n")
    monkeypatch.setenv("KAHIYE_TOKEN_KEY_1", key(2))
    settings = load_settings()
    assert {kid: value.get_secret_value() for kid, value in settings.token_keys.items()} == {1: key(2), 2: key(1)}


def test_token_keys_json_variable_is_refused(tmp_path, monkeypatch):
    set_env(monkeypatch, "test", KAHIYE_TOKEN_KEYS=f'{{"1": "{key(0)}"}}')
    with pytest.raises(ValidationError, match="KAHIYE_TOKEN_KEYS is not a setting"):
        load_settings()
    monkeypatch.delenv("KAHIYE_ENV")
    monkeypatch.delenv("KAHIYE_TOKEN_KEYS")
    env_file(tmp_path, monkeypatch, f'KAHIYE_ENV=test\nKAHIYE_TOKEN_KEYS={{"1": "{key(0)}"}}\n')
    with pytest.raises(ValidationError, match="KAHIYE_TOKEN_KEYS is not a setting"):
        load_settings()
    with pytest.raises(ValidationError, match="KAHIYE_TOKEN_KEYS is not a setting"):
        Settings(env="test", token_keys={1: SecretStr(key(0))})


def test_zero_padded_kid_is_refused(monkeypatch):
    set_env(monkeypatch, "test", KAHIYE_TOKEN_KEY_01=key(0))
    with pytest.raises(ValidationError) as err:
        load_settings()
    assert [(e["type"], e["loc"]) for e in err.value.errors()] == [("extra_forbidden", ("kahiye_token_key_01",))]


def test_active_kid_must_exist_and_keys_must_be_32_bytes(monkeypatch):
    set_env(monkeypatch, "test", KAHIYE_TOKEN_KEY_1=key(0, size=31))
    with pytest.raises(ValidationError, match="token_keys.1"):
        load_settings()
    set_env(monkeypatch, "test", KAHIYE_TOKEN_KEY_1=key(0), KAHIYE_TOKEN_ACTIVE_KID="2")
    assert "KAHIYE_TOKEN_KEY_2" in load_settings().missing_for(Role.worker)


def test_token_key_kid_must_be_ascii_digits_and_at_most_255(monkeypatch):
    set_env(monkeypatch, "test", **{"KAHIYE_TOKEN_KEY_1\u0661": key(0)})
    with pytest.raises(ValidationError) as err:
        load_settings()
    assert [(e["type"], e["loc"]) for e in err.value.errors()] == [("extra_forbidden", ("kahiye_token_key_1\u0661",))]
    monkeypatch.delenv("KAHIYE_TOKEN_KEY_1\u0661")
    set_env(monkeypatch, "test", KAHIYE_TOKEN_KEY_256=key(0))
    with pytest.raises(ValidationError) as err:
        load_settings()
    assert ("less_than_equal", ("token_keys", 256, "[key]")) in [(e["type"], e["loc"]) for e in err.value.errors()]
    monkeypatch.delenv("KAHIYE_TOKEN_KEY_256")
    set_env(monkeypatch, "test", KAHIYE_TOKEN_KEY_255=key(0), KAHIYE_TOKEN_ACTIVE_KID="256")
    with pytest.raises(ValidationError) as err:
        load_settings()
    assert ("less_than_equal", ("token_active_kid",)) in [(e["type"], e["loc"]) for e in err.value.errors()]
    set_env(monkeypatch, "test", KAHIYE_TOKEN_ACTIVE_KID="255")
    assert list(load_settings().token_keys) == [255]


@pytest.mark.parametrize("env", ["staging", "prod"])
@pytest.mark.parametrize(
    "field", ["dev_kms_key", "s3_endpoint_url", "carrier_media_base_url", "aws_access_key_id", "aws_secret_access_key"]
)
def test_dev_only_variables_refused_outside_dev_and_test(monkeypatch, env, field):
    assert field in DEV_ONLY
    variable = str(Settings.model_fields[field].validation_alias or f"KAHIYE_{field.upper()}")
    set_env(monkeypatch, env, **{variable: VALUES[variable]})
    with pytest.raises(ValidationError, match=variable):
        load_settings()
    monkeypatch.setenv("KAHIYE_ENV", "dev")
    assert getattr(load_settings(), field) is not None


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("KAHIYE_BASE_DOMAIN", "https://example.test"),
        ("KAHIYE_BASE_DOMAIN", "Example.test"),
        ("KAHIYE_EMAIL_FROM", "no-reply"),
        ("KAHIYE_VOICE_BASE_URL", "voice.example.test"),
    ],
)
def test_hostname_email_and_url_shapes_are_refused(monkeypatch, variable, value):
    set_env(monkeypatch, "prod", **{variable: value})
    with pytest.raises(ValidationError, match=variable.removeprefix("KAHIYE_").lower()):
        load_settings()


@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_fake_provider_mode_only_in_test(monkeypatch, env):
    set_env(monkeypatch, env, KAHIYE_PROVIDER_MODE="fake")
    with pytest.raises(ValidationError, match="KAHIYE_PROVIDER_MODE=fake"):
        load_settings()
    monkeypatch.setenv("KAHIYE_ENV", "test")
    assert load_settings().provider_mode == "fake"


@pytest.mark.parametrize("env", ["staging", "prod"])
def test_console_email_refused_in_staging_and_prod(monkeypatch, env):
    set_env(monkeypatch, env, KAHIYE_EMAIL_BACKEND="console")
    with pytest.raises(ValidationError, match="KAHIYE_EMAIL_BACKEND=console"):
        load_settings()


@pytest.mark.parametrize(
    ("env", "hops", "email", "engine", "voice", "fallback"),
    [
        ("dev", 0, "console", ("localhost", "local"), None, None),
        ("test", 0, "console", ("localhost", "local"), "https://voice.example.test", None),
        (
            "staging",
            1,
            "ses",
            (None, None),
            "https://voice.example.test",
            "https://kahiye-staging-fallback.s3.ap-south-1.amazonaws.com",
        ),
        (
            "prod",
            1,
            "ses",
            (None, None),
            "https://voice.example.test",
            "https://kahiye-prod-fallback.s3.ap-south-1.amazonaws.com",
        ),
    ],
    ids=["dev", "test", "staging", "prod"],
)
def test_defaults_follow_env(monkeypatch, env, hops, email, engine, voice, fallback):
    set_env(monkeypatch, env, KAHIYE_BASE_DOMAIN="example.test", KAHIYE_KMS_KEY_ID="alias/kahiye-test")
    settings = load_settings()
    assert [
        settings.bucket_recordings,
        settings.bucket_exports,
        settings.bucket_audio_cache,
        settings.bucket_fallback,
    ] == [
        f"kahiye-{env}-recordings",
        f"kahiye-{env}-exports",
        f"kahiye-{env}-audio-cache",
        f"kahiye-{env}-fallback",
    ]
    assert settings.trusted_proxy_hops == hops
    assert settings.email_backend == email
    assert settings.email_from == "no-reply@example.test"
    assert (settings.engine_host, settings.engine_az) == engine
    assert settings.voice_base_url == voice
    assert settings.fallback_base_url == fallback
    assert settings.s3_sse_kms_key_id == "alias/kahiye-test"
    monkeypatch.delenv("KAHIYE_BASE_DOMAIN")
    monkeypatch.delenv("KAHIYE_KMS_KEY_ID")
    settings = load_settings()
    assert settings.email_from == "no-reply@localhost"
    assert settings.s3_sse_kms_key_id is None
    assert settings.voice_base_url is None


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("env", ["dev", "test", "staging", "prod"])
def test_role_requirements_per_env(monkeypatch, env, role):
    names = required(env, role)
    set_env(monkeypatch, env, **{name: VALUES[name] for name in names})
    load_settings().require_role(role)
    for name in sorted(names):
        monkeypatch.delenv(name)
        with pytest.raises(SettingsError) as err:
            load_settings().require_role(role)
        assert err.value.missing == [name]
        monkeypatch.setenv(name, VALUES[name])


def test_require_names_missing_command_settings(monkeypatch):
    set_env(monkeypatch, "test")
    with pytest.raises(SettingsError) as err:
        load_settings().require("migrate_database_url")
    assert err.value.missing == ["KAHIYE_MIGRATE_DATABASE_URL"]
    assert str(err.value) == "missing settings: KAHIYE_MIGRATE_DATABASE_URL"
    monkeypatch.setenv("KAHIYE_MIGRATE_DATABASE_URL", "postgresql://app_owner:pw@127.0.0.1:55432/kahiye")
    load_settings().require("migrate_database_url")


def test_env_file_is_ignored_when_kahiye_env_is_in_environment(tmp_path, monkeypatch):
    env_file(tmp_path, monkeypatch, "KAHIYE_ENV=dev\nKAHIYE_API_PORT=9999\n")
    assert load_settings().api_port == 9999
    monkeypatch.setenv("KAHIYE_ENV", "test")
    settings = load_settings()
    assert (settings.env, settings.api_port) == ("test", 8000)


def test_env_example_lists_every_variable_and_loads_as_dev(monkeypatch):
    example = SERVER_DIR / ".env.example"
    variables = {str(f.validation_alias or f"KAHIYE_{name.upper()}") for name, f in Settings.model_fields.items()}
    assert set(dotenv_values(example)) == variables - {"KAHIYE_TOKEN_KEYS"} | {"KAHIYE_TOKEN_KEY_1"}
    monkeypatch.setattr(settings_module, "ENV_FILE", example)
    settings = load_settings()
    assert settings.env == "dev"
    assert settings.missing_for(Role.api) == [
        "KAHIYE_VOICE_BASE_URL",
        "KAHIYE_TOKEN_KEY_1",
        "KAHIYE_PHONE_HMAC_KEY",
        "KAHIYE_CSRF_KEY",
        "KAHIYE_DEV_KMS_KEY",
    ]


def test_secrets_are_masked_in_repr(monkeypatch):
    secrets = {
        "KAHIYE_DATABASE_URL": "postgresql://app_rw:hunter2-db@127.0.0.1:55432/kahiye",
        "KAHIYE_TOKEN_KEY_1": key(10),
        "KAHIYE_PHONE_HMAC_KEY": key(11),
        "AWS_SECRET_ACCESS_KEY": "hunter2-aws",
        "KAHIYE_ANTHROPIC_API_KEY": "hunter2-llm",
        "KAHIYE_PLIVO_AUTH_TOKEN": "plivo-test-token",
    }
    set_env(monkeypatch, "test", **secrets)
    settings = load_settings()
    for text in (repr(settings), str(settings)):
        assert "**********" in text
        assert not [value for value in secrets.values() if value in text]
    monkeypatch.setenv("KAHIYE_DATABASE_URL", "mysql://app_rw:hunter2-db@127.0.0.1/kahiye")
    with pytest.raises(ValidationError) as err:
        load_settings()
    assert "hunter2-db" not in str(err.value)


def test_vpc_cidr_is_optional_and_an_ipv4_network(monkeypatch):
    set_env(monkeypatch, "test")
    assert load_settings().vpc_cidr is None
    monkeypatch.setenv("KAHIYE_VPC_CIDR", "10.20.0.0/16")
    assert load_settings().vpc_cidr == IPv4Network("10.20.0.0/16")
    assert load_settings().missing_for(Role.worker) == load_settings().model_copy(
        update={"vpc_cidr": None}
    ).missing_for(Role.worker)
    for bad in ("10.20.0.1/16", "fd00::/8", "not-a-network"):
        monkeypatch.setenv("KAHIYE_VPC_CIDR", bad)
        with pytest.raises(ValidationError, match="vpc_cidr"):
            load_settings()
