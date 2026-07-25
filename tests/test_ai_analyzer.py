"""tools/ai_analyzer.py 的 characterization 測試

## S2 起的授權背景（重要，勿誤讀為測試漂移）

A0（provider swap：Copilot SDK → LiteLLM）階段，本檔案曾 byte-level 釘死
`_build_analysis_prompt` 與 `_parse_ai_response` 的行為，目的是證明搬家過程
prompt 組裝與回應解析邏輯「一字未改」。

S2（AI 層強化）是**刻意的行為變更**，由 `docs/plans/2026-07-25-agent-refactor-plan.md`
附錄 A/C、§1.2 缺陷 2、§2 約束 2/4 授權，不是未經授權的測試漂移：

1. `_build_analysis_prompt` 拆成 `build_system_prompt()`（恆定，無影片相關內容）
   與 `build_user_prompt()`（可變內容），供 provider prefix cache 命中。
2. `_parse_ai_response` 不再靜默回退 CRF 23 預設值——解析失敗（JSON 語法錯誤、
   缺必要欄位、crf/preset 超出範圍）一律 raise `AIResponseParseError`。
3. 新增程式端 crf∈[18,28] / preset 白名單驗證（弱模型防線）。
4. `analyze_video` 帶 `response_format` JSON Schema，provider 不支援時降級重試一次。

本檔案的 snapshot 對象因此換成新函式；expected 字串皆為實際呼叫
`build_system_prompt` / `build_user_prompt` / `_parse_ai_response` 後的真實輸出
（透過一次性腳本產生並貼入），characterization 的精神（照實貼、不憑空推測）不變。
"""

import litellm
import pytest

from tools.ai_analyzer import (
    ANALYSIS_RESPONSE_SCHEMA,
    CRF_MAX,
    CRF_MIN,
    VALID_PRESETS,
    AIResponseParseError,
    _parse_ai_response,
    analyze_video,
    build_system_prompt,
    build_user_prompt,
)

# ── fixtures（video_info 取自 test_copilot.py:75-95 的假資料，A0 沿用至今） ─────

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


# ── expected system prompt（實際輸出，逐行以 implicit concat 貼入以符合行寬） ───

SYSTEM_PROMPT = (
    "你是一個專業的影片轉碼參數優化專家。請分析使用者提供的影片資訊，並建議最佳的 H.265 轉碼參數。\n"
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


# ── expected user prompt 字串（實際輸出，逐行以 implicit concat 貼入以符合行寬） ──

USER_PROMPT_BASIC = (
    "影片資訊：\n"
    "- 解析度: 1920x1080\n"
    "- 編碼格式: h264\n"
    "- 幀率: 30.00 fps\n"
    "- 位元率: 4500 kbps\n"
    "- 像素格式: yuv420p\n"
    "- 檔案大小: 71.50 MB\n"
    "- 時長: 120.5 秒"
)

_VMAF_SECTION = (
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
    "4. 若各指標接近正常但 VMAF 仍低 → 可能是來源素材限制，降低 CRF 2 即可"
)

_VMAF_SECTION_MISSING_KEYS = (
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
    "4. 若各指標接近正常但 VMAF 仍低 → 可能是來源素材限制，降低 CRF 2 即可"
)

_EXTRA_SECTION = "\n\n---\n## 使用者額外需求\n\n請優先考慮檔案大小，CRF 可以稍微提高。"

USER_PROMPT_WITH_VMAF = USER_PROMPT_BASIC + _VMAF_SECTION
USER_PROMPT_WITH_EXTRA = USER_PROMPT_BASIC + _EXTRA_SECTION
USER_PROMPT_WITH_VMAF_AND_EXTRA = USER_PROMPT_BASIC + _VMAF_SECTION + _EXTRA_SECTION
USER_PROMPT_WITH_VMAF_MISSING_KEYS = USER_PROMPT_BASIC + _VMAF_SECTION_MISSING_KEYS


# ── build_system_prompt / build_user_prompt ───────────────────────────────────


class TestBuildSystemPrompt:
    def test_matches_snapshot(self):
        assert build_system_prompt() == SYSTEM_PROMPT

    def test_contains_no_video_specific_content(self):
        # 靜態前綴不得含任何影片相關內容（prefix cache 前提）：不應提到本測試 fixture
        # 中的具體數字（解析度、檔案大小等）。
        prompt = build_system_prompt()
        assert "1920x1080" not in prompt
        assert "71.50 MB" not in prompt

    def test_is_deterministic(self):
        assert build_system_prompt() == build_system_prompt()


class TestBuildUserPrompt:
    def test_basic_no_vmaf_no_extra(self):
        prompt = build_user_prompt(VIDEO_INFO, FILE_SIZE_MB)
        assert prompt == USER_PROMPT_BASIC

    def test_with_vmaf_data(self):
        prompt = build_user_prompt(VIDEO_INFO, FILE_SIZE_MB, vmaf_data=VMAF_DATA)
        assert prompt == USER_PROMPT_WITH_VMAF

    def test_with_extra_prompt(self):
        prompt = build_user_prompt(VIDEO_INFO, FILE_SIZE_MB, extra_prompt=EXTRA_PROMPT)
        assert prompt == USER_PROMPT_WITH_EXTRA

    def test_with_vmaf_and_extra_prompt(self):
        prompt = build_user_prompt(VIDEO_INFO, FILE_SIZE_MB, vmaf_data=VMAF_DATA, extra_prompt=EXTRA_PROMPT)
        assert prompt == USER_PROMPT_WITH_VMAF_AND_EXTRA

    def test_with_vmaf_missing_or_none_mean_falls_back_to_na(self):
        prompt = build_user_prompt(VIDEO_INFO, FILE_SIZE_MB, vmaf_data=VMAF_DATA_MISSING)
        assert prompt == USER_PROMPT_WITH_VMAF_MISSING_KEYS


# ── ANALYSIS_RESPONSE_SCHEMA ───────────────────────────────────────────────────


class TestAnalysisResponseSchema:
    def test_five_required_fields(self):
        assert set(ANALYSIS_RESPONSE_SCHEMA["required"]) == {
            "recommended_crf",
            "preset",
            "resolution",
            "estimated_size_reduction",
            "reasoning",
        }

    def test_additional_properties_false(self):
        assert ANALYSIS_RESPONSE_SCHEMA["additionalProperties"] is False

    def test_crf_is_integer_type_only(self):
        # 刻意不帶 minimum/maximum：OpenRouter 轉 Anthropic 對 integer 型別的
        # minimum/maximum 回 400（見 tools/ai_analyzer.py 註解）。範圍保護改由
        # `_parse_ai_response` 的程式端 crf ∈ [CRF_MIN, CRF_MAX] 驗證負責，
        # 見 TestParseAiResponseFailure 的 test_crf_out_of_range_raises 等案例。
        crf_schema = ANALYSIS_RESPONSE_SCHEMA["properties"]["recommended_crf"]
        assert crf_schema["type"] == "integer"
        assert "minimum" not in crf_schema
        assert "maximum" not in crf_schema
        assert CRF_MIN == 18
        assert CRF_MAX == 28

    def test_preset_is_nine_value_enum(self):
        preset_schema = ANALYSIS_RESPONSE_SCHEMA["properties"]["preset"]
        assert preset_schema["type"] == "string"
        assert set(preset_schema["enum"]) == set(VALID_PRESETS)
        assert len(preset_schema["enum"]) == 9

    def test_string_fields(self):
        for field in ("resolution", "estimated_size_reduction", "reasoning"):
            assert ANALYSIS_RESPONSE_SCHEMA["properties"][field]["type"] == "string"


# ── _parse_ai_response ───────────────────────────────────────────────────────────


FULL_PARAMS = {
    "recommended_crf": 22,
    "preset": "slow",
    "resolution": "keep",
    "estimated_size_reduction": "45%",
    "reasoning": "測試理由",
}


class TestParseAiResponseSuccess:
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

    def test_surrounding_whitespace_is_stripped(self):
        response = (
            '\n\n  {"recommended_crf": 22, "preset": "slow", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}  \n\n'
        )
        assert _parse_ai_response(response) == FULL_PARAMS


class TestParseAiResponseFailure:
    """S2 起失敗路徑一律 raise AIResponseParseError，不再靜默回退預設值。"""

    def test_not_json_at_all_raises(self, capsys):
        with pytest.raises(AIResponseParseError) as exc_info:
            _parse_ai_response("this is not json at all")
        assert "this is not json at all" in exc_info.value.raw_snippet
        out = capsys.readouterr().out
        assert "[WARN] 無法解析 AI 回應為合法 JSON" in out

    def test_missing_required_field_raises(self, capsys):
        # 缺 reasoning 欄位 → 通過 json.loads 但欄位檢查失敗 → ValueError → 第二個 except
        response = (
            '{"recommended_crf": 22, "preset": "slow", "resolution": "keep", ' '"estimated_size_reduction": "45%"}'
        )
        with pytest.raises(AIResponseParseError) as exc_info:
            _parse_ai_response(response)
        assert "缺少必要欄位: reasoning" in str(exc_info.value)
        out = capsys.readouterr().out
        assert "[WARN] AI 回應解析/驗證失敗" in out

    def test_crf_out_of_range_raises(self):
        response = (
            '{"recommended_crf": 35, "preset": "slow", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}'
        )
        with pytest.raises(AIResponseParseError) as exc_info:
            _parse_ai_response(response)
        assert "recommended_crf 超出範圍" in str(exc_info.value)

    def test_crf_below_range_raises(self):
        response = (
            '{"recommended_crf": 10, "preset": "slow", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}'
        )
        with pytest.raises(AIResponseParseError) as exc_info:
            _parse_ai_response(response)
        assert "recommended_crf 超出範圍" in str(exc_info.value)

    def test_preset_not_in_whitelist_raises(self):
        response = (
            '{"recommended_crf": 22, "preset": "turbo", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}'
        )
        with pytest.raises(AIResponseParseError) as exc_info:
            _parse_ai_response(response)
        assert "preset 不在允許清單" in str(exc_info.value)


# ── analyze_video：response_format 傳遞與自適應降級 ────────────────────────────


def _fake_response(content: str):
    class _Message:
        pass

    class _Choice:
        pass

    class _Response:
        pass

    message = _Message()
    message.content = content
    choice = _Choice()
    choice.message = message
    response = _Response()
    response.choices = [choice]
    return response


_VALID_CONTENT = (
    '{"recommended_crf": 22, "preset": "slow", "resolution": "keep", '
    '"estimated_size_reduction": "45%", "reasoning": "ok"}'
)


class TestAnalyzeVideoResponseFormat:
    def test_sends_system_and_user_messages_with_response_format(self, monkeypatch):
        captured = {}

        def fake_completion(**kwargs):
            captured.update(kwargs)
            return _fake_response(_VALID_CONTENT)

        monkeypatch.setattr("tools.ai_analyzer.litellm.completion", fake_completion)

        result = analyze_video(VIDEO_INFO, FILE_SIZE_MB, model="fake/model")

        assert result["recommended_crf"] == 22
        assert captured["messages"][0] == {"role": "system", "content": SYSTEM_PROMPT}
        assert captured["messages"][1] == {"role": "user", "content": USER_PROMPT_BASIC}
        assert captured["response_format"]["type"] == "json_schema"
        assert captured["response_format"]["json_schema"]["schema"] is ANALYSIS_RESPONSE_SCHEMA
        assert captured["response_format"]["json_schema"]["strict"] is True

    def test_falls_back_once_when_provider_rejects_response_format(self, monkeypatch, capsys):
        calls = []

        def fake_completion(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise litellm.UnsupportedParamsError(
                    message="response_format not supported", model="fake/model", llm_provider="fake"
                )
            return _fake_response(_VALID_CONTENT)

        monkeypatch.setattr("tools.ai_analyzer.litellm.completion", fake_completion)

        result = analyze_video(VIDEO_INFO, FILE_SIZE_MB, model="fake/model")

        assert result["recommended_crf"] == 22
        assert len(calls) == 2
        assert "response_format" in calls[0]
        assert "response_format" not in calls[1]
        out = capsys.readouterr().out
        assert "[WARN] provider 不支援 response_format，退回 prompt 約束" in out

    def test_bad_request_error_also_triggers_single_retry(self, monkeypatch):
        calls = []

        def fake_completion(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                raise litellm.BadRequestError(message="bad request", model="fake/model", llm_provider="fake")
            return _fake_response(_VALID_CONTENT)

        monkeypatch.setattr("tools.ai_analyzer.litellm.completion", fake_completion)

        result = analyze_video(VIDEO_INFO, FILE_SIZE_MB, model="fake/model")

        assert result["recommended_crf"] == 22
        assert len(calls) == 2

    def test_degradation_does_not_loop_if_second_call_also_fails(self, monkeypatch):
        # 降級只重試一次：第二次呼叫（不帶 response_format）若仍失敗，例外直接往外拋。
        def fake_completion(**kwargs):
            if "response_format" in kwargs:
                raise litellm.UnsupportedParamsError(
                    message="response_format not supported", model="fake/model", llm_provider="fake"
                )
            raise litellm.BadRequestError(message="still bad", model="fake/model", llm_provider="fake")

        monkeypatch.setattr("tools.ai_analyzer.litellm.completion", fake_completion)

        with pytest.raises(litellm.BadRequestError):
            analyze_video(VIDEO_INFO, FILE_SIZE_MB, model="fake/model")

    def test_falls_back_once_when_response_content_is_empty(self, monkeypatch, capsys):
        # LM Studio + reasoning 模型（例如 ornith）帶 response_format 時 content 恆為
        # 空字串（tokens 全進 reasoning 通道，finish_reason=stop）。第一次呼叫「成功」
        # 但內容為空，仍應觸發降級重試一次、且第二次不帶 response_format。
        calls = []

        def fake_completion(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return _fake_response("")
            return _fake_response(_VALID_CONTENT)

        monkeypatch.setattr("tools.ai_analyzer.litellm.completion", fake_completion)

        result = analyze_video(VIDEO_INFO, FILE_SIZE_MB, model="fake/model")

        assert result["recommended_crf"] == 22
        assert len(calls) == 2
        assert "response_format" in calls[0]
        assert "response_format" not in calls[1]
        out = capsys.readouterr().out
        assert "[WARN] provider 回應內容為空" in out
        assert "退回 prompt 約束" in out

    def test_whitespace_only_content_also_treated_as_empty(self, monkeypatch):
        calls = []

        def fake_completion(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return _fake_response("   \n\t  ")
            return _fake_response(_VALID_CONTENT)

        monkeypatch.setattr("tools.ai_analyzer.litellm.completion", fake_completion)

        result = analyze_video(VIDEO_INFO, FILE_SIZE_MB, model="fake/model")

        assert result["recommended_crf"] == 22
        assert len(calls) == 2

    def test_empty_response_degradation_does_not_loop_if_second_call_also_empty(self, monkeypatch):
        # 兩次都空 → 不會有第三次呼叫，空字串直接交給 _parse_ai_response 拋出。
        calls = []

        def fake_completion(**kwargs):
            calls.append(kwargs)
            return _fake_response("")

        monkeypatch.setattr("tools.ai_analyzer.litellm.completion", fake_completion)

        with pytest.raises(AIResponseParseError):
            analyze_video(VIDEO_INFO, FILE_SIZE_MB, model="fake/model")

        assert len(calls) == 2


# ── _fallback_count（計數語意改為「解析失敗次數」，evals 的 fallback 紀律沿用） ──


class TestFallbackCount:
    """測 `_fallback_count`：兩個失敗分支（JSONDecodeError / 其餘 Exception，含新增的
    crf/preset 範圍驗證）都會累加，成功解析不累加，reset_fallback_count() 可歸零。
    """

    def setup_method(self):
        from tools.ai_analyzer import reset_fallback_count

        reset_fallback_count()

    def test_reset_starts_at_zero(self):
        from tools.ai_analyzer import get_fallback_count

        assert get_fallback_count() == 0

    def test_not_json_increments_via_json_decode_error_branch(self):
        from tools.ai_analyzer import get_fallback_count

        with pytest.raises(AIResponseParseError):
            _parse_ai_response("this is not json at all")
        assert get_fallback_count() == 1

    def test_missing_field_increments_via_generic_exception_branch(self):
        from tools.ai_analyzer import get_fallback_count

        with pytest.raises(AIResponseParseError):
            _parse_ai_response("this is not json at all")  # 1st: JSONDecodeError 分支
        response = (
            '{"recommended_crf": 22, "preset": "slow", "resolution": "keep", ' '"estimated_size_reduction": "45%"}'
        )
        with pytest.raises(AIResponseParseError):
            _parse_ai_response(response)  # 2nd: 缺 reasoning → ValueError → Exception 分支
        assert get_fallback_count() == 2

    def test_crf_range_violation_increments(self):
        from tools.ai_analyzer import get_fallback_count

        response = (
            '{"recommended_crf": 99, "preset": "slow", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}'
        )
        with pytest.raises(AIResponseParseError):
            _parse_ai_response(response)
        assert get_fallback_count() == 1

    def test_successful_parse_does_not_increment(self):
        from tools.ai_analyzer import get_fallback_count

        _parse_ai_response(
            '{"recommended_crf": 22, "preset": "slow", "resolution": "keep", '
            '"estimated_size_reduction": "45%", "reasoning": "測試理由"}'
        )
        assert get_fallback_count() == 0

    def test_reset_zeroes_out_after_increments(self):
        from tools.ai_analyzer import get_fallback_count, reset_fallback_count

        with pytest.raises(AIResponseParseError):
            _parse_ai_response("this is not json at all")
        assert get_fallback_count() == 1
        reset_fallback_count()
        assert get_fallback_count() == 0
