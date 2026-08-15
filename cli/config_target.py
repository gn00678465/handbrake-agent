"""`hba config` 的 TARGET 位置引數解析。

TARGET 是 init/show/validate/check 共用的可選位置引數，取代舊版的 `--project` /
`--config` flag。同一個字串依語意分成兩種：

- 目錄（現存目錄，或不存在但字串本身不像檔案）→ 指向 `<目錄>/hba.yaml`，
  **專案層語意**：env: 區段不注入（比照 `./hba.yaml` 專案層的安全規則）。
- `.yaml` / `.yml` 檔案路徑（現存檔案，或不存在但副檔名符合）→ **顯式檔語意**：
  env: 區段會注入（比照舊版 `--config` 顯式檔規則）。

判斷規則見 `resolve_target` docstring。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_YAML_SUFFIXES = (".yaml", ".yml")


@dataclass(frozen=True)
class ConfigTarget:
    """TARGET 位置引數解析後的結果。

    Attributes:
        raw: 使用者輸入的原始字串（未解析）。
        config_path: 實際指向的設定檔路徑（目錄語意會補上 `hba.yaml`）。
        is_directory_semantics: True 為目錄／專案層語意（env: 不注入）；
            False 為顯式檔語意（env: 會注入）。
    """

    raw: str
    config_path: Path
    is_directory_semantics: bool


def resolve_target(target: Optional[str]) -> Optional[ConfigTarget]:
    """解析 TARGET 位置引數，判斷目錄／專案層語意或顯式檔語意。

    判斷規則（依序，第一個符合者生效）：
    1. 現存目錄 → 目錄語意，指向 `<target>/hba.yaml`。
    2. 現存檔案 → 顯式檔語意，就是該檔案本身（不論副檔名）。
    3. 都不存在：副檔名為 `.yaml` / `.yml` → 顯式檔語意；否則視為尚未建立的
       目錄 → 目錄語意，指向 `<target>/hba.yaml`（供 `init` 建立新專案用）。

    Args:
        target: CLI 傳入的 TARGET 字串；None 表示省略（呼叫端應維持四層合併的
            預設行為，不疊加任何額外層）。

    Returns:
        None（target 為 None 時）；否則 ConfigTarget。
    """
    if target is None:
        return None

    p = Path(target)
    if p.is_dir():
        return ConfigTarget(raw=target, config_path=p / "hba.yaml", is_directory_semantics=True)
    if p.is_file():
        return ConfigTarget(raw=target, config_path=p, is_directory_semantics=False)
    if p.suffix.lower() in _YAML_SUFFIXES:
        return ConfigTarget(raw=target, config_path=p, is_directory_semantics=False)
    return ConfigTarget(raw=target, config_path=p / "hba.yaml", is_directory_semantics=True)
