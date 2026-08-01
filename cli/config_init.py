"""`hba config init`：互動式精靈，建立 home 層或專案層的 provider 設定檔。

流程：選 provider → 輸入 model → （視 provider）輸入 api_base → （僅雲端 provider，
且非 --project 模式）輸入 API key → 寫入 YAML。全程用 `builtins.input()` 讀取輸入，
方便測試以 monkeypatch 假造使用者輸入序列。
"""

from __future__ import annotations

import builtins
from typing import Any, Dict, Optional

import yaml

from cli.provider_config import _CLOUD_PROVIDER_ENV_KEYS, get_home_config_path, get_project_config_path

_PROVIDER_CHOICES = ["openrouter", "lm_studio", "ollama", "openai"]

_MODEL_EXAMPLES = {
    "openrouter": "anthropic/claude-sonnet-4.5",
    "lm_studio": "qwen2.5-coder-32b-instruct",
    "ollama": "qwen3:8b",
    "openai": "gpt-4o",
}


def run_init(project: bool, force: bool) -> None:
    """執行互動式設定精靈，寫出設定檔。

    Args:
        project: True 時寫入專案層 `./hba.yaml`（不寫 `env:` 區段，且不詢問 API key）；
            False 時寫入 home 層 `~/.config/hba/config.yaml`。
        force: True 時目標檔已存在也直接覆寫，不詢問確認。
    """
    target_path = get_project_config_path() if project else get_home_config_path()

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

    if project:
        print(
            "\n[hba config init] --project 模式：專案層 ./hba.yaml 的 env: 區段會被忽略，略過 API key 設定。"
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
    """列出已知 provider 供編號選擇，回傳選定的 provider 名稱。"""
    print("\n選擇 provider：")
    for i, name in enumerate(_PROVIDER_CHOICES, 1):
        print(f"  {i}. {name}")
    while True:
        raw = builtins.input(f"輸入編號 [1-{len(_PROVIDER_CHOICES)}]: ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(_PROVIDER_CHOICES):
            return _PROVIDER_CHOICES[int(raw) - 1]
        print("輸入無效，請重新輸入編號。")


def _prompt_model(provider: str) -> str:
    """提示對應 provider 的 model 範例並讀取輸入，必填。"""
    example = _MODEL_EXAMPLES.get(provider, "")
    while True:
        raw = builtins.input(f"輸入 model（範例：{example}）: ").strip()
        if raw:
            return raw
        print("model 為必填，請重新輸入。")


def _prompt_api_base(provider: str) -> Optional[str]:
    """依 provider 決定 api_base 是否必填：lm_studio 必填，ollama/openai 選填，openrouter 不問。"""
    if provider == "openrouter":
        return None
    if provider == "lm_studio":
        while True:
            raw = builtins.input("輸入 api_base（必填，範例：http://localhost:1234/v1）: ").strip()
            if raw:
                return raw
            print("lm_studio 需要 api_base，請重新輸入。")
    raw = builtins.input("輸入 api_base（選填，直接按 Enter 略過）: ").strip()
    return raw or None


def _prompt_api_key(provider: str) -> Optional[str]:
    """僅雲端 provider 會呼叫；提示會寫入 home 層 env: 區段，選填。"""
    env_key = _CLOUD_PROVIDER_ENV_KEYS[provider]
    print(f"\n輸入 {provider} 的 API key，將寫入 home 層設定檔的 env: 區段（{env_key}）。")
    raw = builtins.input("API key（選填，直接按 Enter 略過並改用 shell 環境變數）: ").strip()
    return raw or None
