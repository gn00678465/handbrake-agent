"""`hba config init`：互動式精靈，建立設定檔（home 層 / TARGET 專案層 / TARGET 顯式檔）。

流程：選 provider → 輸入 model → （視 provider）輸入 api_base → （僅雲端 provider，
且非專案層語意）輸入 API key → 寫入 YAML。全程用 `builtins.input()` 讀取輸入，
方便測試以 monkeypatch 假造使用者輸入序列。TARGET 位置引數的語意判斷見
`cli/config_target.py`。
"""

from __future__ import annotations

import builtins
from typing import Any, Dict, Optional

import yaml

from cli.config_target import resolve_target
from cli.provider_config import _CLOUD_PROVIDER_ENV_KEYS, get_home_config_path, get_provider_display_name

_PROVIDER_CHOICES = ["openrouter", "lm_studio", "ollama", "openai"]

_MODEL_EXAMPLES = {
    "openrouter": "anthropic/claude-sonnet-4.5",
    "lm_studio": "qwen2.5-coder-32b-instruct",
    "ollama": "qwen3:8b",
    "openai": "gpt-4o",
}


def run_init(target: Optional[str], force: bool) -> None:
    """執行互動式設定精靈，寫出設定檔。

    Args:
        target: TARGET 位置引數（見 `cli/config_target.py`）。省略時寫入 home 層
            `~/.config/hba/config.yaml`；目錄語意寫入 `<目錄>/hba.yaml`（專案層
            語意，不寫 `env:` 區段、不問 API key，目錄不存在會 mkdir -p 建立）；
            顯式檔語意（`.yaml`/`.yml` 路徑）寫入該檔，可寫 `env:` 區段。
        force: True 時目標檔已存在也直接覆寫，不詢問確認。
    """
    resolved = resolve_target(target)
    if resolved is None:
        target_path = get_home_config_path()
        is_project_semantics = False
    else:
        target_path = resolved.config_path
        is_project_semantics = resolved.is_directory_semantics

    print(f"[hba config init] 目標檔案：{target_path}")
    if target_path.is_file() and not force:
        print("\n檔案已存在，現有內容如下：")
        print(target_path.read_text(encoding="utf-8"))
        answer = builtins.input("是否覆寫？[y/N] ").strip().lower()
        if answer != "y":
            print("[hba config init] 已取消，未變更任何檔案。")
            return

    provider = _prompt_provider()
    model = _prompt_model(provider)
    api_base = _prompt_api_base(provider)

    data: Dict[str, Any] = {"provider": provider, "model": model}
    if api_base:
        data["api_base"] = api_base

    if is_project_semantics:
        print(
            "\n[hba config init] 專案層語意：此檔的 env: 區段會被忽略，略過 API key 設定。"
            "若需要 API key，請改用 shell 環境變數，或改寫 home 層 ~/.config/hba/config.yaml 的 env: 區段。"
        )
    elif provider in _CLOUD_PROVIDER_ENV_KEYS:
        api_key = _prompt_api_key(provider)
        if api_key:
            data["env"] = {_CLOUD_PROVIDER_ENV_KEYS[provider]: api_key}
        else:
            env_key = _CLOUD_PROVIDER_ENV_KEYS[provider]
            print(f"[hba config init] 略過 API key，請確認 shell 環境變數已設定（{env_key}）。")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    with target_path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)

    print(f"\n[hba config init] 已寫入 {target_path}")
    print("下一步：")
    print("  hba config validate")
    print("  hba config check")


def _prompt_provider() -> str:
    """列出已知 provider（顯示名稱）供編號選擇，回傳選定的 provider 字面值（小寫）。"""
    print("\n選擇 provider：")
    for i, name in enumerate(_PROVIDER_CHOICES, 1):
        print(f"  {i}. {get_provider_display_name(name) or name}")
    while True:
        raw = builtins.input(f"輸入編號 [1-{len(_PROVIDER_CHOICES)}]: ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(_PROVIDER_CHOICES):
            return _PROVIDER_CHOICES[int(raw) - 1]
        print("輸入無效，請重新輸入編號。")


def _prompt_model(provider: str) -> str:
    """提示對應 provider 的 model 範例並讀取輸入，必填。"""
    display = get_provider_display_name(provider) or provider
    example = _MODEL_EXAMPLES.get(provider, "")
    while True:
        raw = builtins.input(f"輸入 {display} 的 model（範例：{example}）: ").strip()
        if raw:
            return raw
        print("model 為必填，請重新輸入。")


def _prompt_api_base(provider: str) -> Optional[str]:
    """依 provider 決定 api_base 是否必填：lm_studio 必填，ollama/openai 選填，openrouter 不問。"""
    display = get_provider_display_name(provider) or provider
    if provider == "openrouter":
        return None
    if provider == "lm_studio":
        while True:
            raw = builtins.input(f"輸入 {display} 的 api_base（必填，範例：http://localhost:1234/v1）: ").strip()
            if raw:
                return raw
            print("lm_studio 需要 api_base，請重新輸入。")
    raw = builtins.input(f"輸入 {display} 的 api_base（選填，直接按 Enter 略過）: ").strip()
    return raw or None


def _prompt_api_key(provider: str) -> Optional[str]:
    """僅雲端 provider、非專案層語意時會呼叫；提示會寫入設定檔的 env: 區段，選填。"""
    display = get_provider_display_name(provider) or provider
    env_key = _CLOUD_PROVIDER_ENV_KEYS[provider]
    print(f"\n輸入 {display} 的 API key，將寫入設定檔的 env: 區段（{env_key}）。")
    raw = builtins.input("API key（選填，直接按 Enter 略過並改用 shell 環境變數）: ").strip()
    return raw or None
