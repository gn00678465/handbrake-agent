"""Video analysis using LiteLLM"""

import json
from typing import Any, Dict, Optional

import litellm

_fallback_count = 0

CRF_MIN = 18
CRF_MAX = 28

VALID_PRESETS = (
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
)

# 交給 litellm 的 response_format JSON Schema：把「CRF 範圍」「preset 白名單」
# 這類規則從 prompt 移到解碼層（provider 支援時由後端 constrained decoding 保證）。
# 五個必要欄位對應 `_parse_ai_response` 的 required_fields。
ANALYSIS_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "recommended_crf": {
            "type": "integer",
            # 刻意不帶 minimum/maximum：OpenRouter 轉 Anthropic 對 integer 型別的
            # minimum/maximum 回 400（"properties maximum, minimum are not supported"），
            # 導致每次呼叫都先吃一次失敗才降級。範圍保護改由 `_parse_ai_response` 的
            # 程式端 crf ∈ [CRF_MIN, CRF_MAX] 驗證負責，不受影響。
            "description": "H.265 CRF 值，18-28，越低品質越好但檔案越大",
        },
        "preset": {
            "type": "string",
            "enum": list(VALID_PRESETS),
            "description": "編碼速度與壓縮效率的權衡",
        },
        "resolution": {
            "type": "string",
            "description": "目標解析度（例如 '1920x1080'），或 'keep' 表示維持原解析度",
        },
        "estimated_size_reduction": {
            "type": "string",
            "description": "預估壓縮率，例如 '40%'",
        },
        "reasoning": {
            "type": "string",
            "description": "簡短說明建議理由",
        },
    },
    "required": [
        "recommended_crf",
        "preset",
        "resolution",
        "estimated_size_reduction",
        "reasoning",
    ],
    "additionalProperties": False,
}


class AIResponseParseError(Exception):
    """AI 回應無法解析成合法的轉碼參數。

    涵蓋三種失敗：JSON 語法錯誤、缺少必要欄位、欄位值超出程式端驗證的範圍
    （crf 超出 [18,28] 或 preset 不在白名單）。帶原始回應的前 200 字，供上層
    （main.py 的 except、evals 的斷路器）記錄診斷。
    """

    def __init__(self, reason: str, raw_response: str):
        self.reason = reason
        self.raw_snippet = raw_response[:200]
        super().__init__(f"{reason}（回應前 200 字：{self.raw_snippet!r}）")


def get_fallback_count() -> int:
    """回傳 `_parse_ai_response` 觸發解析失敗的累計次數（S2 起不再代表「用了預設值」，
    而是「這次呼叫解析失敗、已 raise AIResponseParseError」；evals 的 fallback 紀律沿用此計數）"""
    return _fallback_count


def reset_fallback_count() -> None:
    """重置 fallback 計數（供測試 / 每次基線跑批之間重置）"""
    global _fallback_count
    _fallback_count = 0


def analyze_video(
    video_info: Dict[str, Any],
    file_size_mb: float,
    vmaf_data: Dict[str, Any] = None,
    model: str = "gpt5-mini",
    extra_prompt: str = None,
    api_base: Optional[str] = None,
) -> Dict[str, Any]:
    """
    使用 LiteLLM 分析影片並建議最佳轉碼參數

    Args:
        video_info: 影片資訊字典（來自 ffprobe）
        file_size_mb: 影片檔案大小（MB）
        vmaf_data: 上次轉碼的 vmaf.json pooled_metrics（可選）；
                   提供時 AI 會依據品質指標給出調整後的參數
        model: 完整的 LiteLLM 模型字串（例如 "openrouter/anthropic/claude-sonnet-4.5"）
        extra_prompt: 使用者自訂的額外提示詞，會附加在原始 prompt 後面
        api_base: 自訂 API 端點（本地 provider 如 lm_studio 需要）

    Returns:
        包含建議參數的字典

    Raises:
        AIResponseParseError: AI 回應無法解析成合法參數（JSON 錯誤、缺欄位、
            crf/preset 超出範圍）。呼叫端（main.py）負責攔截並回報。
    """
    messages = [
        {"role": "system", "content": build_system_prompt()},
        {"role": "user", "content": build_user_prompt(video_info, file_size_mb, vmaf_data, extra_prompt)},
    ]
    response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "transcode_params",
            "schema": ANALYSIS_RESPONSE_SCHEMA,
            "strict": True,
        },
    }

    try:
        response = litellm.completion(
            model=model,
            messages=messages,
            api_base=api_base,
            timeout=120.0,
            response_format=response_format,
        )
    except (litellm.UnsupportedParamsError, litellm.BadRequestError) as e:
        # 自適應降級（觸發一）：provider 不支援 response_format，僅重試一次不迴圈。
        print(f"[WARN] provider 不支援 response_format，退回 prompt 約束：{e}")
        response = litellm.completion(
            model=model,
            messages=messages,
            api_base=api_base,
            timeout=120.0,
        )
    else:
        # 自適應降級（觸發二）：呼叫成功但 content 為空——常見於本地 reasoning 模型
        # （例如 LM Studio + ornith）帶 response_format 時把 tokens 全塞進 reasoning
        # 通道，finish_reason=stop 但 content 恆為空字串。與觸發一共用「僅重試一次
        # 不迴圈」的預算：這是唯一的重試點，重試結果不論是否仍為空，都直接交給
        # `_parse_ai_response`（空字串會走該函式的 JSONDecodeError 分支拋出）。
        if not (response.choices[0].message.content or "").strip():
            print("[WARN] provider 回應內容為空（疑似 response_format 與 reasoning 模型不相容），退回 prompt 約束")
            response = litellm.completion(
                model=model,
                messages=messages,
                api_base=api_base,
                timeout=120.0,
            )

    final_content = response.choices[0].message.content or ""

    return _parse_ai_response(final_content)


def build_system_prompt() -> str:
    """
    構建靜態的 system prompt。

    內容為角色設定、CRF/preset/解析度規則、輸出 JSON schema 說明——恆定字串，
    不含任何影片相關內容，是 provider prefix cache 命中的前提（每支影片、每一輪
    都應該是同一段 system prompt）。

    Returns:
        system prompt 字串
    """
    return """你是一個專業的影片轉碼參數優化專家。請分析使用者提供的影片資訊，並建議最佳的 H.265 轉碼參數。

音訊：直接複製原始音軌，不重新編碼。

請根據以下原則提供建議：
1. **CRF 值**（18-28，越低品質越好但檔案越大）：
   - 高清晰度內容（1080p+）建議 20-24
   - 標清內容（720p-）建議 22-26
   - 考慮原始位元率和品質

2. **Preset**（速度與壓縮效率平衡）：
   - ultrafast, superfast, veryfast, faster, fast, medium, slow, slower, veryslow
   - 建議 medium 或 slow

3. **解析度**：
   - 如果原始解析度過高且位元率較低，建議降低解析度
   - 4K → 1080p, 1080p → 720p（如果合適）
   - 否則保持 "keep"

4. **預估壓縮率**：
   - H.265 通常可達到 30-50% 的壓縮率（不含音訊部分）

請以 JSON 格式回覆，格式如下：
```json
{
  "recommended_crf": 23,
  "preset": "medium",
  "resolution": "keep",
  "estimated_size_reduction": "40%",
  "reasoning": "簡短說明建議理由"
}
```

只回傳 JSON，不要有其他文字。"""


def build_user_prompt(
    video_info: Dict[str, Any],
    file_size_mb: float,
    vmaf_data: Dict[str, Any] = None,
    extra_prompt: str = None,
) -> str:
    """
    構建 user prompt：本次請求的可變內容（影片資訊、VMAF 反饋、使用者額外需求）。

    可變內容刻意放在（相對 system prompt 的）context 尾端，且彼此之間也依「愈不
    常變愈靠前」排列：影片資訊 → VMAF 反饋（有才附）→ 使用者額外需求（有才附）。

    Args:
        video_info: 影片資訊
        file_size_mb: 檔案大小（MB）
        vmaf_data: vmaf.json 的 pooled_metrics（可選）
        extra_prompt: 使用者自訂的額外提示詞，附加在 prompt 末尾（可選）

    Returns:
        user prompt 字串
    """
    video = video_info.get("video", {})

    prompt = f"""影片資訊：
- 解析度: {video.get("width", 0)}x{video.get("height", 0)}
- 編碼格式: {video.get("codec", "unknown")}
- 幀率: {video.get("fps", 0):.2f} fps
- 位元率: {video.get("bit_rate", 0) / 1000:.0f} kbps
- 像素格式: {video.get("pix_fmt", "unknown")}
- 檔案大小: {file_size_mb:.2f} MB
- 時長: {video_info.get("duration", 0):.1f} 秒"""

    # 有 VMAF 資料時，附上上次轉碼的品質反饋表，要求 AI 依指標調整參數
    if vmaf_data:

        def m(key: str) -> str:
            v = vmaf_data.get(key, {})
            mean = v.get("mean", None) if isinstance(v, dict) else None
            return f"{mean:.4f}" if mean is not None else "N/A"

        prompt += f"""

---
## 上次轉碼的 VMAF 品質反饋

以下是上次轉碼後 libvmaf 測量的 pooled_metrics（平均值），請依據這些數值調整參數：

| 指標 | 數值 | 意義 |
|------|------|------|
| VMAF 總分 | {m("vmaf")} | 0-100，越高越好，<70 表示需要調整 |
| ADM2（邊緣保留） | {m("integer_adm2")} | <0.88 表示邊緣模糊，建議 slower preset |
| ADM scale2（中細節）| {m("integer_adm_scale2")} | <0.85 表示中等細節損失 |
| ADM scale3（細部細節）| {m("integer_adm_scale3")} | <0.85 表示精細細節損失 |
| VIF scale0（blocking）| {m("integer_vif_scale0")} | <0.70 表示有方塊感/色帶，建議降低 CRF |
| VIF scale3（細部紋理）| {m("integer_vif_scale3")} | <0.85 表示紋理損失 |
| Motion2（動態量） | {m("integer_motion2")} | >4 表示高動態，>8 表示極高動態 |

**請根據以上數值，在原本的建議基礎上進行調整，使 VMAF 分數達到 80 以上。**
調整優先順序：
1. VIF scale0 偏低 → 降低 CRF（每次 2-3）
2. ADM2 偏低 → 改用 slow 或 slower preset
3. 高動態（motion2 > 4）→ 同時降低 CRF 與改用 slower preset
4. 若各指標接近正常但 VMAF 仍低 → 可能是來源素材限制，降低 CRF 2 即可"""

    # 附加使用者自訂 prompt
    if extra_prompt:
        prompt += f"\n\n---\n## 使用者額外需求\n\n{extra_prompt}"

    return prompt


def _parse_ai_response(response: str) -> Dict[str, Any]:
    """
    解析 AI 響應並提取參數。

    成功路徑（純 JSON / ```json 圍欄 / ``` 圍欄 / 前後空白）與移植前行為一致。
    失敗路徑（JSON 語法錯誤、缺必要欄位、crf 超出 [18,28]、preset 不在白名單）
    不再靜默回退預設值，改為累加 `_fallback_count` 後 raise AIResponseParseError，
    由呼叫端決定如何處理（main.py 目前接住任何 Exception 並回報「AI 分析失敗」）。

    Args:
        response: AI 的回應文字

    Returns:
        參數字典

    Raises:
        AIResponseParseError: 解析或驗證失敗時。
    """
    global _fallback_count
    raw = response

    try:
        # 嘗試從回應中提取 JSON
        # 移除可能的 markdown 代碼塊標記
        response = response.strip()
        if response.startswith("```json"):
            response = response[7:]
        if response.startswith("```"):
            response = response[3:]
        if response.endswith("```"):
            response = response[:-3]

        response = response.strip()

        # 解析 JSON
        params = json.loads(response)

        # 驗證必要欄位
        required_fields = [
            "recommended_crf",
            "preset",
            "resolution",
            "estimated_size_reduction",
            "reasoning",
        ]

        for field in required_fields:
            if field not in params:
                raise ValueError(f"缺少必要欄位: {field}")

        # 程式端範圍驗證（弱模型防線；response_format 命中時本應已合規，這裡是保底）
        crf = params["recommended_crf"]
        if not isinstance(crf, int) or isinstance(crf, bool) or not (CRF_MIN <= crf <= CRF_MAX):
            raise ValueError(f"recommended_crf 超出範圍 [{CRF_MIN}, {CRF_MAX}]: {crf!r}")

        preset = params["preset"]
        if preset not in VALID_PRESETS:
            raise ValueError(f"preset 不在允許清單 {list(VALID_PRESETS)}: {preset!r}")

        return params

    except json.JSONDecodeError as e:
        _fallback_count += 1
        print(f"[WARN] 無法解析 AI 回應為合法 JSON，將拋出例外: {e}")
        raise AIResponseParseError(f"AI 回應不是合法 JSON: {e}", raw) from e
    except Exception as e:
        _fallback_count += 1
        print(f"[WARN] AI 回應解析/驗證失敗，將拋出例外: {e}")
        raise AIResponseParseError(f"AI 回應解析失敗: {e}", raw) from e
