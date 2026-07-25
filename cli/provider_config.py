"""LLM provider 設定讀取與組合（A0 階段：最小實作）。

提供：
- load_provider_settings(explicit_path): 讀 home 層與（可選的）顯式指定檔，
  逐 key 淺合併，回傳只含 provider/model/api_base 三個 key 的 dict。
- resolve_llm(cli_model, settings): 組出 LiteLLM 的 "provider/model" 字串
  與 api_base，交給 tools.ai_analyzer.analyze_video 使用。

範圍界線（A0）：不做分層合併（CLI > --config > ./hba.yaml > home）、不做
`env:` 注入、不做啟動期完整驗證與引導訊息、不加 --provider flag。這些屬於
「A 其餘」，見 docs/plans/2026-07-25-agent-refactor-plan.md 附錄 A、
docs/adr/0001-provider-config.md。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml

_HOME_CONFIG_PATH = Path.home() / ".config" / "hba" / "config.yaml"
_PROJECT_CONFIG_PATH = Path("./hba.yaml")

_SETTINGS_KEYS = ("provider", "model", "api_base")

# ollama 走 LiteLLM 的 `ollama/` 前綴會呼叫舊版 `/api/generate`，品質較差；
# 官方建議一律使用 `ollama_chat/`。見 ADR-0001。
_PROVIDER_NORMALIZATION = {"ollama": "ollama_chat"}


def _read_yaml_settings(path: Path) -> Dict[str, Any]:
    """讀取單一 YAML 檔並抽出 provider/model/api_base 三個 key。

    檔案不存在時回傳空 dict；YAML 解析失敗則拋出附檔案路徑的 ValueError。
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

    return {key: raw[key] for key in _SETTINGS_KEYS if key in raw}


def load_provider_settings(explicit_path: Optional[str] = None) -> Dict[str, Any]:
    """讀取 provider 設定：home 層設定檔，再由 explicit_path（若有）逐 key 覆蓋。

    Args:
        explicit_path: `--config` 指定的檔案路徑（可為 None）。

    Returns:
        只含 provider/model/api_base 三個 key 的 dict（缺者不存在，非 None）。
    """
    settings = _read_yaml_settings(_HOME_CONFIG_PATH)

    if explicit_path:
        explicit = _read_yaml_settings(Path(explicit_path))
        settings.update(explicit)

    if _PROJECT_CONFIG_PATH.exists():
        print("[Config] A0 階段不讀專案層設定（./hba.yaml）")

    return settings


def resolve_llm(cli_model: Optional[str], settings: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    """組合 LiteLLM 模型字串與 api_base。

    Args:
        cli_model: 使用者透過 `--model` 顯式指定的值；None 表示未指定。
        settings: load_provider_settings() 的回傳值。

    Returns:
        (litellm_model_string, api_base)

    Raises:
        ValueError: settings 缺少 provider 或 model（且 cli_model 亦未提供）。
    """
    provider = settings.get("provider")
    model = cli_model if cli_model is not None else settings.get("model")

    if not provider or not model:
        raise ValueError("請在 ~/.config/hba/config.yaml 設定 provider 與 model")

    provider = _PROVIDER_NORMALIZATION.get(provider, provider)

    return f"{provider}/{model}", settings.get("api_base")
