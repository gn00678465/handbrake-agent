"""evals/run_baseline.py 的單元測試

範圍：純邏輯（golden set schema 驗證、下載決策的判斷函式、壓縮率/檔名/聚合計算、
summary 表格生成）。不測網路下載與實際轉碼——那些屬於 evals/README.md 描述的
手動/端到端驗收範圍。
"""

import hashlib
import json
from datetime import datetime

import pytest
import yaml

from evals.run_baseline import (
    build_aggregate,
    build_pass_k_stats,
    build_result_document,
    fetch_videos,
    load_golden_set,
    regenerate_summary,
    render_summary_md,
    sanitize_model_for_filename,
    sha256_file,
    validate_golden_set,
    verify_local_file,
    video_local_path,
)
from tools.quality import compute_compression_pct

# ── fixtures ────────────────────────────────────────────────────────────────

VALID_ENTRY = {
    "id": "animation-sample",
    "url": "https://example.com/videos/animation-sample.mp4",
    "sha256": "a" * 64,
    "size_bytes": 1000,
    "duration_s": 60.0,
    "resolution": "1920x1080",
    "codec": "h264",
    "bit_rate_kbps": 1000,
    "category": "動畫",
    "licence": "CC-BY 3.0",
    "notes": "測試用",
}


def make_entry(**overrides):
    entry = dict(VALID_ENTRY)
    entry.update(overrides)
    return entry


def make_full_set():
    """涵蓋全部五類的最小合法 golden set。"""
    categories = ["動畫", "實拍", "高動態", "低位元率", "已壓過"]
    return [make_entry(id=f"video-{i}", category=c) for i, c in enumerate(categories)]


# ── validate_golden_set ───────────────────────────────────────────────────


class TestValidateGoldenSet:
    def test_valid_full_set_passes(self):
        validate_golden_set(make_full_set())  # 不拋例外即通過

    def test_not_a_list_raises(self):
        with pytest.raises(ValueError, match="非空清單"):
            validate_golden_set({"id": "x"})

    def test_empty_list_raises(self):
        with pytest.raises(ValueError, match="非空清單"):
            validate_golden_set([])

    def test_entry_not_mapping_raises(self):
        with pytest.raises(ValueError, match="必須是 mapping"):
            validate_golden_set(["not-a-dict"])

    def test_missing_field_raises(self):
        entry = make_entry()
        del entry["sha256"]
        with pytest.raises(ValueError, match="缺少必要欄位 'sha256'"):
            validate_golden_set([entry])

    def test_wrong_type_raises(self):
        entry = make_entry(size_bytes="not-an-int")
        with pytest.raises(ValueError, match="型別錯誤"):
            validate_golden_set([entry])

    def test_bool_rejected_for_int_field(self):
        # isinstance(True, int) 在 Python 中為 True，需明確排除避免 size_bytes: true 之類誤判通過
        entry = make_entry(size_bytes=True)
        with pytest.raises(ValueError, match="型別錯誤"):
            validate_golden_set([entry])

    def test_duplicate_id_raises(self):
        entries = [make_entry(id="dup", category="動畫"), make_entry(id="dup", category="實拍")]
        with pytest.raises(ValueError, match="重複"):
            validate_golden_set(entries)

    def test_short_sha256_raises(self):
        entry = make_entry(sha256="abc123")
        with pytest.raises(ValueError, match="sha256 長度應為 64"):
            validate_golden_set([entry])

    def test_unknown_category_raises(self):
        entry = make_entry(category="不存在的類別")
        with pytest.raises(ValueError, match="不在允許清單"):
            validate_golden_set([entry])

    def test_missing_category_coverage_raises(self):
        # 只給一類，缺少其餘四類
        with pytest.raises(ValueError, match="缺少類別"):
            validate_golden_set([make_entry(category="動畫")])


# ── load_golden_set ───────────────────────────────────────────────────────


class TestLoadGoldenSet:
    def test_file_not_found_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_golden_set(tmp_path / "missing.yaml")

    def test_invalid_yaml_raises_value_error(self, tmp_path):
        p = tmp_path / "bad.yaml"
        p.write_text("key: [unclosed", encoding="utf-8")
        with pytest.raises(ValueError, match="YAML 解析失敗"):
            load_golden_set(p)

    def test_valid_file_loads_and_validates(self, tmp_path):
        p = tmp_path / "golden_set.yaml"
        p.write_text(yaml.safe_dump(make_full_set(), allow_unicode=True), encoding="utf-8")
        entries = load_golden_set(p)
        assert len(entries) == 5

    def test_invalid_schema_in_file_raises(self, tmp_path):
        p = tmp_path / "golden_set.yaml"
        entry = make_entry()
        del entry["url"]
        p.write_text(yaml.safe_dump([entry], allow_unicode=True), encoding="utf-8")
        with pytest.raises(ValueError, match="缺少必要欄位"):
            load_golden_set(p)


# ── video_local_path / sha256_file / verify_local_file ─────────────────────


class TestLocalFileHelpers:
    def test_video_local_path_uses_id_and_url_suffix(self, tmp_path):
        entry = make_entry(id="my-video", url="https://example.com/a/b/c.webm?x=1")
        path = video_local_path(entry, tmp_path)
        assert path == tmp_path / "my-video.webm"

    def test_video_local_path_defaults_to_mp4_suffix(self, tmp_path):
        entry = make_entry(id="my-video", url="https://example.com/a/b/no-suffix")
        path = video_local_path(entry, tmp_path)
        assert path.suffix == ".mp4"

    def test_sha256_file_matches_hashlib(self, tmp_path):
        p = tmp_path / "f.bin"
        p.write_bytes(b"hello world" * 1000)
        expected = hashlib.sha256(b"hello world" * 1000).hexdigest()
        assert sha256_file(p) == expected

    def test_verify_local_file_missing_file_false(self, tmp_path):
        entry = make_entry(id="missing")
        assert verify_local_file(entry, tmp_path) is False

    def test_verify_local_file_size_mismatch_false(self, tmp_path):
        entry = make_entry(id="v", size_bytes=999999)
        (tmp_path / "v.mp4").write_bytes(b"short")
        assert verify_local_file(entry, tmp_path) is False

    def test_verify_local_file_sha_mismatch_false(self, tmp_path):
        content = b"real content"
        entry = make_entry(id="v", size_bytes=len(content), sha256="0" * 64)
        (tmp_path / "v.mp4").write_bytes(content)
        assert verify_local_file(entry, tmp_path) is False

    def test_verify_local_file_matches_true(self, tmp_path):
        content = b"real content"
        entry = make_entry(id="v", size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
        (tmp_path / "v.mp4").write_bytes(content)
        assert verify_local_file(entry, tmp_path) is True


# ── fetch_videos（注入假 downloader，不碰網路） ─────────────────────────────


class TestFetchVideos:
    def test_skips_existing_valid_file(self, tmp_path):
        content = b"data"
        entry = make_entry(id="v", size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
        (tmp_path / "v.mp4").write_bytes(content)

        calls = []

        def fake_downloader(url, dest):
            calls.append((url, dest))

        status = fetch_videos([entry], tmp_path, downloader=fake_downloader)
        assert status == {"v": "skipped"}
        assert calls == []

    def test_downloads_missing_file(self, tmp_path):
        content = b"downloaded-bytes"
        entry = make_entry(id="v", size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest())

        def fake_downloader(url, dest):
            dest.write_bytes(content)

        status = fetch_videos([entry], tmp_path, downloader=fake_downloader)
        assert status == {"v": "downloaded"}
        assert (tmp_path / "v.mp4").read_bytes() == content

    def test_checksum_mismatch_aborts_and_deletes(self, tmp_path):
        entry = make_entry(id="v", size_bytes=5, sha256="f" * 64)

        def fake_downloader(url, dest):
            dest.write_bytes(b"wrong")  # 內容對不上宣告的 sha256

        with pytest.raises(SystemExit, match="checksum 不符"):
            fetch_videos([entry], tmp_path, downloader=fake_downloader)
        assert not (tmp_path / "v.mp4").exists()


# ── compute_compression_pct ──────────────────────────────────────────────


class TestComputeCompressionPct:
    def test_reexported_from_evals_run_baseline(self):
        """compute_compression_pct 已搬到 tools/quality.py；evals.run_baseline 仍可 import 到同一物件。"""
        import evals.run_baseline as run_baseline_module

        assert run_baseline_module.compute_compression_pct is compute_compression_pct

    def test_half_bitrate_is_50_percent(self):
        # 原始：1000 bytes / 10s = 100 B/s；preview：500 bytes / 10s = 50 B/s → 減少 50%
        pct = compute_compression_pct(1000, 10.0, 500, 10.0)
        assert pct == pytest.approx(50.0)

    def test_duration_independent(self):
        # 同樣的位元率下降比例，preview 時長不同不應影響結果
        pct_short = compute_compression_pct(1000, 10.0, 100, 2.0)
        pct_long = compute_compression_pct(1000, 10.0, 500, 10.0)
        assert pct_short == pytest.approx(pct_long)

    def test_higher_preview_bitrate_clamped_to_zero(self):
        # preview 位元率反而比原始高時（理論上不該發生），不回傳負值
        pct = compute_compression_pct(1000, 10.0, 2000, 10.0)
        assert pct == 0.0

    @pytest.mark.parametrize(
        "original_bytes,original_duration,preview_bytes,preview_duration",
        [
            (0, 10.0, 500, 10.0),
            (1000, 0.0, 500, 10.0),
            (1000, 10.0, 500, 0.0),
            (-1, 10.0, 500, 10.0),
        ],
    )
    def test_invalid_inputs_return_zero(self, original_bytes, original_duration, preview_bytes, preview_duration):
        assert compute_compression_pct(original_bytes, original_duration, preview_bytes, preview_duration) == 0.0


# ── sanitize_model_for_filename ──────────────────────────────────────────


class TestSanitizeModelForFilename:
    def test_slashes_replaced(self):
        assert sanitize_model_for_filename("openrouter/anthropic/claude-sonnet-4.5") == (
            "openrouter_anthropic_claude-sonnet-4.5"
        )

    def test_keeps_safe_chars(self):
        assert sanitize_model_for_filename("lm_studio/qwen2.5-7b") == "lm_studio_qwen2.5-7b"

    def test_empty_string_falls_back(self):
        assert sanitize_model_for_filename("") == "unknown-model"

    def test_only_unsafe_chars_falls_back(self):
        assert sanitize_model_for_filename("///") == "unknown-model"


# ── build_aggregate ───────────────────────────────────────────────────────


def make_video_result(
    id_="v",
    rounds=None,
    early_exit=False,
    fallback_count=0,
    elapsed_s=1.0,
    error=None,
):
    return {
        "id": id_,
        "category": "動畫",
        "rounds": rounds or [],
        "rounds_used": len(rounds or []),
        "early_exit": early_exit,
        "fallback_count": fallback_count,
        "elapsed_s": elapsed_s,
        "error": error,
    }


class TestBuildAggregate:
    def test_all_early_exit_zero_unmet(self):
        results = [
            make_video_result("a", rounds=[{"compression_pct": 40.0}], early_exit=True),
            make_video_result("b", rounds=[{"compression_pct": 60.0}], early_exit=True),
        ]
        agg = build_aggregate(results, vmaf_threshold=85)
        assert agg["evaluated_count"] == 2
        assert agg["unmet_count"] == 0
        assert agg["unmet_ratio"] == 0.0

    def test_unmet_ratio_computed_from_evaluated_only(self):
        results = [
            make_video_result("a", rounds=[{"compression_pct": 40.0}], early_exit=True),
            make_video_result("b", early_exit=False),
            make_video_result("c", error="ffmpeg 炸了"),  # 失敗影片不計入分母
        ]
        agg = build_aggregate(results, vmaf_threshold=85)
        assert agg["evaluated_count"] == 2
        assert agg["unmet_count"] == 1
        assert agg["unmet_ratio"] == pytest.approx(0.5)
        assert agg["failed"] == ["c"]

    def test_compression_distribution_uses_last_round_of_early_exits(self):
        results = [
            make_video_result(
                "a",
                rounds=[{"compression_pct": 10.0}, {"compression_pct": 30.0}],
                early_exit=True,
            ),
            make_video_result("b", rounds=[{"compression_pct": 50.0}], early_exit=True),
            make_video_result("c", rounds=[{"compression_pct": 999.0}], early_exit=False),  # 未早退，不列入
        ]
        agg = build_aggregate(results, vmaf_threshold=85)
        dist = agg["early_exit_compression_pct"]
        assert dist["min"] == 30.0
        assert dist["max"] == 50.0
        assert dist["median"] == pytest.approx(40.0)
        assert dist["n"] == 2

    def test_no_early_exit_distribution_is_none(self):
        results = [make_video_result("a", early_exit=False)]
        agg = build_aggregate(results, vmaf_threshold=85)
        assert agg["early_exit_compression_pct"] is None

    def test_fallback_hit_marks_baseline_invalidated(self):
        results = [
            make_video_result("a", fallback_count=0),
            make_video_result("b", fallback_count=2),
        ]
        agg = build_aggregate(results, vmaf_threshold=85)
        assert agg["fallback_hit_videos"] == 1
        assert agg["total_videos"] == 2
        assert agg["baseline_invalidated"] is True

    def test_no_fallback_hits_baseline_valid(self):
        results = [make_video_result("a", fallback_count=0)]
        agg = build_aggregate(results, vmaf_threshold=85)
        assert agg["baseline_invalidated"] is False

    def test_total_elapsed_sums_all_videos(self):
        results = [make_video_result("a", elapsed_s=1.5), make_video_result("b", elapsed_s=2.5)]
        agg = build_aggregate(results, vmaf_threshold=85)
        assert agg["total_elapsed_s"] == pytest.approx(4.0)

    def test_empty_results_unmet_ratio_none(self):
        agg = build_aggregate([], vmaf_threshold=85)
        assert agg["unmet_ratio"] is None
        assert agg["evaluated_count"] == 0

    def test_dual_qualified_ratio_mirrors_early_exit(self):
        """dual_qualified_ratio 直接反映雙目標語意的 early_exit 比例，與 unmet_ratio 互補。"""
        results = [
            make_video_result("a", rounds=[{"compression_pct": 40.0, "vmaf": 90.0}], early_exit=True),
            make_video_result("b", rounds=[{"compression_pct": 5.0, "vmaf": 90.0}], early_exit=False),
        ]
        agg = build_aggregate(results, vmaf_threshold=85)
        assert agg["dual_qualified_ratio"] == pytest.approx(0.5)
        assert agg["unmet_ratio"] == pytest.approx(0.5)

    def test_vmaf_qualified_ratio_ignores_compression(self):
        """vmaf_qualified_ratio 是舊的單目標語意：只要任一輪 VMAF 達標就算，不看壓縮率
        （即便該影片因壓縮率不足而未雙達標 early_exit）。"""
        results = [
            # VMAF 90 達標，但壓縮率 5% 不足 → 未雙達標（early_exit=False），但 vmaf_qualified 算它
            make_video_result("a", rounds=[{"compression_pct": 5.0, "vmaf": 90.0}], early_exit=False),
            # VMAF 從未達標
            make_video_result("b", rounds=[{"compression_pct": 50.0, "vmaf": 60.0}], early_exit=False),
        ]
        agg = build_aggregate(results, vmaf_threshold=85)
        assert agg["vmaf_qualified_ratio"] == pytest.approx(0.5)
        assert agg["dual_qualified_ratio"] == pytest.approx(0.0)

    def test_vmaf_qualified_ratio_checks_any_round_not_just_last(self):
        results = [
            make_video_result(
                "a",
                rounds=[{"compression_pct": 5.0, "vmaf": 90.0}, {"compression_pct": 10.0, "vmaf": 70.0}],
                early_exit=False,
            ),
        ]
        agg = build_aggregate(results, vmaf_threshold=85)
        assert agg["vmaf_qualified_ratio"] == pytest.approx(1.0)


# ── build_pass_k_stats（--repeat N / Pass^k vs Pass@k） ──────────────────


class TestBuildPassKStats:
    def test_all_pass_every_repeat_hat_k_and_at_k_both_one(self):
        repeats = [
            [make_video_result("a", early_exit=True), make_video_result("b", early_exit=True)],
            [make_video_result("a", early_exit=True), make_video_result("b", early_exit=True)],
            [make_video_result("a", early_exit=True), make_video_result("b", early_exit=True)],
        ]
        stats = build_pass_k_stats(repeats)
        assert stats["k"] == 3
        assert stats["pass_hat_k_ratio"] == pytest.approx(1.0)
        assert stats["pass_at_k_ratio"] == pytest.approx(1.0)

    def test_none_pass_any_repeat_hat_k_and_at_k_both_zero(self):
        repeats = [
            [make_video_result("a", early_exit=False), make_video_result("b", early_exit=False)],
            [make_video_result("a", early_exit=False), make_video_result("b", early_exit=False)],
        ]
        stats = build_pass_k_stats(repeats)
        assert stats["pass_hat_k_ratio"] == pytest.approx(0.0)
        assert stats["pass_at_k_ratio"] == pytest.approx(0.0)

    def test_partial_pass_diverges_hat_k_from_at_k(self):
        """'a' 每次都過（hat_k 與 at_k 都算）；'b' 只有一次過（只有 at_k 算，hat_k 不算）；
        'c' 從未過（兩者都不算）。5 次重複中：hat_k = 1/3，at_k = 2/3。"""
        repeats = [
            [
                make_video_result("a", early_exit=True),
                make_video_result("b", early_exit=False),
                make_video_result("c", early_exit=False),
            ],
            [
                make_video_result("a", early_exit=True),
                make_video_result("b", early_exit=True),
                make_video_result("c", early_exit=False),
            ],
            [
                make_video_result("a", early_exit=True),
                make_video_result("b", early_exit=False),
                make_video_result("c", early_exit=False),
            ],
        ]
        stats = build_pass_k_stats(repeats)
        assert stats["k"] == 3
        assert stats["pass_hat_k_ratio"] == pytest.approx(1 / 3)
        assert stats["pass_at_k_ratio"] == pytest.approx(2 / 3)

    def test_error_in_any_repeat_counts_as_fail_for_that_repeat(self):
        repeats = [
            [make_video_result("a", early_exit=True)],
            [make_video_result("a", early_exit=True, error="ffmpeg 炸了")],
        ]
        stats = build_pass_k_stats(repeats)
        assert stats["pass_hat_k_ratio"] == pytest.approx(0.0)  # 第 2 次有 error，全過失敗
        assert stats["pass_at_k_ratio"] == pytest.approx(1.0)  # 第 1 次成功

    def test_empty_repeats_returns_none_ratios(self):
        stats = build_pass_k_stats([])
        assert stats["pass_hat_k_ratio"] is None
        assert stats["pass_at_k_ratio"] is None
        assert stats["k"] == 0

    def test_single_repeat_mirrors_dual_qualified(self):
        repeats = [[make_video_result("a", early_exit=True), make_video_result("b", early_exit=False)]]
        stats = build_pass_k_stats(repeats)
        assert stats["k"] == 1
        assert stats["pass_hat_k_ratio"] == pytest.approx(0.5)
        assert stats["pass_at_k_ratio"] == pytest.approx(0.5)


# ── build_result_document ───────────────────────────────────────────────


class TestBuildResultDocument:
    def test_contains_expected_keys_and_scope_note(self):
        doc = build_result_document(
            model="openrouter/anthropic/claude-sonnet-4.5",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=[make_video_result("a", early_exit=True, rounds=[{"compression_pct": 40.0}])],
            now=datetime(2026, 7, 25, 10, 30, 0),
        )
        assert doc["model"] == "openrouter/anthropic/claude-sonnet-4.5"
        assert doc["date"] == "2026-07-25 10:30:00"
        assert doc["auto_loop_max"] == 2
        assert "只量 preview" in doc["scope_note"]
        assert doc["aggregate"]["evaluated_count"] == 1

    def test_without_repeats_pass_k_mirrors_dual_qualified(self):
        """N=1（不傳 repeats）時 Pass^k / Pass@k 退化為 dual_qualified_ratio。"""
        video_results = [make_video_result("a", early_exit=True, rounds=[{"compression_pct": 40.0}])]
        doc = build_result_document(
            model="m",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=video_results,
        )
        agg = doc["aggregate"]
        assert agg["pass_hat_k_ratio"] == agg["dual_qualified_ratio"]
        assert agg["pass_at_k_ratio"] == agg["dual_qualified_ratio"]
        assert agg["k"] == 1
        assert doc["repeats"] == [video_results]

    def test_with_repeats_computes_pass_k_from_all_runs(self):
        repeats = [
            [make_video_result("a", early_exit=True), make_video_result("b", early_exit=False)],
            [make_video_result("a", early_exit=True), make_video_result("b", early_exit=True)],
        ]
        flattened = [v for run in repeats for v in run]
        doc = build_result_document(
            model="m",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=flattened,
            repeats=repeats,
        )
        agg = doc["aggregate"]
        assert agg["k"] == 2
        assert agg["pass_hat_k_ratio"] == pytest.approx(0.5)  # 只有 'a' 每次都過
        assert agg["pass_at_k_ratio"] == pytest.approx(1.0)  # 'a'/'b' 都至少過一次
        assert doc["repeats"] == repeats


# ── render_summary_md / regenerate_summary ──────────────────────────────


class TestRenderSummaryMd:
    def test_single_doc_renders_table_row(self):
        doc = build_result_document(
            model="model-a",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=[make_video_result("a", early_exit=True, rounds=[{"compression_pct": 42.0, "vmaf": 90.0}])],
            now=datetime(2026, 7, 25, 10, 0, 0),
        )
        md = render_summary_md([doc])
        assert "model-a" in md
        assert "2026-07-25 10:00:00" in md
        assert "0.0%" in md  # 未達標比例
        assert "42.0%" in md  # 早退壓縮率 min=median=max
        assert "0/1" in md  # fallback N/M
        assert "有效" in md

    def test_table_header_has_vmaf_and_dual_qualified_columns(self):
        md = render_summary_md([])
        assert "VMAF 達標比例" in md
        assert "雙達標比例" in md
        assert "Pass^k" in md

    def test_pass_k_column_shows_k_1_when_no_repeats(self):
        doc = build_result_document(
            model="model-a",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=[make_video_result("a", early_exit=True, rounds=[{"compression_pct": 40.0}])],
            now=datetime(2026, 7, 25, 10, 0, 0),
        )
        md = render_summary_md([doc])
        assert "(k=1)" in md

    def test_pass_k_column_shows_repeat_count(self):
        """'a' 3 次全過（算入 hat_k），'b' 只在最後一次過（不算入 hat_k）→ hat_k = 1/2 = 50.0%。"""
        repeats = [
            [make_video_result("a", early_exit=True), make_video_result("b", early_exit=False)],
            [make_video_result("a", early_exit=True), make_video_result("b", early_exit=False)],
            [make_video_result("a", early_exit=True), make_video_result("b", early_exit=True)],
        ]
        doc = build_result_document(
            model="model-a",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=[v for run in repeats for v in run],
            repeats=repeats,
            now=datetime(2026, 7, 25, 10, 0, 0),
        )
        md = render_summary_md([doc])
        assert "(k=3)" in md
        assert "50.0% (k=3)" in md  # pass_hat_k_ratio = 1/2

    def test_qualified_ratio_columns_rendered_as_percent(self):
        doc = build_result_document(
            model="model-a",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=[
                # VMAF 達標但壓縮不足 → vmaf_qualified 算入，dual_qualified 不算
                make_video_result("a", early_exit=False, rounds=[{"compression_pct": 5.0, "vmaf": 90.0}]),
            ],
            now=datetime(2026, 7, 25, 10, 0, 0),
        )
        md = render_summary_md([doc])
        assert "100.0%" in md  # vmaf_qualified_ratio
        assert "0.0%" in md  # dual_qualified_ratio（與未達標比例同為 0.0%/100.0%，但至少驗證有輸出）

    def test_fallback_hit_marked_invalidated(self):
        doc = build_result_document(
            model="model-b",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=[make_video_result("a", fallback_count=1)],
            now=datetime(2026, 7, 25, 10, 0, 0),
        )
        md = render_summary_md([doc])
        assert "作廢" in md
        assert "1/1" in md

    def test_no_early_exit_shows_na(self):
        doc = build_result_document(
            model="model-c",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=[make_video_result("a", early_exit=False)],
            now=datetime(2026, 7, 25, 10, 0, 0),
        )
        md = render_summary_md([doc])
        assert "N/A（無早退）" in md

    def test_multiple_docs_sorted_by_date(self):
        doc_later = build_result_document(
            model="model-late",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=[],
            now=datetime(2026, 7, 26, 0, 0, 0),
        )
        doc_earlier = build_result_document(
            model="model-early",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=[],
            now=datetime(2026, 7, 25, 0, 0, 0),
        )
        md = render_summary_md([doc_later, doc_earlier])
        assert md.index("model-early") < md.index("model-late")


class TestRegenerateSummary:
    def test_writes_summary_md_from_result_jsons(self, tmp_path):
        doc = build_result_document(
            model="model-x",
            auto_loop_max=2,
            vmaf_threshold=85,
            preview_duration_s=60,
            video_results=[make_video_result("a", early_exit=True, rounds=[{"compression_pct": 33.0}])],
            now=datetime(2026, 7, 25, 9, 0, 0),
        )
        (tmp_path / "2026-07-25-model-x.json").write_text(json.dumps(doc), encoding="utf-8")

        content = regenerate_summary(tmp_path)

        assert "model-x" in content
        assert (tmp_path / "summary.md").read_text(encoding="utf-8") == content

    def test_ignores_non_json_files(self, tmp_path):
        (tmp_path / "notes.txt").write_text("not json", encoding="utf-8")
        content = regenerate_summary(tmp_path)
        assert "| Model |" in content  # 表頭仍存在，只是沒有資料列
