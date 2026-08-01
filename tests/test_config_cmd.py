"""`hba config` 子命令群（init/show/validate/check）與 main.py dispatch 的測試"""

import sys

import yaml

import main as main_module
from cli.config_cmd import _cmd_check, _cmd_show, _cmd_validate
from cli.config_init import run_init
from cli.provider_config import load_provider_settings, load_provider_settings_with_sources


def _patch_layers(monkeypatch, tmp_path, home=None, project=None):
    """把 home/project 層設定檔路徑指向 tmp_path 底下的檔案（若給了內容）或不存在的路徑。"""
    home_path = tmp_path / "home_config.yaml"
    if home is not None:
        home_path.write_text(home, encoding="utf-8")
    monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)

    project_path = tmp_path / "hba.yaml"
    if project is not None:
        project_path.write_text(project, encoding="utf-8")
    monkeypatch.setattr("cli.provider_config._PROJECT_CONFIG_PATH", project_path)

    return home_path, project_path


# ── main.py dispatch ─────────────────────────────────────────────────────────


class TestDispatch:
    def test_config_dispatches_to_config_main_with_stripped_argv(self, monkeypatch):
        received = {}

        def fake_config_main():
            received["argv"] = list(sys.argv)

        monkeypatch.setattr("cli.config_cmd.config_main", fake_config_main)
        monkeypatch.setattr(sys, "argv", ["main.py", "config", "show", "--config", "x.yaml"])
        main_module.main()
        assert received["argv"] == ["main.py", "show", "--config", "x.yaml"]

    def test_config_without_subcommand_still_dispatches(self, monkeypatch):
        called = []
        monkeypatch.setattr("cli.config_cmd.config_main", lambda: called.append(True))
        monkeypatch.setattr(sys, "argv", ["main.py", "config"])
        main_module.main()
        assert called == [True]

    def test_run_argv_does_not_dispatch_to_config(self, monkeypatch):
        called = []
        monkeypatch.setattr("main._run_main", lambda: called.append("run"))
        monkeypatch.setattr("cli.config_cmd.config_main", lambda: called.append("config"))
        monkeypatch.setattr(sys, "argv", ["main.py", "run", "video.mp4"])
        main_module.main()
        assert called == ["run"]

    def test_legacy_argv_does_not_dispatch_to_config(self, monkeypatch):
        called = []
        monkeypatch.setattr("main._legacy_main", lambda: called.append("legacy"))
        monkeypatch.setattr("cli.config_cmd.config_main", lambda: called.append("config"))
        monkeypatch.setattr(sys, "argv", ["main.py", "video.mp4"])
        main_module.main()
        assert called == ["legacy"]


# ── load_provider_settings_with_sources ──────────────────────────────────────


class TestLoadProviderSettingsWithSources:
    def test_sources_reflect_layer_priority(self, tmp_path, monkeypatch):
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: home-model\n",
            project="model: project-model\n",
        )
        settings, sources = load_provider_settings_with_sources()
        assert settings == {"provider": "openrouter", "model": "project-model"}
        assert sources == {"provider": "home", "model": "project"}

    def test_load_provider_settings_delegates_and_drops_sources(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: ollama\nmodel: m\n")
        assert load_provider_settings() == {"provider": "ollama", "model": "m"}


# ── show ─────────────────────────────────────────────────────────────────────


class TestShow:
    def test_reports_sources_and_masks_secret(self, tmp_path, monkeypatch, capsys):
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: home-model\nenv:\n  OPENROUTER_API_KEY: sk-or-v1-abcd1234\n",
            project="model: project-model\n",
        )
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

        _cmd_show(None)
        out = capsys.readouterr().out

        assert "[來源: home]" in out
        assert "[來源: project]" in out
        assert "project-model" in out
        assert "sk-…1234" in out
        assert "sk-or-v1-abcd1234" not in out
        assert "OPENROUTER_API_KEY" in out
        assert "未設定" in out

    def test_missing_keys_shown_as_unset(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path)
        _cmd_show(None)
        out = capsys.readouterr().out
        assert "（未設定）" in out

    def test_explicit_config_layer_included(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\n")
        explicit_path = tmp_path / "explicit.yaml"
        explicit_path.write_text("model: explicit-model\n", encoding="utf-8")

        _cmd_show(str(explicit_path))
        out = capsys.readouterr().out
        assert "explicit-model" in out
        assert "[來源: explicit]" in out
        assert str(explicit_path) in out


# ── validate ─────────────────────────────────────────────────────────────────


class TestValidate:
    def test_complete_settings_pass_exit_0(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\n")
        assert _cmd_validate(None, None) == 0
        assert "✓ 全部通過" in capsys.readouterr().out

    def test_missing_model_exit_1(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\n")
        assert _cmd_validate(None, None) == 1
        out = capsys.readouterr().out
        assert "✗" in out
        assert "provider" in out

    def test_lm_studio_missing_api_base_exit_1(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: lm_studio\nmodel: m\n")
        assert _cmd_validate(None, None) == 1
        assert "lm_studio" in capsys.readouterr().out

    def test_lm_studio_with_api_base_passes(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: lm_studio\nmodel: m\napi_base: http://localhost:1234/v1\n")
        assert _cmd_validate(None, None) == 0

    def test_unknown_provider_is_warning_not_failure(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: mystery_provider\nmodel: m\n")
        code = _cmd_validate(None, None)
        out = capsys.readouterr().out
        assert code == 0
        assert "⚠" in out
        assert "mystery_provider" in out

    def test_invalid_yaml_exit_1(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: [unclosed\n")
        assert _cmd_validate(None, None) == 1

    def test_task_config_unknown_key_warns_without_failing(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\n")
        task_path = tmp_path / "task.yaml"
        task_path.write_text("unknown_key: 1\ninputs:\n  - a.mp4\n", encoding="utf-8")

        code = _cmd_validate(None, str(task_path))
        out = capsys.readouterr().out
        assert code == 0
        assert "忽略未知 key" in out
        assert "解析成功" in out

    def test_task_config_missing_file_exit_1(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\n")
        assert _cmd_validate(None, str(tmp_path / "does-not-exist.yaml")) == 1


# ── check ────────────────────────────────────────────────────────────────────


class TestCheck:
    def test_success_path_prints_elapsed_time_and_exits_0(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\n")

        import litellm

        monkeypatch.setattr(litellm, "completion", lambda **kwargs: object())

        code = _cmd_check(None, None, None)
        out = capsys.readouterr().out
        assert code == 0
        assert "✓ 健檢成功" in out

    def test_failure_path_prints_friendly_hint_and_exits_1(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: lm_studio\nmodel: m\napi_base: http://localhost:1234/v1\n")

        import litellm

        def fake_completion(**kwargs):
            raise RuntimeError("connection refused")

        monkeypatch.setattr(litellm, "completion", fake_completion)

        code = _cmd_check(None, None, None)
        out = capsys.readouterr().out
        assert code == 1
        assert "健檢失敗" in out
        assert "LM Studio" in out

    def test_missing_provider_short_circuits_without_calling_litellm(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path)
        called = []

        import litellm

        monkeypatch.setattr(litellm, "completion", lambda **kwargs: called.append(1))

        code = _cmd_check(None, None, None)
        assert code == 1
        assert called == []

    def test_cli_overrides_are_applied(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: home-model\n")

        import litellm

        captured = {}

        def fake_completion(**kwargs):
            captured.update(kwargs)
            return object()

        monkeypatch.setattr(litellm, "completion", fake_completion)

        code = _cmd_check(None, "cli-model", "ollama")
        assert code == 0
        assert captured["model"] == "ollama_chat/cli-model"


# ── init ─────────────────────────────────────────────────────────────────────


class TestInit:
    def _feed_inputs(self, monkeypatch, values):
        it = iter(values)
        monkeypatch.setattr("builtins.input", lambda prompt="": next(it))

    def test_openrouter_writes_home_config_with_env_key(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5", "sk-test-1234"])

        run_init(project=False, force=False)

        data = yaml.safe_load(home_path.read_text(encoding="utf-8"))
        assert data["provider"] == "openrouter"
        assert data["model"] == "anthropic/claude-sonnet-4.5"
        assert data["env"]["OPENROUTER_API_KEY"] == "sk-test-1234"

    def test_openrouter_skips_api_key_when_blank(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5", ""])

        run_init(project=False, force=False)

        data = yaml.safe_load(home_path.read_text(encoding="utf-8"))
        assert "env" not in data

    def test_lm_studio_requires_api_base_and_reprompts_on_blank(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["2", "local-model", "", "http://localhost:1234/v1"])

        run_init(project=False, force=False)

        data = yaml.safe_load(home_path.read_text(encoding="utf-8"))
        assert data["provider"] == "lm_studio"
        assert data["api_base"] == "http://localhost:1234/v1"
        assert "env" not in data

    def test_existing_file_not_overwritten_on_declined_confirmation(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        original = "provider: openrouter\nmodel: old-model\n"
        home_path.write_text(original, encoding="utf-8")
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["n"])

        run_init(project=False, force=False)

        assert home_path.read_text(encoding="utf-8") == original

    def test_force_skips_confirmation_and_overwrites(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        home_path.write_text("provider: openrouter\nmodel: old-model\n", encoding="utf-8")
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5", ""])

        run_init(project=False, force=True)

        data = yaml.safe_load(home_path.read_text(encoding="utf-8"))
        assert data["model"] == "anthropic/claude-sonnet-4.5"

    def test_project_mode_writes_project_path_without_env_section(self, tmp_path, monkeypatch):
        project_path = tmp_path / "hba.yaml"
        monkeypatch.setattr("cli.provider_config._PROJECT_CONFIG_PATH", project_path)
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5"])

        run_init(project=True, force=False)

        data = yaml.safe_load(project_path.read_text(encoding="utf-8"))
        assert data["provider"] == "openrouter"
        assert "env" not in data

    def test_invalid_provider_choice_reprompts(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["nope", "99", "1", "anthropic/claude-sonnet-4.5", ""])

        run_init(project=False, force=False)

        data = yaml.safe_load(home_path.read_text(encoding="utf-8"))
        assert data["provider"] == "openrouter"
