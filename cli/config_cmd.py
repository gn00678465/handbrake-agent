"""`hba config` 子命令群：init/show/validate/check，協助建立與診斷 provider 設定。

四層合併規則（內建預設 < home 層 < 專案層 < --config 顯式檔）與各項驗證規則的權威
實作皆在 `cli/provider_config.py`；本模組盡量呼叫既有函式
（`load_provider_settings_with_sources`、`resolve_llm`），不重複驗證邏輯，避免
兩份互不同步的「真相」。

子命令：
- `init`：互動式精靈，建立設定檔（見 `cli/config_init.py`）。
- `show`：顯示各層檔案狀態、合併後最終值（附來源層標註）與 env 資訊（金鑰遮蔽）。
- `validate`：靜態驗證，不呼叫 LLM；有任一 ✗ 時 exit code 1。
- `check`：實際呼叫 LiteLLM 送出極小 prompt，驗證 provider/model/api_base 真的可用。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from cli.config_init import run_init
from cli.provider_config import (
    _CLOUD_PROVIDER_ENV_KEYS,
    _GUIDANCE_MESSAGE,
    _KNOWN_PROVIDERS,
    _read_yaml_file,
    get_home_config_path,
    get_project_config_path,
    load_provider_settings,
    load_provider_settings_with_sources,
    resolve_llm,
)

_FRIENDLY_CHECK_HINTS = {
    "openrouter": "常見原因：OPENROUTER_API_KEY 無效、額度用盡，或網路無法連線 OpenRouter。",
    "lm_studio": "常見原因：LM Studio 服務未啟動，或指定的模型尚未在 LM Studio 中載入（本機常見情境）。",
    "ollama": "常見原因：Ollama 服務未啟動（ollama serve），或指定的模型尚未執行 `ollama pull`。",
    "ollama_chat": "常見原因：Ollama 服務未啟動（ollama serve），或指定的模型尚未執行 `ollama pull`。",
}


def build_parser() -> argparse.ArgumentParser:
    """組出 `hba config` 的 argparse parser（含 init/show/validate/check 四個子命令）。"""
    parser = argparse.ArgumentParser(
        prog="hba config",
        description="管理與診斷 LLM provider 設定（四層合併：CLI flag > --config 顯式檔 "
        "> 專案層 ./hba.yaml > home 層 ~/.config/hba/config.yaml）",
    )
    subparsers = parser.add_subparsers(dest="subcommand")

    init_parser = subparsers.add_parser("init", help="互動式建立設定檔")
    init_parser.add_argument(
        "--project", action="store_true", help="寫入專案層 ./hba.yaml（預設寫入 home 層 ~/.config/hba/config.yaml）"
    )
    init_parser.add_argument("--force", action="store_true", help="目標檔已存在時直接覆寫，不詢問確認")

    show_parser = subparsers.add_parser("show", help="顯示各層檔案狀態、合併後最終值與 env 資訊")
    show_parser.add_argument("--config", metavar="CONFIG_YAML", help="一併檢視 --config 顯式檔的合併結果")

    validate_parser = subparsers.add_parser("validate", help="靜態驗證設定檔，不呼叫 LLM")
    validate_parser.add_argument(
        "task_config", nargs="?", metavar="TASK_CONFIG", help="順便驗證任務設定檔（flags/inputs，非 provider 設定）"
    )
    validate_parser.add_argument("--config", metavar="CONFIG_YAML", help="一併驗證 --config 顯式檔")

    check_parser = subparsers.add_parser("check", help="實際呼叫 LLM 健檢，驗證 provider/model/api_base 可用")
    check_parser.add_argument("--config", metavar="CONFIG_YAML", help="使用 --config 顯式檔的設定送出健檢")
    check_parser.add_argument("--model", metavar="MODEL", help="覆寫設定檔中的 model")
    check_parser.add_argument("--provider", metavar="PROVIDER", help="覆寫設定檔中的 provider")

    return parser


def config_main() -> None:
    """`hba config` 入口點：無子命令時印 help，否則分派到對應子命令並依結果設定 exit code。"""
    parser = build_parser()
    args = parser.parse_args()

    if not args.subcommand:
        parser.print_help()
        return

    if args.subcommand == "init":
        run_init(project=args.project, force=args.force)
    elif args.subcommand == "show":
        _cmd_show(args.config)
    elif args.subcommand == "validate":
        sys.exit(_cmd_validate(args.config, args.task_config))
    elif args.subcommand == "check":
        sys.exit(_cmd_check(args.config, args.model, args.provider))


# ── show ─────────────────────────────────────────────────────────────────────


def _mask_secret(value: Any) -> str:
    """遮蔽敏感值，只保留一小段前綴（key 格式常見前綴，如 sk-）與末 4 碼。"""
    s = str(value)
    if len(s) <= 4:
        return "…" + s
    prefix = s[:3] if len(s) > 8 else ""
    return f"{prefix}…{s[-4:]}"


def _print_env_section(layer_label: str, raw: Dict[str, Any]) -> None:
    """印出單一層設定檔 env: 區段內定義的變數名（值遮蔽）。"""
    env_section = raw.get("env") if isinstance(raw.get("env"), dict) else None
    if not env_section:
        print(f"  {layer_label} 層：無 env: 區段")
        return
    print(f"  {layer_label} 層：")
    for key, value in env_section.items():
        print(f"    {key} = {_mask_secret(value)}")


def _cmd_show(explicit_path: Optional[str]) -> None:
    """`hba config show`：印檔案狀態、合併後最終值（附來源層）、env 資訊。"""
    home_path = get_home_config_path()
    project_path = get_project_config_path()

    print("[hba config show]\n")
    print("設定檔層級：")
    print(f"  home    : {home_path}（{'存在' if home_path.is_file() else '不存在'}）")
    print(f"  project : {project_path}（{'存在' if project_path.is_file() else '不存在'}）")
    if explicit_path:
        explicit_p = Path(explicit_path)
        print(f"  explicit: {explicit_p}（{'存在' if explicit_p.is_file() else '不存在'}）")

    settings, sources = load_provider_settings_with_sources(explicit_path)

    print("\n合併後最終值：")
    for key in ("provider", "model", "api_base"):
        if key in settings:
            print(f"  {key:<8}: {settings[key]}  [來源: {sources.get(key, '?')}]")
        else:
            print(f"  {key:<8}: （未設定）")

    print("\nenv 資訊：")
    home_raw = _read_yaml_file(home_path)
    _print_env_section("home", home_raw)
    if explicit_path:
        explicit_raw = _read_yaml_file(Path(explicit_path))
        _print_env_section("explicit", explicit_raw)

    provider = settings.get("provider")
    env_key_name = _CLOUD_PROVIDER_ENV_KEYS.get(provider)
    if env_key_name:
        present = env_key_name in os.environ
        print(f"\n  雲端 provider '{provider}' 對應環境變數 {env_key_name}：{'已設定' if present else '未設定'}")


# ── validate ─────────────────────────────────────────────────────────────────


def _check_layer_parses(label: str, path: Path) -> bool:
    """檢查單一層設定檔是否可解析（不存在視為通過，略過）。"""
    if not path.is_file():
        print(f"  ✓ {label}（{path}）：不存在，略過")
        return True
    try:
        _read_yaml_file(path)
    except ValueError as e:
        print(f"  ✗ {label}（{path}）：YAML 解析失敗 — {e}")
        return False
    print(f"  ✓ {label}（{path}）：存在，YAML 可解析")
    return True


def _cmd_validate(explicit_path: Optional[str], task_config_path: Optional[str]) -> int:
    """`hba config validate`：靜態驗證，逐項印 ✓/✗/⚠，回傳 exit code（有 ✗ 則 1）。"""
    print("[hba config validate]\n")
    ok = True

    print("設定檔解析：")
    home_ok = _check_layer_parses("home 層 (~/.config/hba/config.yaml)", get_home_config_path())
    project_ok = _check_layer_parses("project 層 (./hba.yaml)", get_project_config_path())
    explicit_ok = True
    if explicit_path:
        explicit_ok = _check_layer_parses(f"顯式檔 (--config {explicit_path})", Path(explicit_path))
    layers_ok = home_ok and project_ok and explicit_ok
    ok = ok and layers_ok

    settings: Dict[str, Any] = {}
    if layers_ok:
        print("\n合併與跨層警告（沿用 provider_config 既有邏輯，若有 ⚠ 會印在下方）：")
        settings, _sources = load_provider_settings_with_sources(explicit_path)
    else:
        print("\n[Config] 因上方解析失敗，略過設定完整性檢查")
        ok = False

    if layers_ok:
        print("\n設定完整性：")
        try:
            resolve_llm(None, settings)
        except ValueError as e:
            msg = str(e)
            if msg == _GUIDANCE_MESSAGE:
                print("  ✗ provider/model 未完整設定")
                print(msg)
            else:
                print(f"  ✗ {msg}")
            ok = False
        else:
            provider = settings.get("provider")
            model = settings.get("model")
            print(f"  ✓ provider/model 已設定（provider={provider}, model={model}）")
            if provider not in _KNOWN_PROVIDERS:
                print(f"  ⚠ provider '{provider}' 不在已知清單，將原樣傳給 LiteLLM（未做啟動期驗證）")
            else:
                print(f"  ✓ provider '{provider}' 為已知 provider")

    if task_config_path:
        print(f"\n任務設定檔（{task_config_path}）：")
        from cli.config_loader import load_config

        try:
            cfg = load_config(task_config_path)
        except (FileNotFoundError, ValueError) as e:
            print(f"  ✗ {e}")
            ok = False
        else:
            print(f"  ✓ 解析成功（settings {len(cfg['settings'])} 項、inputs {len(cfg['inputs'])} 筆）")

    print("\n總結：" + ("✓ 全部通過" if ok else "✗ 有項目未通過，請見上方 ✗ 標記"))
    return 0 if ok else 1


# ── check ────────────────────────────────────────────────────────────────────


def _cmd_check(explicit_path: Optional[str], cli_model: Optional[str], cli_provider: Optional[str]) -> int:
    """`hba config check`：實際呼叫 litellm.completion 送出極小 prompt，驗證連線可用。"""
    print("[hba config check]\n")

    settings = load_provider_settings(explicit_path)
    try:
        model_str, api_base = resolve_llm(cli_model, settings, cli_provider=cli_provider)
    except ValueError as e:
        print(f"✗ {e}")
        return 1

    print(f"provider/model: {model_str}")
    print(f"api_base      : {api_base or '（未設定，使用 provider 預設端點）'}")
    print("\n正在呼叫 LiteLLM 健檢（極小 prompt，timeout=30s）...")

    import litellm

    start = time.monotonic()
    try:
        litellm.completion(
            model=model_str,
            messages=[{"role": "user", "content": "ping"}],
            api_base=api_base,
            max_tokens=8,
            timeout=30,
        )
    except Exception as e:
        elapsed = time.monotonic() - start
        print(f"\n✗ 健檢失敗（耗時 {elapsed:.2f}s）：{e}")
        base_provider = model_str.split("/", 1)[0]
        hint = _FRIENDLY_CHECK_HINTS.get(base_provider)
        if hint:
            print(hint)
        return 1

    elapsed = time.monotonic() - start
    print(f"\n✓ 健檢成功，往返耗時 {elapsed:.2f}s")
    return 0
