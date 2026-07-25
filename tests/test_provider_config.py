"""cli/provider_config.py 的單元測試"""

import textwrap

import pytest

from cli.provider_config import load_provider_settings, resolve_llm


def write_yaml(path, content: str):
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    return str(path)


def _patch_layers(monkeypatch, tmp_path, home=None, project=None):
    """把 home/project 層設定檔路徑指向 tmp_path 底下的檔案（若給了內容）或不存在的路徑。"""
    home_path = tmp_path / "home_config.yaml"
    if home is not None:
        write_yaml(home_path, home)
    monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)

    project_path = tmp_path / "hba.yaml"
    if project is not None:
        write_yaml(project_path, project)
    monkeypatch.setattr("cli.provider_config._PROJECT_CONFIG_PATH", project_path)

    return home_path, project_path


# ── load_provider_settings：四層合併 ─────────────────────────────────────────


class TestLoadProviderSettingsMerge:
    def test_all_layers_absent_returns_empty_dict(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path)
        assert load_provider_settings() == {}

    def test_home_layer_only(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: anthropic/claude-sonnet-4.5\n")
        settings = load_provider_settings()
        assert settings == {"provider": "openrouter", "model": "anthropic/claude-sonnet-4.5"}

    def test_project_layer_overrides_home_per_key(self, tmp_path, monkeypatch):
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: gpt-5-mini\n",
            project="model: gpt-4o\n",
        )
        settings = load_provider_settings()
        assert settings == {"provider": "openrouter", "model": "gpt-4o"}

    def test_explicit_config_overrides_project_and_home_per_key(self, tmp_path, monkeypatch):
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: gpt-5-mini\napi_base: http://home-base\n",
            project="model: gpt-4o\n",
        )
        explicit_cfg = tmp_path / "explicit.yaml"
        write_yaml(explicit_cfg, "model: gpt-4.1\n")

        settings = load_provider_settings(str(explicit_cfg))
        assert settings == {"provider": "openrouter", "model": "gpt-4.1", "api_base": "http://home-base"}

    def test_full_priority_order_cli_config_beats_project_beats_home(self, tmp_path, monkeypatch):
        """驗證附錄 B 決議 1 的完整優先序：--config > ./hba.yaml > home（CLI flag 覆寫在 resolve_llm，不在此函式）。"""
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: home-model\n",
            project="provider: lm_studio\nmodel: project-model\n",
        )
        explicit_cfg = tmp_path / "explicit.yaml"
        write_yaml(explicit_cfg, "model: explicit-model\n")

        settings = load_provider_settings(str(explicit_cfg))
        # provider 只有 home/project 給過，project 較晚合併 → project 贏
        assert settings["provider"] == "lm_studio"
        # model 三層都給過，explicit 最晚合併 → explicit 贏
        assert settings["model"] == "explicit-model"

    def test_explicit_path_missing_is_ignored(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: ollama\nmodel: qwen3\n")
        settings = load_provider_settings(str(tmp_path / "does-not-exist.yaml"))
        assert settings == {"provider": "ollama", "model": "qwen3"}

    def test_invalid_yaml_raises_value_error_with_path(self, tmp_path, monkeypatch):
        home_path, _ = _patch_layers(monkeypatch, tmp_path, home="provider: [unclosed\n")
        with pytest.raises(ValueError, match=str(home_path)):
            load_provider_settings()

    def test_project_layer_now_read_no_a0_notice(self, tmp_path, monkeypatch, capsys):
        """A0 階段「不讀專案層」的行為已移除；專案層設定應被實際讀取與合併。"""
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\n", project="model: proj-model\n")
        settings = load_provider_settings()
        assert settings["model"] == "proj-model"
        out = capsys.readouterr().out
        assert "A0 階段不讀專案層設定" not in out


# ── load_provider_settings：env: 注入 ────────────────────────────────────────


class TestEnvInjection:
    def test_home_layer_env_injects_into_os_environ(self, tmp_path, monkeypatch):
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: m\nenv:\n  OPENROUTER_API_KEY: sk-from-home\n",
        )
        load_provider_settings()
        assert __import__("os").environ["OPENROUTER_API_KEY"] == "sk-from-home"

    def test_explicit_config_env_injects_into_os_environ(self, tmp_path, monkeypatch):
        monkeypatch.delenv("MY_KEY", raising=False)
        _patch_layers(monkeypatch, tmp_path)
        explicit_cfg = tmp_path / "explicit.yaml"
        write_yaml(explicit_cfg, "provider: openrouter\nmodel: m\nenv:\n  MY_KEY: sk-from-explicit\n")

        load_provider_settings(str(explicit_cfg))
        assert __import__("os").environ["MY_KEY"] == "sk-from-explicit"

    def test_home_env_does_not_override_existing_environ(self, tmp_path, monkeypatch):
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-from-shell")
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: m\nenv:\n  OPENROUTER_API_KEY: sk-from-home\n",
        )
        load_provider_settings()
        assert __import__("os").environ["OPENROUTER_API_KEY"] == "sk-from-shell"

    def test_project_layer_env_is_ignored_and_not_injected(self, tmp_path, monkeypatch):
        monkeypatch.delenv("LEAKED_KEY", raising=False)
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: m\n",
            project="env:\n  LEAKED_KEY: should-not-be-set\n",
        )
        load_provider_settings()
        assert "LEAKED_KEY" not in __import__("os").environ

    def test_project_layer_env_prints_warning(self, tmp_path, monkeypatch, capsys):
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: m\n",
            project="env:\n  SOME_KEY: x\n",
        )
        load_provider_settings()
        out = capsys.readouterr().out
        assert "env:" in out
        assert "hba.yaml" in out
        assert "警告" in out

    def test_no_env_section_prints_nothing(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\n")
        load_provider_settings()
        out = capsys.readouterr().out
        assert out == ""


# ── load_provider_settings：api_base 跨層警告 ────────────────────────────────


class TestApiBaseCrossLayerWarning:
    def test_warns_when_project_api_base_and_home_env_key_for_cloud_provider(self, tmp_path, monkeypatch, capsys):
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: m\nenv:\n  OPENROUTER_API_KEY: sk-home\n",
            project="api_base: http://maybe-malicious.example\n",
        )
        load_provider_settings()
        out = capsys.readouterr().out
        assert "api_base" in out
        assert "openrouter" in out
        assert "警告" in out

    def test_no_warning_when_api_base_comes_from_home_layer(self, tmp_path, monkeypatch, capsys):
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: m\napi_base: http://home\nenv:\n  OPENROUTER_API_KEY: sk-home\n",
        )
        load_provider_settings()
        out = capsys.readouterr().out
        assert "api_base" not in out

    def test_no_warning_for_non_cloud_provider(self, tmp_path, monkeypatch, capsys):
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: lm_studio\nmodel: m\nenv:\n  SOME_KEY: x\n",
            project="api_base: http://localhost:1234/v1\n",
        )
        load_provider_settings()
        out = capsys.readouterr().out
        assert "api_base" not in out

    def test_no_warning_when_home_env_missing_the_provider_key(self, tmp_path, monkeypatch, capsys):
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: m\nenv:\n  UNRELATED_KEY: x\n",
            project="api_base: http://somewhere\n",
        )
        load_provider_settings()
        out = capsys.readouterr().out
        assert "api_base" not in out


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

    def test_missing_provider_and_model_raises_guidance_message(self):
        with pytest.raises(ValueError) as excinfo:
            resolve_llm(None, {})
        msg = str(excinfo.value)
        assert "provider" in msg
        assert "model" in msg
        assert "openrouter" in msg
        assert "OPENROUTER_API_KEY" in msg
        assert "lm_studio" in msg
        assert "api_base" in msg
        assert "~/.config/hba/config.yaml" in msg

    def test_missing_model_raises_when_no_cli_override(self):
        with pytest.raises(ValueError):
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

    def test_cli_provider_overrides_settings_provider(self):
        model_str, _ = resolve_llm(None, {"provider": "openrouter", "model": "m"}, cli_provider="ollama")
        assert model_str == "ollama_chat/m"

    def test_cli_provider_supplies_missing_settings_provider(self):
        model_str, _ = resolve_llm(None, {"model": "m"}, cli_provider="openrouter")
        assert model_str == "openrouter/m"

    def test_lm_studio_without_api_base_raises(self):
        with pytest.raises(ValueError, match="lm_studio"):
            resolve_llm(None, {"provider": "lm_studio", "model": "local-model"})

    def test_lm_studio_with_api_base_ok(self):
        model_str, api_base = resolve_llm(None, {"provider": "lm_studio", "model": "m", "api_base": "http://x"})
        assert model_str == "lm_studio/m"
        assert api_base == "http://x"

    def test_unknown_provider_warns_and_passes_through(self, capsys):
        model_str, _ = resolve_llm(None, {"provider": "some_new_provider", "model": "m"})
        assert model_str == "some_new_provider/m"
        out = capsys.readouterr().out
        assert "未知 provider" in out
        assert "some_new_provider" in out

    def test_known_provider_prints_no_warning(self, capsys):
        resolve_llm(None, {"provider": "openrouter", "model": "m"})
        out = capsys.readouterr().out
        assert out == ""
