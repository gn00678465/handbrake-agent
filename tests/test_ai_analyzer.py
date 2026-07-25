"""tools/ai_analyzer.py 的 characterization 測試

目的：在把傳輸層從 GitHub Copilot SDK 換成 LiteLLM（A0 移植）之前，把兩個
純函式 `_build_analysis_prompt` / `_parse_ai_response` 的現行行為 byte-level
釘死。移植後同一組測試必須原樣通過，藉此證明 prompt 組裝與回應解析邏輯
沒有被意外改動。

範圍界線：這裡只保「prompt 字串長什麼樣」與「解析行為長什麼樣」這兩件事，
不涉及 `analyze_video` / `_analyze_video_async` 的請求層語意（session 建立、
event handler、timeout 等）——那些會在 A0 移植時被直接替換掉，characterization
測試刻意不去釘死它們。

expected 字串皆為實際呼叫 `_build_analysis_prompt` / `_parse_ai_response` 後
的真實輸出（透過一次性腳本產生並貼入），不是推測出來的。
"""

from tools.ai_analyzer import _build_analysis_prompt, _parse_ai_response

# ── fixtures（video_info 取自 test_copilot.py:75-95 的假資料） ──────────────────

VIDEO_INFO = {
    "format": "mp4",
    "duration": 120.5,
    "bit_rate": 5000000,
    "size": 75000000,
    "video": {
        "codec": "h264",
        "width": 1920,
        "height": 1080,
        "fps": 30.0,
        "bit_rate": 4500000,
        "pix_fmt": "yuv420p",
    },
    "audio": {
        "codec": "aac",
        "sample_rate": 48000,
        "channels": 2,
        "bit_rate": 128000,
    },
}
FILE_SIZE_MB = 71.5

VMAF_DATA = {
    "vmaf": {"mean": 78.234567},
    "integer_adm2": {"mean": 0.876543},
    "integer_adm_scale2": {"mean": 0.843210},
    "integer_adm_scale3": {"mean": 0.851234},
    "integer_vif_scale0": {"mean": 0.654321},
    "integer_vif_scale3": {"mean": 0.832109},
    "integer_motion2": {"mean": 5.432109},
}

# 驗證 m() 的 fallback：integer_adm2 整個 key 缺席、integer_adm_scale2 有 key 但 mean 為 None
VMAF_DATA_MISSING = {
    "vmaf": {"mean": 78.234567},
    "integer_adm_scale2": {"mean": None},
    "integer_adm_scale3": {"mean": 0.851234},
    "integer_vif_scale0": {"mean": 0.654321},
    "integer_vif_scale3": {"mean": 0.832109},
    "integer_motion2": {"mean": 5.432109},
}

EXTRA_PROMPT = "請優先考慮檔案大小，CRF 可以稍微提高。"


# ── expected prompt 字串（實際輸出，逐行以 implicit concat 貼入以符合行寬） ──────

PROMPT_BASIC = (
    "你是一個專業的影片轉碼參數優化專家。請分析以下影片資訊，並建議最佳的 H.265 轉碼參數。\n"
    "\n"
    "影片資訊：\n"
    "- 解析度: 1920x1080\n"
    "- 編碼格式: h264\n"
    "- 幀率: 30.00 fps\n"
    "- 位元率: 4500 kbps\n"
    "- 像素格式: yuv420p\n"
    "- 檔案大小: 71.50 MB\n"
    "- 時長: 120.5 秒\n"
    "\n"
    "音訊：直接複製原始音軌，不重新編碼。\n"
    "\n"
    "請根據以下原則提供建議：\n"
    "1. **CRF 值**（18-28，越低品質越好但檔案越大）：\n"
    "   - 高清晰度內容（1080p+）建議 20-24\n"
    "   - 標清內容（720p-）建議 22-26\n"
    "   - 考慮原始位元率和品質\n"
    "\n"
    "2. **Preset**（速度與壓縮效率平衡）：\n"
    "   - ultrafast, superfast, veryfast, faster, fast, medium, slow, slower, veryslow\n"
    "   - 建議 medium 或 slow\n"
    "\n"
    "3. **解析度**：\n"
    "   - 如果原始解析度過高且位元率較低，建議降低解析度\n"
    "   - 4K → 1080p, 1080p → 720p（如果合適）\n"
    '   - 否則保持 "keep"\n'
    "\n"
    "4. **預估壓縮率**：\n"
    "   - H.265 通常可達到 30-50% 的壓縮率（不含音訊部分）\n"
    "\n"
    "請以 JSON 格式回覆，格式如下：\n"
    "```json\n"
    "{\n"
    '  "recommended_crf": 23,\n'
    '  "preset": "medium",\n'
    '  "resolution": "keep",\n'
    '  "estimated_size_reduction": "40%",\n'
    '  "reasoning": "簡短說明建議理由"\n'
    "}\n"
    "```\n"
    "\n"
    "只回傳 JSON，不要有其他文字。"
)

# 注意怪癖：有 vmaf_data 時，`.replace()` 把 vmaf_section（自帶開頭 \n\n）插在
# 「```\n\n只回傳...」的 \n\n 之後，導致 ``` 與 --- 之間變成連續 4 個換行（3 個空行）。
PROMPT_WITH_VMAF = (
    "你是一個專業的影片轉碼參數優化專家。請分析以下影片資訊，並建議最佳的 H.265 轉碼參數。\n"
    "\n"
    "影片資訊：\n"
    "- 解析度: 1920x1080\n"
    "- 編碼格式: h264\n"
    "- 幀率: 30.00 fps\n"
    "- 位元率: 4500 kbps\n"
    "- 像素格式: yuv420p\n"
    "- 檔案大小: 71.50 MB\n"
    "- 時長: 120.5 秒\n"
    "\n"
    "音訊：直接複製原始音軌，不重新編碼。\n"
    "\n"
    "請根據以下原則提供建議：\n"
    "1. **CRF 值**（18-28，越低品質越好但檔案越大）：\n"
    "   - 高清晰度內容（1080p+）建議 20-24\n"
    "   - 標清內容（720p-）建議 22-26\n"
    "   - 考慮原始位元率和品質\n"
    "\n"
    "2. **Preset**（速度與壓縮效率平衡）：\n"
    "   - ultrafast, superfast, veryfast, faster, fast, medium, slow, slower, veryslow\n"
    "   - 建議 medium 或 slow\n"
    "\n"
    "3. **解析度**：\n"
    "   - 如果原始解析度過高且位元率較低，建議降低解析度\n"
    "   - 4K → 1080p, 1080p → 720p（如果合適）\n"
    '   - 否則保持 "keep"\n'
    "\n"
    "4. **預估壓縮率**：\n"
    "   - H.265 通常可達到 30-50% 的壓縮率（不含音訊部分）\n"
    "\n"
    "請以 JSON 格式回覆，格式如下：\n"
    "```json\n"
    "{\n"
    '  "recommended_crf": 23,\n'
    '  "preset": "medium",\n'
    '  "resolution": "keep",\n'
    '  "estimated_size_reduction": "40%",\n'
    '  "reasoning": "簡短說明建議理由"\n'
    "}\n"
    "```\n"
    "\n"
    "\n"
    "\n"
    "---\n"
    "## 上次轉碼的 VMAF 品質反饋\n"
    "\n"
    "以下是上次轉碼後 libvmaf 測量的 pooled_metrics（平均值），請依據這些數值調整參數：\n"
    "\n"
    "| 指標 | 數值 | 意義 |\n"
    "|------|------|------|\n"
    "| VMAF 總分 | 78.2346 | 0-100，越高越好，<70 表示需要調整 |\n"
    "| ADM2（邊緣保留） | 0.8765 | <0.88 表示邊緣模糊，建議 slower preset |\n"
    "| ADM scale2（中細節）| 0.8432 | <0.85 表示中等細節損失 |\n"
    "| ADM scale3（細部細節）| 0.8512 | <0.85 表示精細細節損失 |\n"
    "| VIF scale0（blocking）| 0.6543 | <0.70 表示有方塊感/色帶，建議降低 CRF |\n"
    "| VIF scale3（細部紋理）| 0.8321 | <0.85 表示紋理損失 |\n"
    "| Motion2（動態量） | 5.4321 | >4 表示高動態，>8 表示極高動態 |\n"
    "\n"
    "**請根據以上數值，在原本的建議基礎上進行調整，使 VMAF 分數達到 80 以上。**\n"
    "調整優先順序：\n"
    "1. VIF scale0 偏低 → 降低 CRF（每次 2-3）\n"
    "2. ADM2 偏低 → 改用 slow 或 slower preset\n"
    "3. 高動態（motion2 > 4）→ 同時降低 CRF 與改用 slower preset\n"
    "4. 若各指標接近正常但 VMAF 仍低 → 可能是來源素材限制，降低 CRF 2 即可\n"
    "\n"
    "只回傳 JSON，不要有其他文字。"
)

PROMPT_WITH_EXTRA = (
    "你是一個專業的影片轉碼參數優化專家。請分析以下影片資訊，並建議最佳的 H.265 轉碼參數。\n"
    "\n"
    "影片資訊：\n"
    "- 解析度: 1920x1080\n"
    "- 編碼格式: h264\n"
    "- 幀率: 30.00 fps\n"
    "- 位元率: 4500 kbps\n"
    "- 像素格式: yuv420p\n"
    "- 檔案大小: 71.50 MB\n"
    "- 時長: 120.5 秒\n"
    "\n"
    "音訊：直接複製原始音軌，不重新編碼。\n"
    "\n"
    "請根據以下原則提供建議：\n"
    "1. **CRF 值**（18-28，越低品質越好但檔案越大）：\n"
    "   - 高清晰度內容（1080p+）建議 20-24\n"
    "   - 標清內容（720p-）建議 22-26\n"
    "   - 考慮原始位元率和品質\n"
    "\n"
    "2. **Preset**（速度與壓縮效率平衡）：\n"
    "   - ultrafast, superfast, veryfast, faster, fast, medium, slow, slower, veryslow\n"
    "   - 建議 medium 或 slow\n"
    "\n"
    "3. **解析度**：\n"
    "   - 如果原始解析度過高且位元率較低，建議降低解析度\n"
    "   - 4K → 1080p, 1080p → 720p（如果合適）\n"
    '   - 否則保持 "keep"\n'
    "\n"
    "4. **預估壓縮率**：\n"
    "   - H.265 通常可達到 30-50% 的壓縮率（不含音訊部分）\n"
    "\n"
    "請以 JSON 格式回覆，格式如下：\n"
    "```json\n"
    "{\n"
    '  "recommended_crf": 23,\n'
    '  "preset": "medium",\n'
    '  "resolution": "keep",\n'
    '  "estimated_size_reduction": "40%",\n'
    '  "reasoning": "簡短說明建議理由"\n'
    "}\n"
    "```\n"
    "\n"
    "只回傳 JSON，不要有其他文字。\n"
    "\n"
    "---\n"
    "## 使用者額外需求\n"
    "\n"
    "請優先考慮檔案大小，CRF 可以稍微提高。"
)

PROMPT_WITH_VMAF_AND_EXTRA = (
    "你是一個專業的影片轉碼參數優化專家。請分析以下影片資訊，並建議最佳的 H.265 轉碼參數。\n"
    "\n"
    "影片資訊：\n"
    "- 解析度: 1920x1080\n"
    "- 編碼格式: h264\n"
    "- 幀率: 30.00 fps\n"
    "- 位元率: 4500 kbps\n"
    "- 像素格式: yuv420p\n"
    "- 檔案大小: 71.50 MB\n"
    "- 時長: 120.5 秒\n"
    "\n"
    "音訊：直接複製原始音軌，不重新編碼。\n"
    "\n"
    "請根據以下原則提供建議：\n"
    "1. **CRF 值**（18-28，越低品質越好但檔案越大）：\n"
    "   - 高清晰度內容（1080p+）建議 20-24\n"
    "   - 標清內容（720p-）建議 22-26\n"
    "   - 考慮原始位元率和品質\n"
    "\n"
    "2. **Preset**（速度與壓縮效率平衡）：\n"
    "   - ultrafast, superfast, veryfast, faster, fast, medium, slow, slower, veryslow\n"
    "   - 建議 medium 或 slow\n"
    "\n"
    "3. **解析度**：\n"
    "   - 如果原始解析度過高且位元率較低，建議降低解析度\n"
    "   - 4K → 1080p, 1080p → 720p（如果合適）\n"
    '   - 否則保持 "keep"\n'
    "\n"
    "4. **預估壓縮率**：\n"
    "   - H.265 通常可達到 30-50% 的壓縮率（不含音訊部分）\n"
    "\n"
    "請以 JSON 格式回覆，格式如下：\n"
    "```json\n"
    "{\n"
    '  "recommended_crf": 23,\n'
    '  "preset": "medium",\n'
    '  "resolution": "keep",\n'
    '  "estimated_size_reduction": "40%",\n'
    '  "reasoning": "簡短說明建議理由"\n'
    "}\n"
    "```\n"
    "\n"
    "\n"
    "\n"
    "---\n"
    "## 上次轉碼的 VMAF 品質反饋\n"
    "\n"
    "以下是上次轉碼後 libvmaf 測量的 pooled_metrics（平均值），請依據這些數值調整參數：\n"
    "\n"
    "| 指標 | 數值 | 意義 |\n"
    "|------|------|------|\n"
    "| VMAF 總分 | 78.2346 | 0-100，越高越好，<70 表示需要調整 |\n"
    "| ADM2（邊緣保留） | 0.8765 | <0.88 表示邊緣模糊，建議 slower preset |\n"
    "| ADM scale2（中細節）| 0.8432 | <0.85 表示中等細節損失 |\n"
    "| ADM scale3（細部細節）| 0.8512 | <0.85 表示精細細節損失 |\n"
    "| VIF scale0（blocking）| 0.6543 | <0.70 表示有方塊感/色帶，建議降低 CRF |\n"
    "| VIF scale3（細部紋理）| 0.8321 | <0.85 表示紋理損失 |\n"
    "| Motion2（動態量） | 5.4321 | >4 表示高動態，>8 表示極高動態 |\n"
    "\n"
    "**請根據以上數值，在原本的建議基礎上進行調整，使 VMAF 分數達到 80 以上。**\n"
    "調整優先順序：\n"
    "1. VIF scale0 偏低 → 降低 CRF（每次 2-3）\n"
    "2. ADM2 偏低 → 改用 slow 或 slower preset\n"
    "3. 高動態（motion2 > 4）→ 同時降低 CRF 與改用 slower preset\n"
    "4. 若各指標接近正常但 VMAF 仍低 → 可能是來源素材限制，降低 CRF 2 即可\n"
    "\n"
    "只回傳 JSON，不要有其他文字。\n"
    "\n"
    "---\n"
    "## 使用者額外需求\n"
    "\n"
    "請優先考慮檔案大小，CRF 可以稍微提高。"
)

# 驗證 m() 缺 key（integer_adm2）與 mean=None（integer_adm_scale2）皆 fallback 成 "N/A"
PROMPT_WITH_VMAF_MISSING_KEYS = (
    "你是一個專業的影片轉碼參數優化專家。請分析以下影片資訊，並建議最佳的 H.265 轉碼參數。\n"
    "\n"
    "影片資訊：\n"
    "- 解析度: 1920x1080\n"
    "- 編碼格式: h264\n"
    "- 幀率: 30.00 fps\n"
    "- 位元率: 4500 kbps\n"
    "- 像素格式: yuv420p\n"
    "- 檔案大小: 71.50 MB\n"
    "- 時長: 120.5 秒\n"
    "\n"
    "音訊：直接複製原始音軌，不重新編碼。\n"
    "\n"
    "請根據以下原則提供建議：\n"
    "1. **CRF 值**（18-28，越低品質越好但檔案越大）：\n"
    "   - 高清晰度內容（1080p+）建議 20-24\n"
    "   - 標清內容（720p-）建議 22-26\n"
    "   - 考慮原始位元率和品質\n"
    "\n"
    "2. **Preset**（速度與壓縮效率平衡）：\n"
    "   - ultrafast, superfast, veryfast, faster, fast, medium, slow, slower, veryslow\n"
    "   - 建議 medium 或 slow\n"
    "\n"
    "3. **解析度**：\n"
    "   - 如果原始解析度過高且位元率較低，建議降低解析度\n"
    "   - 4K → 1080p, 1080p → 720p（如果合適）\n"
    '   - 否則保持 "keep"\n'
    "\n"
    "4. **預估壓縮率**：\n"
    "   - H.265 通常可達到 30-50% 的壓縮率（不含音訊部分）\n"
    "\n"
    "請以 JSON 格式回覆，格式如下：\n"
    "```json\n"
    "{\n"
    '  "recommended_crf": 23,\n'
    '  "preset": "medium",\n'
    '  "resolution": "keep",\n'
    '  "estimated_size_reduction": "40%",\n'
    '  "reasoning": "簡短說明建議理由"\n'
    "}\n"
    "```\n"
    "\n"
    "\n"
    "\n"
    "---\n"
    "## 上次轉碼的 VMAF 品質反饋\n"
    "\n"
    "以下是上次轉碼後 libvmaf 測量的 pooled_metrics（平均值），請依據這些數值調整參數：\n"
    "\n"
    "| 指標 | 數值 | 意義 |\n"
    "|------|------|------|\n"
    "| VMAF 總分 | 78.2346 | 0-100，越高越好，<70 表示需要調整 |\n"
    "| ADM2（邊緣保留） | N/A | <0.88 表示邊緣模糊，建議 slower preset |\n"
    "| ADM scale2（中細節）| N/A | <0.85 表示中等細節損失 |\n"
    "| ADM scale3（細部細節）| 0.8512 | <0.85 表示精細細節損失 |\n"
    "| VIF scale0（blocking）| 0.6543 | <0.70 表示有方塊感/色帶，建議降低 CRF |\n"
    "| VIF scale3（細部紋理）| 0.8321 | <0.85 表示紋理損失 |\n"
    "| Motion2（動態量） | 5.4321 | >4 表示高動態，>8 表示極高動態 |\n"
    "\n"
    "**請根據以上數值，在原本的建議基礎上進行調整，使 VMAF 分數達到 80 以上。**\n"
    "調整優先順序：\n"
    "1. VIF scale0 偏低 → 降低 CRF（每次 2-3）\n"
    "2. ADM2 偏低 → 改用 slow 或 slower preset\n"
    "3. 高動態（motion2 > 4）→ 同時降低 CRF 與改用 slower preset\n"
    "4. 若各指標接近正常但 VMAF 仍低 → 可能是來源素材限制，降低 CRF 2 即可\n"
    "\n"
    "只回傳 JSON，不要有其他文字。"
)


# ── _build_analysis_prompt ──────────────────────────────────────────────────────


class TestBuildAnalysisPrompt:
    def test_basic_no_vmaf_no_extra(self):
        prompt = _build_analysis_prompt(VIDEO_INFO, FILE_SIZE_MB)
        assert prompt == PROMPT_BASIC

    def test_with_vmaf_data(self):
        prompt = _build_analysis_prompt(VIDEO_INFO, FILE_SIZE_MB, vmaf_data=VMAF_DATA)
        assert prompt == PROMPT_WITH_VMAF

    def test_with_extra_prompt(self):
        prompt = _build_analysis_prompt(VIDEO_INFO, FILE_SIZE_MB, extra_prompt=EXTRA_PROMPT)
        assert prompt == PROMPT_WITH_EXTRA

    def test_with_vmaf_and_extra_prompt(self):
        prompt = _build_analysis_prompt(VIDEO_INFO, FILE_SIZE_MB, vmaf_data=VMAF_DATA, extra_prompt=EXTRA_PROMPT)
        assert prompt == PROMPT_WITH_VMAF_AND_EXTRA

    def test_with_vmaf_missing_or_none_mean_falls_back_to_na(self):
        prompt = _build_analysis_prompt(VIDEO_INFO, FILE_SIZE_MB, vmaf_data=VMAF_DATA_MISSING)
        assert prompt == PROMPT_WITH_VMAF_MISSING_KEYS


# ── _parse_ai_response ───────────────────────────────────────────────────────────


FULL_PARAMS = {
    "recommended_crf": 22,
    "preset": "slow",
    "resolution": "keep",
    "estimated_size_reduction": "45%",
    "reasoning": "測試理由",
}

FALLBACK_MISSING_FIELD = {
    "recommended_crf": 23,
    "preset": "medium",
    "resolution": "keep",
    "estimated_size_reduction": "40%",
    "reasoning": "參數解析失敗，使用預設安全參數",
}

FALLBACK_NOT_JSON = {
    "recommended_crf": 23,
    "preset": "medium",
    "resolution": "keep",
    "estimated_size_reduction": "40%",
    "reasoning": "AI 分析失敗，使用預設安全參數",
}


class TestParseAiResponse:
    def test_plain_json(self):
        response = (
            '{"recommended_crf": 22, "preset": "slow", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}'
        )
        assert _parse_ai_response(response) == FULL_PARAMS

    def test_json_code_fence_with_json_marker(self):
        response = (
            "```json\n"
            '{"recommended_crf": 22, "preset": "slow", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}\n'
            "```"
        )
        assert _parse_ai_response(response) == FULL_PARAMS

    def test_code_fence_without_json_marker(self):
        response = (
            "```\n"
            '{"recommended_crf": 22, "preset": "slow", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}\n'
            "```"
        )
        assert _parse_ai_response(response) == FULL_PARAMS

    def test_missing_required_field_falls_back_with_parse_failure_reasoning(self, capsys):
        # 缺 reasoning 欄位 → 通過 json.loads 但欄位檢查失敗 → ValueError → 第二個 except
        response = (
            '{"recommended_crf": 22, "preset": "slow", "resolution": "keep", ' '"estimated_size_reduction": "45%"}'
        )
        result = _parse_ai_response(response)
        assert result == FALLBACK_MISSING_FIELD
        out = capsys.readouterr().out
        assert "[WARN] 解析錯誤，使用預設參數" in out
        assert "缺少必要欄位: reasoning" in out

    def test_not_json_at_all_falls_back_with_ai_failure_reasoning(self, capsys):
        result = _parse_ai_response("this is not json at all")
        assert result == FALLBACK_NOT_JSON
        out = capsys.readouterr().out
        assert "[WARN] 無法解析 AI 回應，使用預設參數" in out

    def test_surrounding_whitespace_is_stripped(self):
        response = (
            '\n\n  {"recommended_crf": 22, "preset": "slow", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}  \n\n'
        )
        assert _parse_ai_response(response) == FULL_PARAMS


# ── _fallback_count（A0 新增的計數器；非 characterization，測的是模組狀態） ─────


class TestFallbackCount:
    """測 A0 新增的 fallback 計數器，不屬於 characterization 範圍。

    驗證兩個 except 分支（JSONDecodeError / 其餘 Exception）都會累加，
    成功解析不累加，reset_fallback_count() 可歸零。
    """

    def setup_method(self):
        from tools.ai_analyzer import reset_fallback_count

        reset_fallback_count()

    def test_reset_starts_at_zero(self):
        from tools.ai_analyzer import get_fallback_count

        assert get_fallback_count() == 0

    def test_not_json_increments_via_json_decode_error_branch(self):
        from tools.ai_analyzer import get_fallback_count

        _parse_ai_response("this is not json at all")
        assert get_fallback_count() == 1

    def test_missing_field_increments_via_generic_exception_branch(self):
        from tools.ai_analyzer import get_fallback_count

        _parse_ai_response("this is not json at all")  # 1st: JSONDecodeError 分支
        response = (
            '{"recommended_crf": 22, "preset": "slow", "resolution": "keep", ' '"estimated_size_reduction": "45%"}'
        )
        _parse_ai_response(response)  # 2nd: 缺 reasoning → ValueError → Exception 分支
        assert get_fallback_count() == 2

    def test_successful_parse_does_not_increment(self):
        from tools.ai_analyzer import get_fallback_count

        _parse_ai_response(
            '{"recommended_crf": 22, "preset": "slow", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}'
        )
        assert get_fallback_count() == 0

    def test_reset_zeroes_out_after_increments(self):
        from tools.ai_analyzer import get_fallback_count, reset_fallback_count

        _parse_ai_response("this is not json at all")
        assert get_fallback_count() == 1
        reset_fallback_count()
        assert get_fallback_count() == 0
