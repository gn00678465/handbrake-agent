"""LLM provider 設定讀取與組合（完整版：分層合併、env: 注入、啟動期驗證）。

提供：
- load_provider_settings(explicit_path): 四層合併（內建預設 < home 層 < 專案層
  < --config 顯式檔）讀出 provider/model/api_base，並處理 `env:` 區段注入與
  相關安全警告。
- load_provider_settings_with_sources(explicit_path, target_path=..., ...): 同上，
  但額外回傳每個 key 的來源層；並支援 `hba config` 子命令的 TARGET 位置引數
  （見 `cli/config_target.py`）——TARGET 可用目錄語意（env: 不注入，比照專案層
  安全規則）或顯式檔語意（env: 會注入，比照舊版 --config）疊加為最上層。
- resolve_llm(cli_model, settings, cli_provider): 組出 LiteLLM 的
  "provider/model" 字串與 api_base，交給 tools.ai_analyzer.analyze_video 使用；
  CLI flag（--provider/--model）的覆寫發生在這裡，不在 load_provider_settings。
- get_provider_display_name(provider): provider 字面值對應的人類可讀顯示名稱，
  僅供使用者面向輸出使用；設定檔的值、LiteLLM 模型字串、CLI flag 值一律維持
  小寫原樣，不受此對照影響。

設計依據：docs/adr/0001-provider-config.md、
docs/plans/2026-07-25-agent-refactor-plan.md 附錄 B 決議 1/3/4。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml

_HOME_CONFIG_PATH = Path.home() / ".config" / "hba" / "config.yaml"
_PROJECT_CONFIG_PATH = Path("./hba.yaml")

_SETTINGS_KEYS = ("provider", "model", "api_base")

# 內建預設層：刻意留空。ADR 明訂「無任何設定時快速失敗，沒有預設模型」，
# 因此四層合併的最底層沒有任何 key，只是把合併順序的概念完整表達出來。
_BUILTIN_DEFAULTS: Dict[str, Any] = {}

# ollama 走 LiteLLM 的 `ollama/` 前綴會呼叫舊版 `/api/generate`，品質較差；
# 官方建議一律使用 `ollama_chat/`。見 ADR-0001。
_PROVIDER_NORMALIZATION = {"ollama": "ollama_chat"}

# 已知 provider 清單：啟動期驗證只認得這些名稱；未列舉者印警告後原樣直通（逃生口）。
_KNOWN_PROVIDERS = {"openrouter", "lm_studio", "ollama", "ollama_chat", "openai"}

# 雲端 provider → 該 provider 的 API key 環境變數名稱。用於判斷「api_base 來自
# 專案層、key 由 home 層 env: 注入」這個端點導流外洩風險組合（ADR Consequences）。
# 目前只有 openrouter，寫成可擴充的 dict。
_CLOUD_PROVIDER_ENV_KEYS = {"openrouter": "OPENROUTER_API_KEY"}

# provider 字面值 → 人類可讀顯示名稱，僅供使用者面向輸出（CLI 訊息、互動精靈選單）；
# 設定檔的值、LiteLLM 模型字串、CLI flag 值一律維持小寫原樣，不受此對照影響。
_PROVIDER_DISPLAY_NAMES = {
    "openrouter": "OpenRouter",
    "lm_studio": "LM Studio",
    "ollama": "Ollama",
    "ollama_chat": "Ollama",
    "openai": "OpenAI",
}

_GUIDANCE_MESSAGE = """尚未設定 provider 與 model，請在 ~/.config/hba/config.yaml 建立設定檔（或用 --config 指定檔案）。

雲端範例（OpenRouter，API key 透過 env: 區段注入，僅 home 層與 --config 顯式檔生效）：

  provider: openrouter
  model: anthropic/claude-sonnet-4.5
  env:
    OPENROUTER_API_KEY: sk-or-v1-...

本地範例（LM Studio，api_base 必填，無預設值）：

  provider: lm_studio
  model: local-model
  api_base: http://localhost:1234/v1

設定檔路徑：~/.config/hba/config.yaml（機器層，適合放 key）。
專案層 ./hba.yaml 可疊加偏好設定（不建議放 key，見 env: 區段的注入限制）。"""


def get_provider_display_name(provider: Optional[str]) -> Optional[str]:
    """回傳 provider 的人類可讀顯示名稱；未知或 None 時回傳 None（呼叫端應 fallback 顯示字面值）。"""
    if provider is None:
        return None
    return _PROVIDER_DISPLAY_NAMES.get(provider)


def _read_yaml_file(path: Path) -> Dict[str, Any]:
    """讀取單一 YAML 檔，回傳完整 dict（含 provider/model/api_base 與 env: 區段）。

    檔案不存在時回傳空 dict；YAML 解析失敗則拋出附檔案路徑的 ValueError；
    頂層非 mapping 時視同空設定。
    """
    if not path.is_file():
        return {}

    try:
        with path.open("r", encoding="utf-8") as f:
            raw = yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise ValueError(f"YAML 解析失敗（{path}）：{e}") from e

    if not isinstance(raw, dict):
        return {}

    return raw


def _extract_settings(raw: Dict[str, Any]) -> Dict[str, Any]:
    """從單一 YAML 檔的完整 dict 中抽出 provider/model/api_base 三個 key。"""
    return {key: raw[key] for key in _SETTINGS_KEYS if key in raw}


def _inject_env(raw: Dict[str, Any]) -> None:
    """把 raw 的 env: 區段注入 os.environ（setdefault，不覆寫既有環境變數）。"""
    env_section = raw.get("env")
    if not isinstance(env_section, dict):
        return
    for key, value in env_section.items():
        os.environ.setdefault(str(key), str(value))


def _warn_env_ignored(description: str) -> None:
    """印警告：某層設定檔的 env: 區段被忽略，不注入環境變數（專案層安全規則）。

    共用於「真正的專案層 ./hba.yaml」與「hba config TARGET 的目錄語意層」，
    兩者的安全規則相同，避免各自維護一份幾乎相同的警告文字。
    """
    print(
        f"[Config] 警告：{description} 出現 'env:' 區段，已忽略，不注入環境變數。"
        "若此層能設定環境變數，惡意的設定檔可能把 home 層的 API key 導向攻擊者端點；"
        "請把 API key 放在 ~/.config/hba/config.yaml 的 env: 區段。"
    )


def get_home_config_path() -> Path:
    """回傳 home 層設定檔路徑（~/.config/hba/config.yaml）。

    以函式包裝模組層級常數 `_HOME_CONFIG_PATH`，供 `cli/config_cmd.py` 等其他模組
    取用；函式在呼叫當下讀取模組全域變數，因此測試以 monkeypatch 替換
    `_HOME_CONFIG_PATH` 時此函式仍會回傳替換後的值。
    """
    return _HOME_CONFIG_PATH


def get_project_config_path() -> Path:
    """回傳專案層設定檔路徑（./hba.yaml）。行為說明見 `get_home_config_path`。"""
    return _PROJECT_CONFIG_PATH


def load_provider_settings_with_sources(
    explicit_path: Optional[str] = None,
    *,
    target_path: Optional[Path] = None,
    target_inject_env: bool = True,
    target_label: str = "target",
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """四層合併讀取 provider 設定：內建預設 < home 層 < 專案層 < 最上層。

    最上層有兩種呼叫介面，共用同一份合併／警告邏輯（不重複實作）：

    - `explicit_path`：舊介面，供 `main.py` 的任務 `--config` flag 沿用；等同
      `target_path=Path(explicit_path)`、`target_inject_env=True`、
      `target_label="explicit"`——env: 一律注入，行為與重構前完全相同。
    - `target_path` / `target_inject_env` / `target_label`：新介面，供
      `hba config` 子命令的 TARGET 位置引數（見 `cli/config_target.py`）使用。
      TARGET 為目錄語意時呼叫端應傳 `target_inject_env=False`（比照專案層安全
      規則：env: 出現時印警告但不注入）；為顯式檔語意時傳 `target_inject_env=True`。

    兩種介面互斥：`explicit_path` 非 None 時會覆寫 `target_path` 等關鍵字參數，
    因此一般呼叫端只會用到其中一種。

    同時處理 `env:` 區段與跨層警告：
    - home 層與「允許注入」的最上層，其 `env:` 會注入 os.environ（setdefault）。
    - 專案層（./hba.yaml）與「不允許注入」的最上層，其 `env:` 印警告並忽略——
      機制強制的安全設計，理由見 docs/adr/0001-provider-config.md Consequences。
    - 當最終 provider 是雲端 provider、api_base 來自「不允許注入」的層、而該
      provider 的 key 是由 home 層 env: 注入時，印醒目警告（端點導流外洩防護）。

    Args:
        explicit_path: 舊介面用的顯式檔路徑（可為 None）。
        target_path: 新介面用的最上層檔案路徑（可能不存在；可為 None）。
        target_inject_env: 最上層的 env: 是否注入 os.environ。
        target_label: sources dict 中最上層的來源標籤。

    Returns:
        (settings, sources)：settings 只含 provider/model/api_base 三個 key
        （缺者不存在，非 None）；sources 為同樣的 key 對應到決定該值的層名稱
        （"home" / "project" / target_label），缺者不存在。
    """
    if explicit_path is not None:
        target_path = Path(explicit_path)
        target_inject_env = True
        target_label = "explicit"

    home_raw = _read_yaml_file(_HOME_CONFIG_PATH)
    project_raw = _read_yaml_file(_PROJECT_CONFIG_PATH)
    top_raw = _read_yaml_file(target_path) if target_path is not None else {}

    settings: Dict[str, Any] = dict(_BUILTIN_DEFAULTS)
    sources: Dict[str, str] = {}
    for layer_name, raw in (("home", home_raw), ("project", project_raw), (target_label, top_raw)):
        for key, value in _extract_settings(raw).items():
            settings[key] = value
            sources[key] = layer_name

    # env: 注入——home 層一律注入；最上層依 target_inject_env 決定。
    _inject_env(home_raw)
    if target_path is not None:
        if target_inject_env:
            _inject_env(top_raw)
        elif "env" in top_raw:
            _warn_env_ignored(f"{target_label} 層設定檔（{target_path}）")

    if "env" in project_raw:
        _warn_env_ignored("專案層設定檔（./hba.yaml）")

    # api_base 跨層警告：雲端 provider 的 api_base 來自「不允許注入」的層，且該
    # provider 的 key 是由 home 層 env: 注入（而非 shell 既有環境變數）時，該 key
    # 會被送往該層指定的端點——提示醒目警告，但不阻擋執行（殘留風險，見 ADR）。
    no_inject_source_layers = {"project"}
    layer_paths: Dict[str, Path] = {"home": _HOME_CONFIG_PATH, "project": _PROJECT_CONFIG_PATH}
    if target_path is not None:
        layer_paths[target_label] = target_path
        if not target_inject_env:
            no_inject_source_layers.add(target_label)

    final_provider = settings.get("provider")
    env_key_name = _CLOUD_PROVIDER_ENV_KEYS.get(final_provider)
    home_env_keys = home_raw.get("env") if isinstance(home_raw.get("env"), dict) else {}
    api_base_source = sources.get("api_base")
    if env_key_name and api_base_source in no_inject_source_layers and env_key_name in home_env_keys:
        api_base_path = layer_paths.get(api_base_source, "?")
        print(
            f"[Config] ⚠️ 警告：api_base 來自 {api_base_source} 層設定檔（{api_base_path}），"
            f"而 provider '{final_provider}' 的金鑰（{env_key_name}）由 home 層 env: 注入。"
            f"這把金鑰會被送往該層指定的端點——請確認該 api_base 可信，"
            f"否則移除該層的 api_base，或改用允許注入 env 的來源。"
        )

    return settings, sources


def load_provider_settings(explicit_path: Optional[str] = None) -> Dict[str, Any]:
    """四層合併讀取 provider 設定，回傳合併後的值。

    委派 `load_provider_settings_with_sources`，只回傳 settings（不含來源層資訊）。
    介面與行為和重構前完全相同，供既有呼叫端（`main.py` 等）直接使用。

    Args:
        explicit_path: `--config` 指定的檔案路徑（可為 None）。

    Returns:
        只含 provider/model/api_base 三個 key 的 dict（缺者不存在，非 None）。
    """
    settings, _sources = load_provider_settings_with_sources(explicit_path)
    return settings


def resolve_llm(
    cli_model: Optional[str],
    settings: Dict[str, Any],
    cli_provider: Optional[str] = None,
) -> Tuple[str, Optional[str]]:
    """組合 LiteLLM 模型字串與 api_base，並做啟動期驗證。

    Args:
        cli_model: 使用者透過 `--model` 顯式指定的值；None 表示未指定。
        settings: load_provider_settings() 的回傳值。
        cli_provider: 使用者透過 `--provider` 顯式指定的值；None 表示未指定，
            沿用 settings 中的 provider。

    Returns:
        (litellm_model_string, api_base)

    Raises:
        ValueError: 缺 provider 或 model（附完整引導訊息）；
            provider 為 lm_studio 但缺 api_base。
    """
    provider = cli_provider if cli_provider is not None else settings.get("provider")
    model = cli_model if cli_model is not None else settings.get("model")

    if not provider or not model:
        raise ValueError(_GUIDANCE_MESSAGE)

    provider = _PROVIDER_NORMALIZATION.get(provider, provider)
    api_base = settings.get("api_base")

    if provider == "lm_studio" and not api_base:
        raise ValueError("lm_studio 需要 api_base（例：http://localhost:1234/v1）")

    if provider not in _KNOWN_PROVIDERS:
        print(f"[Config] 警告：未知 provider '{provider}'，已跳過啟動期驗證，原樣傳給 LiteLLM")

    return f"{provider}/{model}", api_base
