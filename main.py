import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from tqdm import tqdm

from cli.config_loader import load_config, merge_with_args
from cli.flags import (
    auto_loop,
    batch,
    config,
    ffmpeg,
    model,
    params_file,
    preview,
    prompt,
    provider,
    quality_targets,
    verify,
    version,
    vmaf,
    vmaf_feedback,
    yes,
)
from tools.ai_analyzer import analyze_video
from tools.quality import (
    calculate_psnr_ssim,
    calculate_vmaf,
    compute_compression_pct,
    diagnose_vmaf_params,
    evaluate_quality,
)
from tools.transcoder import transcode_with_ffmpeg, transcode_with_handbrake
from tools.video_info import get_video_info_ffprobe

VMAF_GOOD_THRESHOLD = 85  # VMAF 達到此分數視為品質良好；同時是 --vmaf-target 的預設值來源
DEFAULT_SIZE_TARGET = 30  # 壓縮率達此百分比視為達標；同時是 --size-target 的預設值來源


def select_best_candidate(
    candidates: List[Dict[str, Any]],
    vmaf_target: float,
    size_target: float,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """從參數搜尋迴圈累積的候選中，依三層規則選出「最佳結果」（CONTEXT.md 定義）。

    候選 = 一輪的產出，至少含 "vmaf" 與 "compression_pct" 兩個 key。

    三層規則（附錄 B 決議 7）：
      1. 有雙達標（VMAF ≥ vmaf_target 且 compression_pct ≥ size_target）者 → 採用之
         （早退時即該候選，此層至多一個）。
      2. 無雙達標但有 VMAF 合格者 → 其中壓縮率最高者，標記 "壓縮未達標"。
      3. 全部 VMAF 不合格 → VMAF 最高者，標記 "品質未達標"。

    Returns:
        (選中的候選, 標記字串或 None)；candidates 為空時回傳 (None, None)。
    """
    if not candidates:
        return None, None

    dual_qualified = [
        c for c in candidates if _is_dual_qualified(c["vmaf"], c["compression_pct"], vmaf_target, size_target)
    ]
    if dual_qualified:
        return dual_qualified[0], None

    vmaf_qualified = [c for c in candidates if c["vmaf"] >= vmaf_target]
    if vmaf_qualified:
        return max(vmaf_qualified, key=lambda c: c["compression_pct"]), "壓縮未達標"

    return max(candidates, key=lambda c: c["vmaf"]), "品質未達標"


def _is_dual_qualified(vmaf_score: float, compression_pct: float, vmaf_target: float, size_target: float) -> bool:
    """雙目標達標判定：CONTEXT.md「達標」詞條——VMAF 與壓縮率須同時達門檻，缺一不可。"""
    return vmaf_score >= vmaf_target and compression_pct >= size_target


def _params_fingerprint(params: Dict[str, Any]) -> Tuple[Any, Any, Any]:
    """取得參數指紋 (crf, preset, resolution)，供「重複參數指紋」防護欄比對連續兩輪是否相同。"""
    return (params.get("recommended_crf"), params.get("preset"), params.get("resolution"))


class VideoTranscoder:
    """影片轉碼器，整合 AI 分析與品質驗證"""

    def process_video(
        self,
        input_path: str,
        output_path: str = None,
        use_ffmpeg: bool = False,
        verify_quality: bool = True,
        quality_method: str = "psnr_ssim",
        preview_mode: bool = False,
        preview_duration: int = 30,
        auto_confirm: bool = False,
        vmaf_feedback: Dict[str, Any] = None,
        model: str = "gpt-5-mini",
        extra_prompt: str = None,
        params_override: Dict[str, Any] = None,
        vmaf_subsample: int = 1,
        api_base: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        完整的影片處理流程

        Args:
            input_path: 輸入影片路徑
            output_path: 輸出影片路徑
            use_ffmpeg: 使用 FFmpeg 而非 HandBrake
            verify_quality: 是否進行品質驗證
            quality_method: 品質驗證方法 ('vmaf' 或 'psnr_ssim')
            preview_mode: 預覽模式，只轉換部分影片（vmaf json 與 params 僅在此模式下保留）
            preview_duration: 預覽模式的時長（秒）
            auto_confirm: 自動確認轉碼
            vmaf_feedback: VMAF 反饋資料
            model: 完整的 LiteLLM 模型字串
            extra_prompt: 使用者自訂的額外提示詞
            params_override: 直接指定轉碼參數，略過 AI 分析
            vmaf_subsample: VMAF 取樣間隔（每 N 幀計算一次）
            api_base: 自訂 API 端點（本地 provider 需要）

        Returns:
            包含處理結果的字典（含 vmaf_json_path、params、params_path 等）
        """
        input_file = Path(input_path)
        if not output_path:
            suffix = "_preview" if preview_mode else "_h265"
            output_path = input_file.parent / f"{input_file.stem}{suffix}{input_file.suffix}"

        mode_text = f"【預覽模式 - {preview_duration}秒】" if preview_mode else ""
        print(f"\n處理影片：{input_path} {mode_text}")
        print("=" * 60)

        # 1. 取得影片資訊
        print("\n[1/5] 取得影片資訊...")
        video_info = get_video_info_ffprobe(input_path)
        file_size_mb = input_file.stat().st_size / (1024 * 1024)

        # 檢查影像編碼是否已為 H.265/HEVC，若是則跳過
        video_codec = video_info.get("video", {}).get("codec", "").lower()
        if video_codec in ("hevc", "h265"):
            print(f"\n⚠️  影片已採用 H.265/HEVC 編碼（codec: {video_codec}），無需重新轉碼，略過處理。")
            return {}

        # 2. 參數取得：使用覆寫參數或 AI 分析
        if params_override:
            print("\n[2/5] 使用指定參數（略過 AI 分析）...")
            params = params_override
        else:
            print(f"\n[2/5] 使用 AI 分析最佳轉碼參數（模型：{model}）...")
            if extra_prompt:
                print(f"  附加 prompt: {extra_prompt[:60]}{'...' if len(extra_prompt) > 60 else ''}")
            try:
                params = analyze_video(
                    video_info, file_size_mb, vmaf_feedback, model=model, extra_prompt=extra_prompt, api_base=api_base
                )
            except Exception as e:
                print(f"AI 分析失敗: {e}")
                return {}

        print("\n使用參數：")
        print(f"  CRF: {params.get('recommended_crf')}")
        print(f"  Preset: {params.get('preset')}")
        print(f"  解析度: {params.get('resolution')}")
        print("  音訊: copy（不重新編碼）")
        print(f"  預估壓縮: {params.get('estimated_size_reduction')}")
        print(f"  理由: {params.get('reasoning')}")

        # 3. 確認執行
        if auto_confirm:
            print("\n自動確認執行轉碼")
        else:
            try:
                confirm = input("\n是否執行轉碼？(y/n): ")
            except EOFError:
                confirm = "y"
            if confirm.lower() != "y":
                print("取消轉碼")
                return {}

        # 4. 執行轉碼
        transcode_text = "[3/5] 執行轉碼（預覽）..." if preview_mode else "[3/5] 執行轉碼..."
        print(f"\n{transcode_text}")
        if use_ffmpeg:
            # --ffmpeg + --preview：啟用多段採樣；單獨 --ffmpeg：普通轉碼
            success = transcode_with_ffmpeg(
                input_path,
                str(output_path),
                params,
                duration_limit=preview_duration if preview_mode else None,
                multi_segment=preview_mode and use_ffmpeg,
            )
        else:
            success = transcode_with_handbrake(
                input_path,
                str(output_path),
                params,
                duration_limit=preview_duration if preview_mode else None,
            )

        if not success:
            print("\n轉碼失敗！")
            return {}

        # 5. 品質驗證
        quality_scores = None
        vmaf_json_path = None
        if verify_quality:
            print("\n[4/5] 品質驗證...")
            try:
                if quality_method == "vmaf":
                    quality_scores = calculate_vmaf(
                        input_path,
                        str(output_path),
                        n_subsample=vmaf_subsample,
                        is_preview=preview_mode and use_ffmpeg,
                        preview_duration=preview_duration if preview_mode else None,
                    )
                    vmaf_json_path = quality_scores.get("_vmaf_json_path", "") if quality_scores else None
                else:
                    quality_scores = calculate_psnr_ssim(input_path, str(output_path))

                evaluation = evaluate_quality(quality_scores)
                print("\n品質評估結果：")
                for detail in evaluation["details"]:
                    print(f"  {detail}")
                print(f"  整體評價: {evaluation['overall']}")

                # VMAF 診斷（在清理前執行，此時 vmaf json 仍存在）
                if quality_method == "vmaf" and vmaf_json_path:
                    if quality_scores.get("vmaf", 100) < 70:
                        diagnosis = diagnose_vmaf_params(vmaf_json_path)
                        if diagnosis["available"] and diagnosis["suggestions"]:
                            print("\n[VMAF 診斷] 參數調整建議：")
                            for s in diagnosis["suggestions"]:
                                print(f"  - {s}")
                            if preview_mode:
                                print(f'\n  下次執行加入：--vmaf-feedback "{vmaf_json_path}"')

            except Exception as e:
                print(f"\n品質驗證失敗: {e}")

        # 6. 顯示結果
        output_file = Path(output_path)
        new_size_mb = output_file.stat().st_size / (1024 * 1024)
        reduction = ((file_size_mb - new_size_mb) / file_size_mb) * 100

        print("\n" + "=" * 60)
        print("[5/5] 轉碼完成！")
        print(f"原始大小: {file_size_mb:.2f} MB")
        print(f"新檔大小: {new_size_mb:.2f} MB")
        print(f"壓縮率: {reduction:.1f}%")
        print(f"輸出檔案: {output_path}")

        # 7. 依 preview_mode 決定是否保留 vmaf json 與儲存 params
        params_path = None
        vmaf_score = (quality_scores or {}).get("vmaf", 0)

        if preview_mode:
            # 預覽模式：VMAF ≥ VMAF_GOOD_THRESHOLD 時儲存參數檔
            if vmaf_score >= VMAF_GOOD_THRESHOLD:
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                params_path = str(Path(input_path).parent / f"params_{timestamp}.json")
                try:
                    with open(params_path, "w", encoding="utf-8") as f:
                        json.dump(params, f, ensure_ascii=False, indent=2)
                    print(f"\n✅ VMAF {vmaf_score:.2f} 達到 {VMAF_GOOD_THRESHOLD} 分，參數已儲存：{params_path}")
                    print(f'   套用至完整影片：python main.py {input_path} --params-file "{params_path}"')
                except Exception as e:
                    print(f"[WARN] 儲存參數失敗: {e}")
                    params_path = None
            # preview mode：vmaf_json_path 保留，供下一輪 feedback 使用
        else:
            # 完整轉檔模式：刪除 vmaf json（不需要保留）
            if vmaf_json_path:
                try:
                    Path(vmaf_json_path).unlink(missing_ok=True)
                except Exception:
                    pass
            vmaf_json_path = None

        return {
            "vmaf_json_path": vmaf_json_path,
            "quality_scores": quality_scores,
            "output_path": str(output_path),
            "params": params,
            "params_path": params_path,
        }

    def batch_process_videos(
        self,
        folder_path: str,
        pattern: str = "*.mp4",
        use_ffmpeg: bool = False,
        verify_quality: bool = True,
        quality_method: str = "psnr_ssim",
        preview_mode: bool = False,
        preview_duration: int = 30,
        auto_confirm: bool = False,
        model: str = "gpt-5-mini",
        extra_prompt: str = None,
        api_base: Optional[str] = None,
    ):
        """批次處理資料夾中的影片"""
        folder = Path(folder_path)
        video_files = list(folder.glob(pattern))

        print(f"找到 {len(video_files)} 個影片檔案")

        for video_file in tqdm(video_files, desc="批次處理", unit="個", dynamic_ncols=True):
            output_path = video_file.parent / "converted" / f"{video_file.stem}_h265{video_file.suffix}"
            output_path.parent.mkdir(exist_ok=True)

            try:
                self.process_video(
                    str(video_file),
                    str(output_path),
                    use_ffmpeg=use_ffmpeg,
                    verify_quality=verify_quality,
                    quality_method=quality_method,
                    preview_mode=preview_mode,
                    preview_duration=preview_duration,
                    auto_confirm=auto_confirm,
                    model=model,
                    extra_prompt=extra_prompt,
                    api_base=api_base,
                )
            except Exception as e:
                tqdm.write(f"處理失敗：{e}")


def _run_workflow(args):
    """
    完整工作流程：
      Phase 1 - Auto-loop preview + VMAF 取得候選，依雙目標規則選出最佳結果
      Phase 2 - 使用最佳候選的參數完整轉檔 + 品質驗證
      Phase 3 - 清理 preview、params、vmaf json 暫存檔案
    """
    transcoder = VideoTranscoder()
    input_path = Path(args.input)
    vmaf_subsample = args.vmaf if args.vmaf is not None else 1
    max_loop = args.auto_loop  # 預設 2

    # 追蹤需清理的暫存檔
    preview_files: list = []
    vmaf_json_files: list = []
    params_json_files: list = []

    # Phase 1 累積的候選（雙目標選擇規則的輸入）與其衍生狀態
    candidates: List[Dict[str, Any]] = []
    best_candidate: Optional[Dict[str, Any]] = None
    selection_mark: Optional[str] = None
    early_exit = False
    ai_failure_note: Optional[str] = None

    # 讀取 --params-file (若提供則跳過 Phase 1)
    best_params = None
    if getattr(args, "params_file", None):
        try:
            with open(args.params_file, "r", encoding="utf-8") as f:
                best_params = json.load(f)
            print(f"\n[Run] 已提供參數檔案，跳過 Phase 1 迭代：{args.params_file}")
            print(f"  CRF: {best_params.get('recommended_crf')}  Preset: {best_params.get('preset')}")
        except Exception as e:
            print(f"\n[Run] 無法讀取 {args.params_file}: {e}，將進行 AI 分析迭代")

    # ── Phase 1: Auto-loop preview ──────────────────────────────────────
    if not best_params:
        print(f"\n{'=' * 60}")
        print(f"[Run] Phase 1: 自動迭代尋找最佳參數（最多 {max_loop} 次）")
        print(
            f"[Run] 達標門檻：VMAF ≥ {args.vmaf_target} 且壓縮率 ≥ {args.size_target}%"
            f"（min-vmaf-gain={args.min_vmaf_gain}）"
        )
        print(f"{'=' * 60}")

        # 原始影片資訊，用於計算每輪候選的壓縮率（compute_compression_pct 需要原始 bitrate 為基準）
        try:
            original_duration_s = get_video_info_ffprobe(str(input_path)).get("duration", 0.0)
        except Exception as e:
            print(f"[Run] 無法取得原始影片資訊，壓縮率將計為 0：{e}")
            original_duration_s = 0.0
        original_bytes = input_path.stat().st_size if input_path.exists() else 0

        current_vmaf_json = None
        prev_vmaf = None
        prev_fingerprint = None
        fail_streak = 0

        for iteration in range(1, max_loop + 1):
            print(f"\n[Run] 第 {iteration}/{max_loop} 次迭代")

            # 讀取上一輪的 VMAF 反饋
            loop_vmaf_feedback = None
            if current_vmaf_json:
                try:
                    with open(current_vmaf_json, "r", encoding="utf-8") as f:
                        vmaf_data = json.load(f)
                    loop_vmaf_feedback = vmaf_data.get("pooled_metrics")
                except Exception as e:
                    print(f"[Run] 無法讀取 VMAF 反饋: {e}")

            result = (
                transcoder.process_video(
                    args.input,
                    use_ffmpeg=args.ffmpeg,
                    verify_quality=True,
                    quality_method="vmaf",
                    preview_mode=True,
                    preview_duration=args.preview_duration,
                    auto_confirm=True,
                    vmaf_feedback=loop_vmaf_feedback,
                    model=args.model,
                    extra_prompt=getattr(args, "prompt", None),
                    vmaf_subsample=vmaf_subsample,
                    api_base=args.api_base,
                )
                or {}
            )

            # 防護欄：連續失敗斷路器。process_video 回 {} 代表該輪未產出可用結果
            # （AI 分析失敗、編碼已是 H.265、使用者取消或轉碼失敗），連續 2 次即中止
            # 該影片的迴圈，不再打第 3 次。
            if not result:
                fail_streak += 1
                print(f"[Run] 第 {iteration} 次迭代未取得結果")
                if fail_streak >= 2:
                    ai_failure_note = "AI 分析連續失敗"
                    print(f"[Run] {ai_failure_note}，中止本影片的迭代")
                    break
                continue
            fail_streak = 0

            # 追蹤此輪產生的暫存檔
            out = result.get("output_path")
            if out and Path(out).exists():
                preview_files.append(out)

            vj = result.get("vmaf_json_path")
            if vj:
                vmaf_json_files.append(vj)
                current_vmaf_json = vj

            pj = result.get("params_path")
            if pj:
                params_json_files.append(pj)

            params = result.get("params") or {}
            loop_vmaf = (result.get("quality_scores") or {}).get("vmaf", 0)

            # 計算此輪候選的壓縮率（preview 檔 vs 原始檔，位元率正規化）
            compression_pct = 0.0
            if out and Path(out).exists():
                try:
                    preview_bytes = Path(out).stat().st_size
                    preview_duration_actual = get_video_info_ffprobe(out).get("duration", 0.0)
                    compression_pct = compute_compression_pct(
                        original_bytes, original_duration_s, preview_bytes, preview_duration_actual
                    )
                except Exception as e:
                    print(f"[Run] 無法計算此輪壓縮率: {e}")

            candidates.append(
                {
                    "round": iteration,
                    "params": params,
                    "vmaf": loop_vmaf,
                    "compression_pct": compression_pct,
                }
            )

            print(f"\n[Run] 第 {iteration} 次 VMAF: {loop_vmaf:.2f}，壓縮率: {compression_pct:.1f}%")

            if _is_dual_qualified(loop_vmaf, compression_pct, args.vmaf_target, args.size_target):
                print(f"[Run] VMAF {loop_vmaf:.2f} 與壓縮率 {compression_pct:.1f}% 皆達標，停止迭代")
                early_exit = True
                break

            # 防護欄：重複參數指紋。模型連續兩輪建議同一組 (crf, preset, resolution)
            # 是 no-progress loop 的明確信號，提前結束迴圈（仍會走下方的最佳結果選擇）。
            fingerprint = _params_fingerprint(params)
            if prev_fingerprint is not None and fingerprint == prev_fingerprint:
                print("[Run] 模型建議未變化，提前結束迴圈")
                break
            prev_fingerprint = fingerprint

            if prev_vmaf is not None and abs(loop_vmaf - prev_vmaf) < args.min_vmaf_gain:
                delta = abs(loop_vmaf - prev_vmaf)
                print(
                    f"[Run] VMAF 改善幅度不足（{prev_vmaf:.2f} → {loop_vmaf:.2f}，"
                    f"差距 {delta:.2f} < {args.min_vmaf_gain}），停止迭代"
                )
                break

            prev_vmaf = loop_vmaf

        # 依三層規則從累積候選中選出最佳結果（CONTEXT.md「最佳結果」定義）
        best_candidate, selection_mark = select_best_candidate(candidates, args.vmaf_target, args.size_target)
        if best_candidate is None:
            if ai_failure_note:
                print(f"[Run] {ai_failure_note}")
            print("[Run] 無法取得轉碼參數，中止工作流程")
            return

        best_params = best_candidate["params"]
        mark_text = f"，標記：{selection_mark}" if selection_mark else ""
        print(
            f"\n[Run] Phase 1 選定候選：第 {best_candidate['round']} 輪"
            f"（VMAF {best_candidate['vmaf']:.2f}，壓縮率 {best_candidate['compression_pct']:.1f}%）{mark_text}"
        )
        if ai_failure_note:
            print(f"[Run] {ai_failure_note}")
        if selection_mark == "壓縮未達標" and not early_exit:
            print(f"[Run] 提示：壓縮目標 {args.size_target}% 可能過高，可用 --size-target 調整")

    if not best_params:
        print("[Run] 無法取得轉碼參數，中止工作流程")
        return

    # ── Phase 2: 完整轉檔 ───────────────────────────────────────────────
    print(f"\n{'=' * 60}")
    print("[Run] Phase 2: 使用最佳參數進行完整轉檔")
    print(f"{'=' * 60}")

    output_path = str(input_path.parent / f"{input_path.stem}_h265{input_path.suffix}")

    final_result = (
        transcoder.process_video(
            args.input,
            output_path,
            use_ffmpeg=args.ffmpeg,
            verify_quality=True,
            quality_method="vmaf",
            preview_mode=False,  # 完整轉檔：不保留 vmaf json / params
            auto_confirm=True,
            model=args.model,
            extra_prompt=getattr(args, "prompt", None),
            params_override=best_params,
            vmaf_subsample=vmaf_subsample,
            api_base=args.api_base,
        )
        or {}
    )

    # ── Phase 3: 清理暫存檔案 ───────────────────────────────────────────
    print(f"\n{'=' * 60}")
    print("[Run] Phase 3: 清理暫存檔案")
    print(f"{'=' * 60}")

    for f in preview_files + vmaf_json_files + params_json_files:
        try:
            p = Path(f)
            if p.exists():
                p.unlink()
                print(f"  已刪除: {f}")
        except Exception as e:
            print(f"  [WARN] 無法刪除 {f}: {e}")

    # ── 完成摘要 ─────────────────────────────────────────────────────────
    print(f"\n{'=' * 60}")
    print("[Run] 工作流程完成！")
    print(f"[Run] 輸出檔案: {output_path}")
    final_vmaf = (final_result.get("quality_scores") or {}).get("vmaf", 0)
    validation_mark = None
    if final_vmaf:
        print(f"[Run] 最終品質 VMAF: {final_vmaf:.2f}")
        if final_vmaf < args.vmaf_target:
            gap = args.vmaf_target - final_vmaf
            preview_hint = f"（Phase 1 preview 預期 VMAF {best_candidate['vmaf']:.2f}）" if best_candidate else ""
            action = (
                f"可用 --params-file {params_json_files[-1]} 手動降 CRF 重跑"
                if params_json_files
                else "可降低 CRF 或調整 --vmaf-target 後手動重跑（搭配 --params-file 可略過 AI 分析）"
            )
            print(f"\n{'!' * 60}")
            print(f"[Run] 警告：全片 VMAF {final_vmaf:.2f} 未達目標 {args.vmaf_target}（差距 {gap:.2f}）{preview_hint}")
            print("[Run] preview 為多段採樣，全片分數可能因此偏移")
            print(f"[Run] 建議動作：{action}")
            print(f"{'!' * 60}")
            validation_mark = "全片驗證未達標"

    if best_candidate:
        mark_text = f"，標記：{selection_mark}" if selection_mark else ""
        print(
            f"[Run] Phase 1 最佳候選：第 {best_candidate['round']} 輪"
            f"（VMAF {best_candidate['vmaf']:.2f}，壓縮率 {best_candidate['compression_pct']:.1f}%）{mark_text}"
        )
    if ai_failure_note:
        print(f"[Run] 摘要標記：{ai_failure_note}")
    if validation_mark:
        print(f"[Run] 摘要標記：{validation_mark}")
    print(f"{'=' * 60}")


def _run_main():
    """'run' 子命令的入口點"""
    parser = argparse.ArgumentParser(
        description="完整工作流程：自動迭代取得最佳參數 → 完整轉檔 → 品質驗證 → 清理暫存檔",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        prog="hba run",
        epilog="""
範例:
  %(prog)s video.mp4
  %(prog)s video.mp4 --vmaf 5
  %(prog)s video.mp4 --auto-loop 3
  %(prog)s video.mp4 --vmaf 5 --model gpt-4o --prompt "優先保留細節"
  %(prog)s --config docs/example/config.example.yaml
        """,
    )
    parser.add_argument("input", nargs="?", help="輸入影片路徑（搭配 --config + inputs: 時可省略）")
    ffmpeg.add_to(parser)
    vmaf.add_to(parser, run_mode=True)
    auto_loop.add_to(parser, run_mode=True)
    preview.add_to(parser, include_toggle=False)
    model.add_to(parser)
    provider.add_to(parser)
    prompt.add_to(parser)
    params_file.add_to(parser)
    quality_targets.add_to(parser)
    config.add_to(parser)
    version.add_to(parser)
    args = parser.parse_args()

    config_inputs = _apply_config(args, parser)
    _resolve_provider(args, parser)
    inputs_to_process = _resolve_inputs(args, config_inputs, parser)

    multi = len(inputs_to_process) > 1
    for idx, video_path in enumerate(inputs_to_process, 1):
        if multi:
            print(f"\n{'=' * 60}")
            print(f"[Config Batch] {idx}/{len(inputs_to_process)}: {video_path}")
            print(f"{'=' * 60}")
        args.input = video_path
        _run_workflow(args)


def _apply_config(args, parser) -> list:
    """讀取 --config（若有），合併設定到 args，回傳 inputs 清單。"""
    if not getattr(args, "config", None):
        return []
    try:
        cfg = load_config(args.config)
    except (FileNotFoundError, ValueError) as e:
        parser.error(str(e))

    applied = merge_with_args(args, cfg["settings"], parser)
    config_inputs = cfg["inputs"]

    print(f"[Config] 載入設定檔：{args.config}")
    if applied:
        print(f"[Config] 已套用 {len(applied)} 個設定：{', '.join(applied)}")
    if config_inputs:
        print(f"[Config] 讀取 inputs 清單，共 {len(config_inputs)} 筆")
    return config_inputs


def _resolve_provider(args, parser) -> None:
    """讀取 provider 設定並組合 LiteLLM 模型字串，寫回 args.model / args.api_base。"""
    from cli.provider_config import load_provider_settings, resolve_llm

    settings = load_provider_settings(getattr(args, "config", None))
    cli_model = args.model
    cli_provider = getattr(args, "provider", None)
    try:
        args.model, args.api_base = resolve_llm(cli_model, settings, cli_provider=cli_provider)
    except ValueError as e:
        parser.error(str(e))


def _resolve_inputs(args, config_inputs: list, parser) -> list:
    """依優先序決定要處理的影片清單。"""
    cli_input = getattr(args, "input", None)
    if cli_input and config_inputs:
        print("[Config] 警告：CLI 同時提供 input，以 CLI 為準，忽略 config 的 inputs")
        return [cli_input]
    if config_inputs:
        return list(config_inputs)
    if cli_input:
        return [cli_input]
    parser.error("必須提供 input（CLI 影片路徑/資料夾，或 --config 內的 inputs:）")


def _legacy_process_one(
    args,
    transcoder: VideoTranscoder,
    params_override: Optional[Dict[str, Any]],
    feedback_data: Optional[Dict[str, Any]],
    method: str,
    do_verify: bool,
    vmaf_subsample: int,
) -> None:
    """處理單一影片：依 args.auto_loop 走 auto-loop 或單次轉碼。"""
    if args.auto_loop is not None:
        max_iterations = args.auto_loop
        print(f"\n[Auto Loop] 啟動自動迭代模式，最多執行 {max_iterations} 次")
        print("[Auto Loop] 每次均以 preview 模式 + VMAF 驗證執行")
        print("=" * 60)

        current_vmaf_json = args.vmaf_feedback if args.vmaf_feedback else None

        for iteration in range(1, max_iterations + 1):
            print(f"\n{'=' * 60}")
            print(f"[Auto Loop] 第 {iteration}/{max_iterations} 次迭代")
            print(f"{'=' * 60}")

            loop_vmaf_feedback = None
            if current_vmaf_json:
                try:
                    with open(current_vmaf_json, "r", encoding="utf-8") as f:
                        vmaf_json_data = json.load(f)
                    loop_vmaf_feedback = vmaf_json_data.get("pooled_metrics")
                    if loop_vmaf_feedback:
                        print(f"[Auto Loop] 使用 VMAF 反饋: {current_vmaf_json}")
                    else:
                        print(f"[Auto Loop] {current_vmaf_json} 中找不到 pooled_metrics，跳過反饋")
                except Exception as e:
                    print(f"[Auto Loop] 無法讀取 VMAF 反饋: {e}")

            result = (
                transcoder.process_video(
                    args.input,
                    use_ffmpeg=args.ffmpeg,
                    verify_quality=True,
                    quality_method="vmaf",
                    preview_mode=True,
                    preview_duration=args.preview_duration,
                    auto_confirm=args.yes,
                    vmaf_feedback=loop_vmaf_feedback,
                    model=args.model,
                    extra_prompt=args.prompt,
                    vmaf_subsample=vmaf_subsample,
                    api_base=args.api_base,
                )
                or {}
            )

            new_vmaf_path = result.get("vmaf_json_path")
            if new_vmaf_path:
                current_vmaf_json = new_vmaf_path
                print(f"\n[Auto Loop] 第 {iteration} 次完成，vmaf.json: {current_vmaf_json}")
            else:
                print(f"\n[Auto Loop] 第 {iteration} 次完成，未取得 vmaf.json")

            loop_vmaf = (result.get("quality_scores") or {}).get("vmaf", 0)
            if loop_vmaf >= args.vmaf_target:
                print(f"\n[Auto Loop] VMAF {loop_vmaf:.2f} 已達目標 {args.vmaf_target}，提前停止迭代")
                if result.get("params_path"):
                    print(f"[Auto Loop] 最佳參數已儲存：{result['params_path']}")
                break

        print("\n[Auto Loop] 迭代完成")
        print(f"{'=' * 60}")
    else:
        transcoder.process_video(
            args.input,
            use_ffmpeg=args.ffmpeg,
            verify_quality=do_verify,
            quality_method=method,
            preview_mode=args.preview,
            preview_duration=args.preview_duration,
            auto_confirm=args.yes,
            vmaf_feedback=feedback_data,
            model=args.model,
            extra_prompt=args.prompt,
            params_override=params_override,
            vmaf_subsample=vmaf_subsample,
            api_base=args.api_base,
        )


def _legacy_main():
    """原有指令入口點"""
    parser = argparse.ArgumentParser(
        description="AI 影片轉碼工具 (LiteLLM 版)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
範例:
  # 基本使用
  %(prog)s video.mp4

  # 預覽模式（只轉換前 30 秒，儲存 vmaf json 與 params）
  %(prog)s video.mp4 --preview --vmaf

  # 完整工作流程（自動迭代 + 轉檔 + 清理）
  %(prog)s run video.mp4

  # 互動式建立 provider 設定檔
  %(prog)s config init

  # 使用 FFmpeg + 預覽
  %(prog)s video.mp4 --ffmpeg --preview

  # 批次處理 + 預覽模式
  %(prog)s ./videos/ --batch --preview

  # 使用 YAML 設定檔（含 inputs 清單）
  %(prog)s --config docs/example/config.example.yaml
        """,
    )
    parser.add_argument("input", nargs="?", help="輸入影片路徑或資料夾（搭配 --config + inputs: 時可省略）")
    batch.add_to(parser)
    config.add_to(parser)
    ffmpeg.add_to(parser)
    verify.add_to(parser)
    vmaf.add_to(parser)
    preview.add_to(parser)
    yes.add_to(parser)
    vmaf_feedback.add_to(parser)
    model.add_to(parser)
    provider.add_to(parser)
    auto_loop.add_to(parser)
    prompt.add_to(parser)
    params_file.add_to(parser)
    quality_targets.add_to(parser)
    version.add_to(parser)
    args = parser.parse_args()

    config_inputs = _apply_config(args, parser)
    if args.batch and config_inputs and not args.input:
        parser.error("--batch 與 --config 內的 inputs: 不能同時使用（兩者語意不同）")
    _resolve_provider(args, parser)
    inputs_to_process = _resolve_inputs(args, config_inputs, parser)

    transcoder = VideoTranscoder()
    method = "vmaf" if args.vmaf is not None else "psnr_ssim"
    do_verify = not args.no_verify
    vmaf_subsample = args.vmaf if args.vmaf is not None else 1

    # 讀取 --params-file
    params_override = None
    if args.params_file:
        try:
            with open(args.params_file, "r", encoding="utf-8") as f:
                params_override = json.load(f)
            print(f"[Params] 載入參數檔案：{args.params_file}")
            print(f"  CRF: {params_override.get('recommended_crf')}  Preset: {params_override.get('preset')}")
        except Exception as e:
            print(f"[Params] 無法讀取 {args.params_file}: {e}，改用 AI 分析")

    # 讀取 --vmaf-feedback
    feedback_data = None
    if args.vmaf_feedback:
        try:
            with open(args.vmaf_feedback, "r", encoding="utf-8") as f:
                vmaf_json = json.load(f)
            feedback_data = vmaf_json.get("pooled_metrics")
            if feedback_data:
                print(f"[VMAF 反饋] 讀取 {args.vmaf_feedback}，AI 將依品質指標調整參數")
            else:
                print(f"[VMAF 反饋] {args.vmaf_feedback} 中找不到 pooled_metrics，使用預設分析")
        except Exception as e:
            print(f"[VMAF 反饋] 無法讀取 {args.vmaf_feedback}: {e}，使用預設分析")

    # --batch（資料夾 glob）保留既有行為
    if args.batch:
        transcoder.batch_process_videos(
            args.input,
            use_ffmpeg=args.ffmpeg,
            verify_quality=do_verify,
            quality_method=method,
            preview_mode=args.preview,
            preview_duration=args.preview_duration,
            auto_confirm=args.yes,
            model=args.model,
            extra_prompt=args.prompt,
            api_base=args.api_base,
        )
        return

    multi = len(inputs_to_process) > 1
    for idx, video_path in enumerate(inputs_to_process, 1):
        if multi:
            print(f"\n{'=' * 60}")
            print(f"[Config Batch] {idx}/{len(inputs_to_process)}: {video_path}")
            print(f"{'=' * 60}")
        args.input = video_path
        _legacy_process_one(args, transcoder, params_override, feedback_data, method, do_verify, vmaf_subsample)


def main():
    """主程式入口點，支援 'run' 與 'config' 子命令"""
    if len(sys.argv) >= 2 and sys.argv[1] == "run":
        # 移除 'run'，讓 _run_main 的 parser 只看到後面的參數
        sys.argv = [sys.argv[0]] + sys.argv[2:]
        _run_main()
    elif len(sys.argv) >= 2 and sys.argv[1] == "config":
        # 移除 'config'，讓 config_main 的 parser 只看到後面的參數
        sys.argv = [sys.argv[0]] + sys.argv[2:]
        from cli.config_cmd import config_main

        config_main()
    else:
        _legacy_main()


if __name__ == "__main__":
    main()
