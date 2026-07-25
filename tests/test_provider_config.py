"""cli/provider_config.py 的單元測試"""

import textwrap

import pytest

from cli.provider_config import load_provider_settings, resolve_llm


def write_yaml(path, content: str):
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return str(path)


# ── load_provider_settings ───────────────────────────────────────────────────


class TestLoadProviderSettings:
    def test_home_file_missing_returns_empty_dict(self, tmp_path, monkeypatch):
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", tmp_path / "nope" / "config.yaml")
        monkeypatch.setattr("cli.provider_config._PROJECT_CONFIG_PATH", tmp_path / "hba.yaml")
        assert load_provider_settings() == {}

    def test_home_file_only(self, tmp_path, monkeypatch):
        home_cfg = tmp_path / "config.yaml"
        write_yaml(home_cfg, "provider: openrouter\nmodel: anthropic/claude-sonnet-4.5\n")
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_cfg)
        monkeypatch.setattr("cli.provider_config._PROJECT_CONFIG_PATH", tmp_path / "hba.yaml")

        settings = load_provider_settings()
        assert settings == {"provider": "openrouter", "model": "anthropic/claude-sonnet-4.5"}

    def test_explicit_overrides_home_per_key(self, tmp_path, monkeypatch):
        home_cfg = tmp_path / "config.yaml"
        write_yaml(home_cfg, "provider: openrouter\nmodel: gpt-5-mini\napi_base: http://home-base\n")
        explicit_cfg = tmp_path / "explicit.yaml"
        write_yaml(explicit_cfg, "model: gpt-4o\n")
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_cfg)
        monkeypatch.setattr("cli.provider_config._PROJECT_CONFIG_PATH", tmp_path / "hba.yaml")

        settings = load_provider_settings(str(explicit_cfg))
        assert settings == {"provider": "openrouter", "model": "gpt-4o", "api_base": "http://home-base"}

    def test_explicit_path_missing_is_ignored(self, tmp_path, monkeypatch):
        home_cfg = tmp_path / "config.yaml"
        write_yaml(home_cfg, "provider: ollama\nmodel: qwen3\n")
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_cfg)
        monkeypatch.setattr("cli.provider_config._PROJECT_CONFIG_PATH", tmp_path / "hba.yaml")

        settings = load_provider_settings(str(tmp_path / "does-not-exist.yaml"))
        assert settings == {"provider": "ollama", "model": "qwen3"}

    def test_invalid_yaml_raises_value_error_with_path(self, tmp_path, monkeypatch):
        home_cfg = tmp_path / "config.yaml"
        write_yaml(home_cfg, "provider: [unclosed\n")
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_cfg)
        monkeypatch.setattr("cli.provider_config._PROJECT_CONFIG_PATH", tmp_path / "hba.yaml")

        with pytest.raises(ValueError, match=str(home_cfg)):
            load_provider_settings()

    def test_project_config_present_prints_notice(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", tmp_path / "nope" / "config.yaml")
        project_cfg = tmp_path / "hba.yaml"
        project_cfg.write_text("provider: openrouter\n", encoding="utf-8")
        monkeypatch.setattr("cli.provider_config._PROJECT_CONFIG_PATH", project_cfg)

        load_provider_settings()
        out = capsys.readouterr().out
        assert "A0 階段不讀專案層設定（./hba.yaml）" in out

    def test_project_config_absent_prints_nothing(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", tmp_path / "nope" / "config.yaml")
        monkeypatch.setattr("cli.provider_config._PROJECT_CONFIG_PATH", tmp_path / "hba.yaml")

        load_provider_settings()
        out = capsys.readouterr().out
        assert out == ""


# ── resolve_llm ────────────────────────────────────────────────────────────────


class TestResolveLlm:
    def test_ollama_normalizes_to_ollama_chat(self):
        model_str, api_base = resolve_llm(None, {"provider": "ollama", "model": "qwen3:8b"})
        assert model_str == "ollama_chat/qwen3:8b"
        assert api_base is None

    def test_openrouter_composes_directly(self):
        model_str, api_base = resolve_llm(None, {"provider": "openrouter", "model": "anthropic/claude-sonnet-4.5"})
        assert model_str == "openrouter/anthropic/claude-sonnet-4.5"
        assert api_base is None

    def test_missing_provider_raises(self):
        with pytest.raises(ValueError, match="provider"):
            resolve_llm(None, {"model": "gpt-4o"})

    def test_missing_model_raises_when_no_cli_override(self):
        with pytest.raises(ValueError, match="model"):
            resolve_llm(None, {"provider": "openrouter"})

    def test_cli_model_overrides_settings_model(self):
        model_str, _ = resolve_llm("gpt-4o", {"provider": "openrouter", "model": "gpt-5-mini"})
        assert model_str == "openrouter/gpt-4o"

    def test_cli_model_supplies_missing_settings_model(self):
        model_str, _ = resolve_llm("gpt-4o", {"provider": "openrouter"})
        assert model_str == "openrouter/gpt-4o"

    def test_api_base_passed_through(self):
        _, api_base = resolve_llm(None, {"provider": "lm_studio", "model": "local-model", "api_base": "http://x"})
        assert api_base == "http://x"
