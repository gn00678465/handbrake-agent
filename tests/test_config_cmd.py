"""`hba config` 子命令群（init/show/validate/check）與 main.py dispatch 的測試"""

import sys

import yaml

import main as main_module
from cli.config_cmd import _cmd_check, _cmd_show, _cmd_validate
from cli.config_init import run_init
from cli.config_target import resolve_target
from cli.provider_config import get_provider_display_name, load_provider_settings, load_provider_settings_with_sources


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
        monkeypatch.setattr(sys, "argv", ["main.py", "config", "show", "some-target"])
        main_module.main()
        assert received["argv"] == ["main.py", "show", "some-target"]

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


# ── cli/provider_config.py 擴充 ───────────────────────────────────────────────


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

    def test_explicit_path_still_works_with_explicit_label_and_env_injection(self, tmp_path, monkeypatch):
        """main.py 的任務 --config flag 走的舊介面必須維持原行為（env 一律注入）。"""
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: home-model\n")
        explicit_path = tmp_path / "explicit.yaml"
        explicit_path.write_text("model: explicit-model\nenv:\n  MY_KEY: val\n", encoding="utf-8")
        monkeypatch.delenv("MY_KEY", raising=False)

        settings, sources = load_provider_settings_with_sources(str(explicit_path))
        assert settings["model"] == "explicit-model"
        assert sources["model"] == "explicit"
        assert __import__("os").environ["MY_KEY"] == "val"

    def test_target_path_directory_semantics_does_not_inject_env(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: home-model\n")
        target_path = tmp_path / "target_dir" / "hba.yaml"
        target_path.parent.mkdir()
        target_path.write_text("model: target-model\nenv:\n  LEAKED_KEY: x\n", encoding="utf-8")
        monkeypatch.delenv("LEAKED_KEY", raising=False)

        settings, sources = load_provider_settings_with_sources(
            target_path=target_path, target_inject_env=False, target_label="target"
        )
        assert settings["model"] == "target-model"
        assert sources["model"] == "target"
        assert "LEAKED_KEY" not in __import__("os").environ
        out = capsys.readouterr().out
        assert "env:" in out
        assert "警告" in out

    def test_target_path_explicit_semantics_injects_env(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: home-model\n")
        target_path = tmp_path / "explicit_target.yaml"
        target_path.write_text("model: target-model\nenv:\n  MY_TARGET_KEY: val\n", encoding="utf-8")
        monkeypatch.delenv("MY_TARGET_KEY", raising=False)

        load_provider_settings_with_sources(target_path=target_path, target_inject_env=True, target_label="target")
        assert __import__("os").environ["MY_TARGET_KEY"] == "val"

    def test_cross_layer_warning_fires_for_no_inject_target_label(self, tmp_path, monkeypatch, capsys):
        """目錄語意 TARGET 的 api_base + home env 注入金鑰組合，應觸發跟 project 層相同的洩漏警告。"""
        _patch_layers(
            monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\nenv:\n  OPENROUTER_API_KEY: sk-home\n"
        )
        target_path = tmp_path / "target_dir" / "hba.yaml"
        target_path.parent.mkdir()
        target_path.write_text("api_base: http://maybe-malicious.example\n", encoding="utf-8")

        load_provider_settings_with_sources(target_path=target_path, target_inject_env=False, target_label="target")
        out = capsys.readouterr().out
        assert "api_base" in out
        assert "openrouter" in out
        assert "警告" in out


class TestProviderDisplayNames:
    def test_known_providers_have_display_names(self):
        assert get_provider_display_name("openrouter") == "OpenRouter"
        assert get_provider_display_name("lm_studio") == "LM Studio"
        assert get_provider_display_name("ollama") == "Ollama"
        assert get_provider_display_name("ollama_chat") == "Ollama"
        assert get_provider_display_name("openai") == "OpenAI"

    def test_unknown_provider_returns_none(self):
        assert get_provider_display_name("mystery_provider") is None
        assert get_provider_display_name(None) is None


# ── cli/config_target.py ──────────────────────────────────────────────────────


class TestResolveTarget:
    def test_none_returns_none(self):
        assert resolve_target(None) is None

    def test_existing_directory_is_directory_semantics(self, tmp_path):
        result = resolve_target(str(tmp_path))
        assert result.is_directory_semantics is True
        assert result.config_path == tmp_path / "hba.yaml"

    def test_existing_yaml_file_is_explicit_semantics(self, tmp_path):
        f = tmp_path / "custom.yaml"
        f.write_text("provider: openrouter\n", encoding="utf-8")
        result = resolve_target(str(f))
        assert result.is_directory_semantics is False
        assert result.config_path == f

    def test_existing_file_without_yaml_suffix_is_still_explicit_semantics(self, tmp_path):
        f = tmp_path / "custom.conf"
        f.write_text("provider: openrouter\n", encoding="utf-8")
        result = resolve_target(str(f))
        assert result.is_directory_semantics is False
        assert result.config_path == f

    def test_nonexistent_yaml_path_is_explicit_semantics(self, tmp_path):
        target = str(tmp_path / "does-not-exist.yaml")
        result = resolve_target(target)
        assert result.is_directory_semantics is False
        assert str(result.config_path) == target

    def test_nonexistent_yml_path_is_explicit_semantics(self, tmp_path):
        target = str(tmp_path / "does-not-exist.yml")
        result = resolve_target(target)
        assert result.is_directory_semantics is False

    def test_nonexistent_path_without_yaml_suffix_is_directory_semantics(self, tmp_path):
        target = str(tmp_path / "brand-new-dir")
        result = resolve_target(target)
        assert result.is_directory_semantics is True
        assert result.config_path == tmp_path / "brand-new-dir" / "hba.yaml"


# ── show ─────────────────────────────────────────────────────────────────────


class TestShow:
    def test_omitted_target_reports_default_layers_only(self, tmp_path, monkeypatch, capsys):
        _patch_layers(
            monkeypatch,
            tmp_path,
            home="provider: openrouter\nmodel: home-model\nenv:\n  OPENROUTER_API_KEY: sk-or-v1-abcd1234\n",
            project="model: project-model\n",
        )
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

        _cmd_show(None)
        out = capsys.readouterr().out

        assert "  target  :" not in out
        assert "[來源: home]" in out
        assert "[來源: project]" in out
        assert "project-model" in out
        assert "provider: openrouter（OpenRouter）" in out
        assert "sk-…1234" in out
        assert "sk-or-v1-abcd1234" not in out

    def test_missing_keys_shown_as_unset(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path)
        _cmd_show(None)
        out = capsys.readouterr().out
        assert "（未設定）" in out

    def test_directory_target_does_not_show_injected_env_and_warns(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: home-model\n")
        target_dir = tmp_path / "other_project"
        target_dir.mkdir()
        (target_dir / "hba.yaml").write_text("model: dir-model\nenv:\n  LEAKED: x\n", encoding="utf-8")

        _cmd_show(str(target_dir))
        out = capsys.readouterr().out

        assert "dir-model" in out
        assert "[來源: target]" in out
        assert "專案層語意" in out
        assert "不會注入" in out
        assert "警告" in out

    def test_explicit_yaml_target_shows_injected_env(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: home-model\n")
        target_file = tmp_path / "explicit.yaml"
        target_file.write_text("model: explicit-model\nenv:\n  MY_KEY: sk-abcdef1234\n", encoding="utf-8")

        _cmd_show(str(target_file))
        out = capsys.readouterr().out

        assert "explicit-model" in out
        assert "[來源: target]" in out
        assert "顯式檔語意" in out
        assert "sk-…1234" in out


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

    def test_task_flag_unknown_key_warns_without_failing(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\n")
        task_path = tmp_path / "task.yaml"
        task_path.write_text("unknown_key: 1\ninputs:\n  - a.mp4\n", encoding="utf-8")

        code = _cmd_validate(None, str(task_path))
        out = capsys.readouterr().out
        assert code == 0
        assert "忽略未知 key" in out
        assert "解析成功" in out

    def test_task_flag_missing_file_exit_1(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\n")
        assert _cmd_validate(None, str(tmp_path / "does-not-exist.yaml")) == 1

    def test_directory_target_env_ignored_not_a_failure(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: home-model\n")
        target_dir = tmp_path / "proj"
        target_dir.mkdir()
        (target_dir / "hba.yaml").write_text("model: dir-model\nenv:\n  X: y\n", encoding="utf-8")

        code = _cmd_validate(str(target_dir), None)
        out = capsys.readouterr().out
        assert code == 0
        assert "dir-model" in out
        assert "專案層語意" in out

    def test_explicit_target_yaml_parse_failure_exit_1(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\n")
        bad = tmp_path / "bad.yaml"
        bad.write_text("provider: [unclosed\n", encoding="utf-8")
        assert _cmd_validate(str(bad), None) == 1

    def test_target_missing_file_is_treated_as_omitted_layer_not_a_failure(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: m\n")
        missing = str(tmp_path / "does-not-exist.yaml")
        assert _cmd_validate(missing, None) == 0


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
        assert "openrouter（OpenRouter）" in out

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

    def test_cli_overrides_are_applied(self, tmp_path, monkeypatch):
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

    def test_directory_target_used_for_check(self, tmp_path, monkeypatch):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: home-model\n")
        target_dir = tmp_path / "proj"
        target_dir.mkdir()
        (target_dir / "hba.yaml").write_text("model: dir-model\n", encoding="utf-8")

        import litellm

        captured = {}

        def fake_completion(**kwargs):
            captured.update(kwargs)
            return object()

        monkeypatch.setattr(litellm, "completion", fake_completion)

        code = _cmd_check(str(target_dir), None, None)
        assert code == 0
        assert captured["model"] == "openrouter/dir-model"

    def test_missing_target_file_notes_and_falls_back_to_default_layers(self, tmp_path, monkeypatch, capsys):
        _patch_layers(monkeypatch, tmp_path, home="provider: openrouter\nmodel: home-model\n")
        missing = str(tmp_path / "does-not-exist.yaml")

        import litellm

        monkeypatch.setattr(litellm, "completion", lambda **kwargs: object())

        code = _cmd_check(missing, None, None)
        out = capsys.readouterr().out
        assert code == 0
        assert "此檔不存在，視同未提供此層" in out
        assert "home-model" in out


# ── init ─────────────────────────────────────────────────────────────────────


class TestInit:
    def _feed_inputs(self, monkeypatch, values):
        it = iter(values)
        monkeypatch.setattr("builtins.input", lambda prompt="": next(it))

    def test_omitted_target_writes_home_config_with_env_key(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5", "sk-test-1234"])

        run_init(target=None, force=False)

        data = yaml.safe_load(home_path.read_text(encoding="utf-8"))
        assert data["provider"] == "openrouter"
        assert data["model"] == "anthropic/claude-sonnet-4.5"
        assert data["env"]["OPENROUTER_API_KEY"] == "sk-test-1234"

    def test_openrouter_skips_api_key_when_blank(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5", ""])

        run_init(target=None, force=False)

        data = yaml.safe_load(home_path.read_text(encoding="utf-8"))
        assert "env" not in data

    def test_lm_studio_requires_api_base_and_reprompts_on_blank(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["2", "local-model", "", "http://localhost:1234/v1"])

        run_init(target=None, force=False)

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

        run_init(target=None, force=False)

        assert home_path.read_text(encoding="utf-8") == original

    def test_force_skips_confirmation_and_overwrites(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        home_path.write_text("provider: openrouter\nmodel: old-model\n", encoding="utf-8")
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5", ""])

        run_init(target=None, force=True)

        data = yaml.safe_load(home_path.read_text(encoding="utf-8"))
        assert data["model"] == "anthropic/claude-sonnet-4.5"

    def test_directory_target_writes_hba_yaml_without_env_section(self, tmp_path, monkeypatch):
        project_dir = tmp_path / "myproject"
        project_dir.mkdir()
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5"])

        run_init(target=str(project_dir), force=False)

        written = project_dir / "hba.yaml"
        assert written.is_file()
        data = yaml.safe_load(written.read_text(encoding="utf-8"))
        assert data["provider"] == "openrouter"
        assert "env" not in data

    def test_directory_target_nonexistent_dir_is_created(self, tmp_path, monkeypatch):
        new_dir = tmp_path / "brand-new"
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5"])

        run_init(target=str(new_dir), force=False)

        written = new_dir / "hba.yaml"
        assert written.is_file()
        assert new_dir.is_dir()

    def test_explicit_yaml_target_writes_env_section(self, tmp_path, monkeypatch):
        target_file = tmp_path / "custom.yaml"
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5", "sk-custom-1234"])

        run_init(target=str(target_file), force=False)

        data = yaml.safe_load(target_file.read_text(encoding="utf-8"))
        assert data["env"]["OPENROUTER_API_KEY"] == "sk-custom-1234"

    def test_invalid_provider_choice_reprompts(self, tmp_path, monkeypatch):
        home_path = tmp_path / "config.yaml"
        monkeypatch.setattr("cli.provider_config._HOME_CONFIG_PATH", home_path)
        self._feed_inputs(monkeypatch, ["nope", "99", "1", "anthropic/claude-sonnet-4.5", ""])

        run_init(target=None, force=False)

        data = yaml.safe_load(home_path.read_text(encoding="utf-8"))
        assert data["provider"] == "openrouter"

    def test_current_directory_dot_target_resolves_relative_to_cwd(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._feed_inputs(monkeypatch, ["1", "anthropic/claude-sonnet-4.5"])

        run_init(target=".", force=False)

        written = tmp_path / "hba.yaml"
        assert written.is_file()
        data = yaml.safe_load(written.read_text(encoding="utf-8"))
        assert data["provider"] == "openrouter"
        assert "env" not in data
