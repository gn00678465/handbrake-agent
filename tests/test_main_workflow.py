"""main.py 雙目標迴圈決策與防護欄的單元測試。

涵蓋範圍：
  - select_best_candidate / _is_dual_qualified / _params_fingerprint：純函式，直接測。
  - _run_workflow 的防護欄（重複參數指紋 / 連續失敗斷路器）：mock
    VideoTranscoder.process_video 與 tools.video_info.get_video_info_ffprobe，
    驗證迴圈確實提前結束、不再多打一輪。

不測：實際 ffmpeg/VMAF 呼叫、AI 分析內容——那些屬於 evals/ 的端到端範圍。
"""

import argparse

import main
from main import _is_dual_qualified, _params_fingerprint, select_best_candidate

# ── select_best_candidate ────────────────────────────────────────────────────


class TestSelectBestCandidate:
    def test_empty_candidates_returns_none(self):
        assert select_best_candidate([], vmaf_target=85, size_target=30) == (None, None)

    def test_tier1_dual_qualified_wins_with_no_mark(self):
        candidates = [
            {"round": 1, "vmaf": 80, "compression_pct": 20},  # VMAF 不足
            {"round": 2, "vmaf": 90, "compression_pct": 45},  # 雙達標
            {"round": 3, "vmaf": 88, "compression_pct": 50},  # 也雙達標，但非第一個
        ]
        best, mark = select_best_candidate(candidates, vmaf_target=85, size_target=30)
        assert best["round"] == 2
        assert mark is None

    def test_tier2_vmaf_qualified_picks_highest_compression(self):
        """無雙達標時，VMAF 合格者中選壓縮率最高者，標記「壓縮未達標」。"""
        candidates = [
            {"round": 1, "vmaf": 90, "compression_pct": 10},
            {"round": 2, "vmaf": 87, "compression_pct": 25},  # VMAF 合格且壓縮率最高
            {"round": 3, "vmaf": 70, "compression_pct": 60},  # 壓縮率更高但 VMAF 不合格
        ]
        best, mark = select_best_candidate(candidates, vmaf_target=85, size_target=30)
        assert best["round"] == 2
        assert mark == "壓縮未達標"

    def test_tier3_no_vmaf_qualified_picks_highest_vmaf(self):
        """全部 VMAF 不合格時選 VMAF 最高者，標記「品質未達標」。"""
        candidates = [
            {"round": 1, "vmaf": 70, "compression_pct": 60},
            {"round": 2, "vmaf": 75, "compression_pct": 10},  # VMAF 最高
        ]
        best, mark = select_best_candidate(candidates, vmaf_target=85, size_target=30)
        assert best["round"] == 2
        assert mark == "品質未達標"

    def test_single_candidate_dual_qualified(self):
        candidates = [{"round": 1, "vmaf": 86, "compression_pct": 31}]
        best, mark = select_best_candidate(candidates, vmaf_target=85, size_target=30)
        assert best["round"] == 1
        assert mark is None


# ── _is_dual_qualified ───────────────────────────────────────────────────────


class TestIsDualQualified:
    def test_both_meet_target_true(self):
        assert _is_dual_qualified(85, 30, vmaf_target=85, size_target=30) is True

    def test_vmaf_short_false(self):
        assert _is_dual_qualified(84.9, 50, vmaf_target=85, size_target=30) is False

    def test_compression_short_false(self):
        assert _is_dual_qualified(95, 29.9, vmaf_target=85, size_target=30) is False

    def test_neither_meets_false(self):
        assert _is_dual_qualified(50, 5, vmaf_target=85, size_target=30) is False


# ── _params_fingerprint ──────────────────────────────────────────────────────


class TestParamsFingerprint:
    def test_same_values_same_fingerprint(self):
        p1 = {"recommended_crf": 23, "preset": "medium", "resolution": "1920x1080", "reasoning": "a"}
        p2 = {"recommended_crf": 23, "preset": "medium", "resolution": "1920x1080", "reasoning": "b"}
        assert _params_fingerprint(p1) == _params_fingerprint(p2)

    def test_different_crf_different_fingerprint(self):
        p1 = {"recommended_crf": 23, "preset": "medium", "resolution": "1920x1080"}
        p2 = {"recommended_crf": 21, "preset": "medium", "resolution": "1920x1080"}
        assert _params_fingerprint(p1) != _params_fingerprint(p2)

    def test_missing_keys_do_not_raise(self):
        assert _params_fingerprint({}) == (None, None, None)


# ── _run_workflow 防護欄（mock process_video / ffprobe） ─────────────────────


def _write_file(path, content=b"x" * 1000):
    path.write_bytes(content)
    return str(path)


def _make_args(tmp_path, **overrides):
    input_path = tmp_path / "input.mp4"
    _write_file(input_path)
    ns = argparse.Namespace(
        input=str(input_path),
        ffmpeg=False,
        preview_duration=30,
        model="test-model",
        prompt=None,
        vmaf=None,
        api_base=None,
        auto_loop=5,  # 故意設得比防護欄應觸發的輪數大，證明是防護欄提前結束而非跑滿上限
        vmaf_target=85.0,
        size_target=30.0,
        min_vmaf_gain=5.0,
        params_file=None,
    )
    for k, v in overrides.items():
        setattr(ns, k, v)
    return ns


def _make_recording_process_video(responses):
    """回傳一個可設到 VideoTranscoder.process_video 的假方法，依呼叫順序回傳 responses。"""
    calls = []

    def fake(self, *args, **kwargs):
        idx = len(calls)
        calls.append(kwargs)
        return responses[idx] if idx < len(responses) else responses[-1]

    fake.calls = calls
    return fake


class TestRunWorkflowGuardrails:
    def test_duplicate_fingerprint_breaks_loop_early(self, tmp_path, monkeypatch):
        """模型連續兩輪建議同一組 (crf, preset, resolution) 時，Phase 1 應提前結束，
        不再打第 3 輪；隨後仍會進入 Phase 2（因為已有候選可選）。"""
        monkeypatch.setattr(main, "get_video_info_ffprobe", lambda path: {"duration": 10.0})

        params = {"recommended_crf": 23, "preset": "medium", "resolution": "1920x1080"}
        round1 = {
            "output_path": _write_file(tmp_path / "r1.mp4", b"y" * 500),
            "vmaf_json_path": None,
            "params_path": None,
            "params": dict(params),
            "quality_scores": {"vmaf": 60.0},
        }
        round2 = {
            "output_path": _write_file(tmp_path / "r2.mp4", b"y" * 500),
            "vmaf_json_path": None,
            "params_path": None,
            "params": dict(params),  # 指紋與 round1 相同
            "quality_scores": {"vmaf": 62.0},
        }
        phase2_result = {
            "output_path": str(tmp_path / "final.mp4"),
            "vmaf_json_path": None,
            "params_path": None,
            "params": dict(params),
            "quality_scores": {"vmaf": 90.0},
        }
        fake = _make_recording_process_video([round1, round2, phase2_result])
        monkeypatch.setattr(main.VideoTranscoder, "process_video", fake)

        args = _make_args(tmp_path)
        main._run_workflow(args)

        # 只應呼叫 3 次：Phase 1 兩輪（指紋相同即中止） + Phase 2 一次
        assert len(fake.calls) == 3

    def test_consecutive_ai_failures_abort_loop(self, tmp_path, monkeypatch):
        """process_video 連續兩次回 {}（AI 分析失敗）時，Phase 1 應中止，
        不再打第 3 輪；且因無任何候選，整個工作流程應中止（不進入 Phase 2）。"""
        monkeypatch.setattr(main, "get_video_info_ffprobe", lambda path: {"duration": 10.0})

        fake = _make_recording_process_video([{}, {}])
        monkeypatch.setattr(main.VideoTranscoder, "process_video", fake)

        args = _make_args(tmp_path)
        main._run_workflow(args)

        # 只應呼叫 2 次（斷路器在連續 2 次失敗後中止，不再打第 3 輪；也不會有 Phase 2）
        assert len(fake.calls) == 2

    def test_dual_qualified_round_stops_immediately(self, tmp_path, monkeypatch):
        """第一輪即雙達標時應立刻早退，不打第 2 輪 preview；仍會進入 Phase 2。"""
        monkeypatch.setattr(main, "get_video_info_ffprobe", lambda path: {"duration": 10.0})

        params = {"recommended_crf": 20, "preset": "slow", "resolution": "1920x1080"}
        round1 = {
            # 500 bytes / 10s vs 原始 1000 bytes / 10s → 壓縮率 50% ≥ size_target(30)
            "output_path": _write_file(tmp_path / "r1.mp4", b"y" * 500),
            "vmaf_json_path": None,
            "params_path": None,
            "params": dict(params),
            "quality_scores": {"vmaf": 90.0},  # ≥ vmaf_target(85)
        }
        phase2_result = {
            "output_path": str(tmp_path / "final.mp4"),
            "vmaf_json_path": None,
            "params_path": None,
            "params": dict(params),
            "quality_scores": {"vmaf": 90.0},
        }
        fake = _make_recording_process_video([round1, phase2_result])
        monkeypatch.setattr(main.VideoTranscoder, "process_video", fake)

        args = _make_args(tmp_path)
        main._run_workflow(args)

        # Phase 1 一輪即雙達標早退 + Phase 2 一次 = 2 次呼叫
        assert len(fake.calls) == 2
