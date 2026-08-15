"""tools/transcoder.py:preview_segment_plan 與 tools/quality.py 對齊測試

背景：tools/transcoder.py 的 multi_segment 分段（10%/50%/80% 起點，每段
duration_limit / 3 秒，片尾不足時截短）與 tools/quality.py 的 calculate_vmaf
（is_preview=True 時對 reference 做同樣的分段以便與 distorted 對齊）過去是兩份
各自獨立算出來的邏輯，片長不足 duration_limit * 5/3 秒時最後一段被 EOF 截短，
兩邊算出的切點不一致，VMAF 分數從第一段結尾起全面漂移（見 handoff 說明，實測
對齊時 98、錯位的短片 31-66）。

修復方式：兩邊改共用同一個純函式 preview_segment_plan()。本檔案測試：
1. preview_segment_plan() 本身在長片/截短/極短片/邊界情況下的行為。
2. transcoder.py 與 quality.py 確實是同一個函式物件（不是兩份雷同但獨立的複製），
   防止未來重構時再度各自漂移。
3. calculate_vmaf(is_preview=True) 實際組出的 ffmpeg 參照端分段（-ss/-t）與
   preview_segment_plan() 的輸出一致。
"""

import re

import pytest

import tools.quality as quality
from tools.transcoder import preview_segment_plan


class TestPreviewSegmentPlan:
    def test_long_video_three_equal_segments(self):
        """103.09s 影片、60s 上限 → 三段各 20s（片尾夠長，不截短）"""
        total, limit = 103.09, 60.0
        plan = preview_segment_plan(total, limit)

        assert len(plan) == 3
        expected_starts = [total * 0.1, total * 0.5, total * 0.8]
        for (start, dur), expected_start in zip(plan, expected_starts):
            assert start == pytest.approx(expected_start)
            assert dur == pytest.approx(20.0)

    def test_short_video_tail_segment_truncated(self):
        """52.2s 影片、60s 上限 → 第三段被片尾截短為 10.44s"""
        total, limit = 52.2, 60.0
        plan = preview_segment_plan(total, limit)

        assert len(plan) == 3
        assert plan[0] == pytest.approx((5.22, 20.0))
        assert plan[1] == pytest.approx((26.1, 20.0))
        assert plan[2] == pytest.approx((41.76, 10.44))

    def test_very_short_video_all_segments_truncated(self):
        """10s 影片、60s 上限 → 三段皆被截短：[1,9], [5,5], [8,2]"""
        total, limit = 10.0, 60.0
        plan = preview_segment_plan(total, limit)

        assert len(plan) == 3
        assert plan[0] == pytest.approx((1.0, 9.0))
        assert plan[1] == pytest.approx((5.0, 5.0))
        assert plan[2] == pytest.approx((8.0, 2.0))

    def test_zero_duration_all_segments_skipped(self):
        """total_duration = 0 時，起點恆等於總長（皆為 0），三段全部略去"""
        plan = preview_segment_plan(0.0, 60.0)
        assert plan == []

    def test_negative_duration_all_segments_skipped(self):
        """total_duration < 0（不合法輸入）時，每段起點都落在片尾之後，全部略去而非回傳負值"""
        plan = preview_segment_plan(-5.0, 60.0)
        assert plan == []

    def test_all_starts_strictly_before_total_for_positive_duration(self):
        """正常正值片長下，10%/50%/80% 起點恆小於總長，三段皆不會被略去（frac < 1 的必然結果）"""
        plan = preview_segment_plan(1e-6, 60.0)
        assert len(plan) == 3
        for start, dur in plan:
            assert dur > 0


class TestSharedPlanSource:
    def test_transcoder_and_quality_use_identical_function(self):
        """quality.py 沒有自己重新實作分段邏輯，而是直接 import transcoder.py 的同一份函式。"""
        assert quality.preview_segment_plan is preview_segment_plan


class TestCalculateVmafPreviewAlignment:
    def _run_and_capture_cmd(self, monkeypatch, ref_total: float, distorted_dur: float, preview_duration: float):
        """呼叫 calculate_vmaf(is_preview=True) 並攔截實際會執行的 ffmpeg cmd。

        不真的跑 ffmpeg：讓 subprocess.Popen 直接丟出例外中止，由呼叫端的
        pytest.raises(RuntimeError) 接住（calculate_vmaf 會把任何例外包成 RuntimeError）。
        """
        durations = iter([distorted_dur, ref_total])
        monkeypatch.setattr(quality, "_get_duration", lambda path: next(durations))

        captured = {}

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            raise RuntimeError("intentional stop before real ffmpeg call")

        monkeypatch.setattr(quality.subprocess, "Popen", fake_popen)

        with pytest.raises(RuntimeError):
            quality.calculate_vmaf(
                "ref.mp4",
                "distorted.mp4",
                is_preview=True,
                preview_duration=preview_duration,
            )

        return captured["cmd"]

    def test_reference_segments_match_preview_segment_plan(self, monkeypatch):
        ref_total, distorted_dur, preview_duration = 52.2, 30.44, 60.0
        cmd = self._run_and_capture_cmd(monkeypatch, ref_total, distorted_dur, preview_duration)

        expected_plan = preview_segment_plan(ref_total, preview_duration)

        # cmd 結構：["ffmpeg", "-i", distorted, ("-ss", start, "-t", dur, "-i", ref) * n, ...]
        ss_values = [float(cmd[i + 1]) for i, tok in enumerate(cmd) if tok == "-ss"]
        t_values = [float(cmd[i + 1]) for i, tok in enumerate(cmd) if tok == "-t"]

        assert len(ss_values) == len(expected_plan)
        for (start, dur), got_start, got_dur in zip(expected_plan, ss_values, t_values):
            assert got_start == pytest.approx(start)
            assert got_dur == pytest.approx(dur)

    def test_filter_complex_concat_count_matches_plan_length(self, monkeypatch):
        ref_total, distorted_dur, preview_duration = 10.0, 8.0, 60.0
        cmd = self._run_and_capture_cmd(monkeypatch, ref_total, distorted_dur, preview_duration)

        expected_plan = preview_segment_plan(ref_total, preview_duration)
        filter_complex = cmd[cmd.index("-filter_complex") + 1]

        m = re.search(r"concat=n=(\d+):v=1:a=0\[refv\]", filter_complex)
        assert m is not None
        assert int(m.group(1)) == len(expected_plan)

    def test_missing_preview_duration_raises(self):
        with pytest.raises(ValueError):
            quality.calculate_vmaf("ref.mp4", "distorted.mp4", is_preview=True)
