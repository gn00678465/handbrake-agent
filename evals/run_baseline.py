"""Phase B 基線評測腳本。

對 evals/golden_set.yaml 的每支影片執行 Phase 1 式參數搜尋迴圈（重用
main.VideoTranscoder.process_video，preview_mode=True、quality_method="vmaf"），
記錄每輪候選、是否早退、fallback 命中次數，並彙整成兩組決策數字：

  - 未達標比例：跑滿 --auto-loop 上限仍 VMAF < 門檻的影片佔已評估影片的比例。
  - 早退時的壓縮率分布（min/median/max）：用來校準未來雙目標門檻（見附錄 A §4.3.1）。

**範圍界線（基線 v1）**：只跑 Phase 1（preview 參數搜尋迴圈），不執行 Phase 2 全片轉碼。
**fallback 紀律**：每支影片開始前呼叫 `reset_fallback_count()`，結束後讀
`get_fallback_count()`。任何一支影片 fallback 命中（>0）即代表該次基線混入了預設參數
（CRF 23），**整份基線作廢**——輸出與 summary.md 都會用醒目文字標示，不會被靜默忽略。

用法：
    uv run evals/run_baseline.py --fetch              # 下載 golden set 缺少的影片
    uv run evals/run_baseline.py                        # 對全部影片跑基線
    uv run evals/run_baseline.py --limit 1               # 只跑第一支（煙霧測試）
    uv run evals/run_baseline.py --videos id1,id2        # 只跑指定影片
    uv run evals/run_baseline.py --config path/to.yaml --model openrouter/anthropic/claude-sonnet-4.5
    uv run evals/run_baseline.py --repeat 5              # 整批重複跑 5 次，計算 Pass^k/Pass@k

**--repeat N**（附錄 B / 計畫 §5 Phase B 的可靠性補強）：同一組影片整批重複跑 N 次，
每次獨立（各自重置 fallback 計數、各自記錄一組 video_results），彙整出：
  - Pass^k：每支影片 N 次**全部**雙達標才算 pass（可靠性視角，見計畫附錄 §9 引用 [^9]）。
  - Pass@k：每支影片 N 次**至少一次**雙達標即算 pass（樂觀視角，容易高估穩定度）。
N=1（預設）時兩者退化為 dual_qualified_ratio。

本檔案的純邏輯（schema 驗證、聚合計算、summary 表格生成）皆抽成頂層函式，供
tests/test_evals.py 直接 import 測試；CLI 進入點與實際轉碼/網路呼叫集中在
`if __name__ == "__main__":` 之後，不在測試範圍內。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import yaml

# main.py / cli / tools 皆以 repo root 為基準做絕對匯入（例如 `from tools.ai_analyzer import ...`）。
# 直接以腳本執行（`uv run evals/run_baseline.py`）時 sys.path[0] 會是 evals/ 而非 repo root，
# 需手動補上；以 `import evals.run_baseline` 匯入（例如測試）時 repo root 通常已在 sys.path，
# 這裡是幂等操作。
REPO_ROOT = Path(__file__).resolve().parent.parent
# repo root 必須排在 sys.path 最前面：editable 安裝的 .pth 會把 repo root 附加在
# site-packages「之後」，而 wheel force-include 的 main.py 在 site-packages 有實體舊副本——
# 若只檢查「in sys.path」就不插入，`import main` 會命中陳舊副本（tools/cli 無副本、
# 永遠走 repo），造成新舊模組混搭的難查錯誤。
if str(REPO_ROOT) in sys.path:
    sys.path.remove(str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT))

from cli.provider_config import load_provider_settings, resolve_llm  # noqa: E402
from main import VMAF_GOOD_THRESHOLD, VideoTranscoder  # noqa: E402
from tools.ai_analyzer import get_fallback_count, reset_fallback_count  # noqa: E402
from tools.quality import compute_compression_pct  # noqa: E402
from tools.video_info import get_video_info_ffprobe  # noqa: E402

GOLDEN_SET_PATH = REPO_ROOT / "evals" / "golden_set.yaml"
VIDEOS_DIR = REPO_ROOT / "evals" / "videos"
RESULTS_DIR = REPO_ROOT / "evals" / "results"

DEFAULT_SIZE_TARGET = 30.0  # 早退所需的最低壓縮率（百分比），同 main.py 的 --size-target 預設值

ALLOWED_CATEGORIES = {"動畫", "實拍", "高動態", "低位元率", "已壓過"}

REQUIRED_FIELDS: Dict[str, Any] = {
    "id": str,
    "url": str,
    "sha256": str,
    "size_bytes": int,
    "duration_s": (int, float),
    "resolution": str,
    "codec": str,
    "bit_rate_kbps": (int, float),
    "category": str,
    "licence": str,
    "notes": str,
}

SCOPE_NOTE = "基線 v1 只量 preview 參數搜尋迴圈（Phase 1），不含 Phase 2 全片轉碼。"


# ── golden set 讀取與 schema 驗證（純邏輯，可測） ─────────────────────────────


def validate_golden_set(entries: Any) -> None:
    """驗證 golden_set.yaml 解析後的資料結構。

    Args:
        entries: yaml.safe_load() 的回傳值。

    Raises:
        ValueError: 結構不合規時，訊息包含具體原因（欄位名、index、實際型別）。
    """
    if not isinstance(entries, list) or not entries:
        raise ValueError("golden_set.yaml 頂層必須是非空清單")

    seen_ids: set = set()
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"entries[{i}] 必須是 mapping，實際是 {type(entry).__name__}")

        for field_name, field_type in REQUIRED_FIELDS.items():
            if field_name not in entry:
                raise ValueError(f"entries[{i}] 缺少必要欄位 '{field_name}'")
            if isinstance(entry[field_name], bool) or not isinstance(entry[field_name], field_type):
                raise ValueError(
                    f"entries[{i}].{field_name} 型別錯誤，預期 {field_type}，"
                    f"實際 {type(entry[field_name]).__name__}"
                )

        vid = entry["id"]
        if vid in seen_ids:
            raise ValueError(f"id '{vid}' 重複")
        seen_ids.add(vid)

        if len(entry["sha256"]) != 64:
            raise ValueError(f"entries[{i}] ({vid}).sha256 長度應為 64，實際 {len(entry['sha256'])}")

        if entry["category"] not in ALLOWED_CATEGORIES:
            raise ValueError(
                f"entries[{i}] ({vid}).category '{entry['category']}' 不在允許清單 {sorted(ALLOWED_CATEGORIES)}"
            )

    categories_present = {e["category"] for e in entries}
    missing = ALLOWED_CATEGORIES - categories_present
    if missing:
        raise ValueError(f"golden set 缺少類別：{sorted(missing)}（每類至少需一支）")


def load_golden_set(path: Path = GOLDEN_SET_PATH) -> List[Dict[str, Any]]:
    """讀取並驗證 golden_set.yaml。

    Raises:
        FileNotFoundError: 檔案不存在。
        ValueError: YAML 解析失敗或 schema 不合規（見 validate_golden_set）。
    """
    if not path.is_file():
        raise FileNotFoundError(f"golden set 設定檔不存在：{path}")

    with path.open("r", encoding="utf-8") as f:
        try:
            entries = yaml.safe_load(f)
        except yaml.YAMLError as e:
            raise ValueError(f"YAML 解析失敗（{path}）：{e}") from e

    validate_golden_set(entries)
    return entries


# ── 下載與 checksum 驗證（決策邏輯純函式 + 網路 I/O） ─────────────────────────


def video_local_path(entry: Dict[str, Any], videos_dir: Path = VIDEOS_DIR) -> Path:
    """golden set entry 對應的本機檔案路徑：<videos_dir>/<id><url 的副檔名>。"""
    suffix = Path(urlparse(entry["url"]).path).suffix or ".mp4"
    return videos_dir / f"{entry['id']}{suffix}"


def sha256_file(path: Path) -> str:
    """計算檔案的 sha256（十六進位字串）。"""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_local_file(entry: Dict[str, Any], videos_dir: Path = VIDEOS_DIR) -> bool:
    """檢查 entry 對應的本機檔案是否存在，且 size_bytes / sha256 皆與 golden set 記錄相符。"""
    path = video_local_path(entry, videos_dir)
    if not path.is_file():
        return False
    if path.stat().st_size != entry["size_bytes"]:
        return False
    return sha256_file(path) == entry["sha256"]


def _download_file(url: str, dest: Path) -> None:
    """把 url 的內容串流下載到 dest（stdlib-only，不引入新依賴）。

    部分來源（例如 test-videos.co.uk）的 WAF 會擋掉 urllib 預設的
    `Python-urllib/x.y` User-Agent，需帶一個常見瀏覽器 UA 字串才能正常下載。
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_suffix(dest.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; handbrake-agent-evals/1.0)"})
    try:
        with urllib.request.urlopen(request, timeout=120) as resp, open(tmp_path, "wb") as f:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
        tmp_path.replace(dest)
    finally:
        tmp_path.unlink(missing_ok=True)


def fetch_videos(
    entries: List[Dict[str, Any]],
    videos_dir: Path = VIDEOS_DIR,
    downloader=_download_file,
) -> Dict[str, str]:
    """下載 golden set 中缺少或 checksum 不符的影片。

    已存在且 checksum 相符者跳過（不重新下載）。下載後 checksum 不符時，依附錄 B 決議 6，
    **刪除檔案並中止**（拋出 SystemExit）——不留下混入不明來源的殘檔。

    Returns:
        {video_id: "skipped" | "downloaded"}。

    Raises:
        SystemExit: 任一影片下載後 checksum 不符。
    """
    status: Dict[str, str] = {}
    for entry in entries:
        dest = video_local_path(entry, videos_dir)
        if verify_local_file(entry, videos_dir):
            print(f"[Fetch] {entry['id']}：已存在且 checksum 相符，跳過")
            status[entry["id"]] = "skipped"
            continue

        print(f"[Fetch] {entry['id']}：下載中 ← {entry['url']}")
        try:
            downloader(entry["url"], dest)
        except (urllib.error.URLError, OSError) as e:
            raise SystemExit(f"[Fetch] {entry['id']} 下載失敗：{e}") from e

        if not verify_local_file(entry, videos_dir):
            dest.unlink(missing_ok=True)
            raise SystemExit(
                f"[Fetch] {entry['id']} 下載後 checksum 不符，已刪除檔案並中止。"
                f"請確認 golden_set.yaml 的 sha256 與來源 URL 是否仍一致。"
            )
        print(f"[Fetch] {entry['id']}：下載完成，checksum 驗證通過")
        status[entry["id"]] = "downloaded"
    return status


# ── 壓縮率計算：compute_compression_pct 已搬到 tools/quality.py（main.py 的雙目標迴圈
# 也需要它，避免 evals/ 與 main.py 各自維護一份），此處僅 re-export 供既有 import 相容。

# ── 檔名 sanitize（純函式，可測） ───────────────────────────────────────────


def sanitize_model_for_filename(model: str) -> str:
    """把 LiteLLM 模型字串轉成安全的檔名片段（用於 evals/results/<日期>-<model>.json）。"""
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", model)
    safe = safe.strip("_")
    return safe or "unknown-model"


# ── 聚合計算（純函式，可測） ─────────────────────────────────────────────


def build_aggregate(video_results: List[Dict[str, Any]], vmaf_threshold: float) -> Dict[str, Any]:
    """把逐支影片的結果彙整成附錄 A/B 要的決策數字。

    `early_exit`（見 `run_video_search`）自附錄 B 決議 7 起改為雙目標語意
    （VMAF ≥ vmaf_threshold **且** compression_pct ≥ size_target）。因此：
      - unmet_ratio / dual_qualified_ratio：雙目標語意，兩者互補（unmet = 1 - dual_qualified）。
      - vmaf_qualified_ratio：舊的單目標語意（任一輪 VMAF ≥ vmaf_threshold 即算，不看壓縮率），
        保留以便與雙目標推行前的既有基線對照，量化「只看 VMAF」與「雙目標」的差距。

    Args:
        video_results: 每個元素是一支影片的結果 dict，格式見 `run_video_search` 的回傳值
            （至少含 id、rounds、early_exit、fallback_count、elapsed_s；失敗的影片含 error）。
        vmaf_threshold: 判定「VMAF 達標」的門檻（未達標比例的分母排除失敗影片）。

    Returns:
        聚合結果 dict：evaluated_count、unmet_count、unmet_ratio、vmaf_qualified_ratio、
        dual_qualified_ratio、early_exit_compression_pct（{min,median,max,n} 或 None）、
        fallback_hit_videos、total_videos、baseline_invalidated、total_elapsed_s、failed。
    """
    evaluated = [v for v in video_results if not v.get("error")]
    failed = [v["id"] for v in video_results if v.get("error")]

    unmet = [v for v in evaluated if not v.get("early_exit")]
    unmet_ratio = (len(unmet) / len(evaluated)) if evaluated else None

    dual_qualified_count = sum(1 for v in evaluated if v.get("early_exit"))
    dual_qualified_ratio = (dual_qualified_count / len(evaluated)) if evaluated else None

    vmaf_qualified_count = sum(
        1 for v in evaluated if any(r.get("vmaf", 0) >= vmaf_threshold for r in (v.get("rounds") or []))
    )
    vmaf_qualified_ratio = (vmaf_qualified_count / len(evaluated)) if evaluated else None

    early_exit_compressions = [
        v["rounds"][-1]["compression_pct"] for v in evaluated if v.get("early_exit") and v.get("rounds")
    ]
    if early_exit_compressions:
        compression_dist: Optional[Dict[str, float]] = {
            "min": min(early_exit_compressions),
            "median": median(early_exit_compressions),
            "max": max(early_exit_compressions),
            "n": len(early_exit_compressions),
        }
    else:
        compression_dist = None

    fallback_hit_videos = sum(1 for v in video_results if v.get("fallback_count", 0) > 0)
    total_videos = len(video_results)
    total_elapsed_s = sum(v.get("elapsed_s", 0.0) for v in video_results)

    return {
        "evaluated_count": len(evaluated),
        "unmet_count": len(unmet),
        "unmet_ratio": unmet_ratio,
        "vmaf_qualified_ratio": vmaf_qualified_ratio,
        "dual_qualified_ratio": dual_qualified_ratio,
        "early_exit_compression_pct": compression_dist,
        "fallback_hit_videos": fallback_hit_videos,
        "total_videos": total_videos,
        "baseline_invalidated": fallback_hit_videos > 0,
        "total_elapsed_s": total_elapsed_s,
        "failed": failed,
    }


def build_pass_k_stats(repeats: List[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """從多次重複（--repeat N）的 video_results 計算 Pass^k 與 Pass@k（附錄 B / 計畫 §5）。

    影片集合以第一次重複出現的 id 為準（各次重複跑同一組已選定的影片，順序與數量一致）。
    單支影片在單次重複中「通過」定義為：該次重複沒有 error 且雙達標（early_exit=True）——
    與 build_aggregate 的 dual_qualified 語意一致。

    Args:
        repeats: 長度為 k 的清單，每個元素是一次完整跑批的 video_results（見 run_baseline）。

    Returns:
        {"pass_hat_k_ratio": Pass^k（每支影片 k 次全過才算 pass）,
         "pass_at_k_ratio": Pass@k（每支影片 k 次至少一次過即算 pass）,
         "k": len(repeats)}。
        repeats 為空或第一次重複沒有任何影片時，兩個比例皆為 None。
    """
    k = len(repeats)
    if not repeats or not repeats[0]:
        return {"pass_hat_k_ratio": None, "pass_at_k_ratio": None, "k": k}

    video_ids = [v["id"] for v in repeats[0]]

    def _passed(repeat: List[Dict[str, Any]], vid: str) -> bool:
        return any(v["id"] == vid and not v.get("error") and v.get("early_exit") for v in repeat)

    hat_k_pass = 0
    at_k_pass = 0
    for vid in video_ids:
        outcomes = [_passed(repeat, vid) for repeat in repeats]
        if all(outcomes):
            hat_k_pass += 1
        if any(outcomes):
            at_k_pass += 1

    total = len(video_ids)
    return {
        "pass_hat_k_ratio": hat_k_pass / total,
        "pass_at_k_ratio": at_k_pass / total,
        "k": k,
    }


def build_result_document(
    model: str,
    auto_loop_max: int,
    vmaf_threshold: float,
    preview_duration_s: int,
    video_results: List[Dict[str, Any]],
    size_target: float = DEFAULT_SIZE_TARGET,
    now: Optional[datetime] = None,
    repeats: Optional[List[List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """組成單次基線跑批的完整輸出文件（寫入 evals/results/*.json 的內容）。

    Args:
        video_results: 供舊語意聚合（unmet_ratio 等）使用的扁平化結果；`--repeat N` 時
            應為全部 N 次重複攤平後的清單（見 evals/run_baseline.py:main）。
        repeats: `--repeat N` 的每次重複各一組 video_results；None 或 N=1 時省略，
            此時 Pass^k/Pass@k 退化為 dual_qualified_ratio（附錄 B 決議）。
    """
    now = now or datetime.now()
    aggregate = build_aggregate(video_results, vmaf_threshold)

    if repeats and len(repeats) > 1:
        aggregate.update(build_pass_k_stats(repeats))
    else:
        dual = aggregate.get("dual_qualified_ratio")
        aggregate["pass_hat_k_ratio"] = dual
        aggregate["pass_at_k_ratio"] = dual
        aggregate["k"] = 1

    return {
        "model": model,
        "date": now.strftime("%Y-%m-%d %H:%M:%S"),
        "auto_loop_max": auto_loop_max,
        "vmaf_threshold": vmaf_threshold,
        "size_target": size_target,
        "preview_duration_s": preview_duration_s,
        "scope_note": SCOPE_NOTE,
        "videos": video_results,
        "repeats": repeats if repeats is not None else [video_results],
        "aggregate": aggregate,
    }


# ── summary.md 表格生成（純函式，可測） ─────────────────────────────────────


def render_summary_md(result_docs: List[Dict[str, Any]]) -> str:
    """把多次 run_baseline 的結果文件彙整成比較表格（summary.md 的完整內容）。

    Args:
        result_docs: 每個元素是 build_result_document() 的回傳值（或從 JSON 讀回的等價 dict）。
    """
    lines = [
        "# Phase B 基線評測結果彙整",
        "",
        f"> {SCOPE_NOTE}",
        "> fallback N > 0 的列代表該次基線混入了預設參數（CRF 23，AI 回應解析失敗時的 fallback），"
        "**該列基線作廢**，僅供除錯參考，不可作為 model swap 比較基準。",
        "",
        "| Model | 日期 | 未達標比例 | VMAF 達標比例(舊語意) | 雙達標比例 | Pass^k(k=N) | 早退壓縮率 min/median/max "
        "| Fallback N/M | 耗時(s) | 基線狀態 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]

    for doc in sorted(result_docs, key=lambda d: d.get("date", "")):
        agg = doc.get("aggregate", {})
        model = doc.get("model", "?")
        date = doc.get("date", "?")

        unmet = agg.get("unmet_ratio")
        unmet_str = f"{unmet:.1%}" if unmet is not None else "N/A"

        vmaf_qualified = agg.get("vmaf_qualified_ratio")
        vmaf_qualified_str = f"{vmaf_qualified:.1%}" if vmaf_qualified is not None else "N/A"

        dual_qualified = agg.get("dual_qualified_ratio")
        dual_qualified_str = f"{dual_qualified:.1%}" if dual_qualified is not None else "N/A"

        pass_hat_k = agg.get("pass_hat_k_ratio")
        k = agg.get("k", 1)
        pass_hat_k_str = f"{pass_hat_k:.1%} (k={k})" if pass_hat_k is not None else "N/A"

        dist = agg.get("early_exit_compression_pct")
        dist_str = f"{dist['min']:.1f}% / {dist['median']:.1f}% / {dist['max']:.1f}%" if dist else "N/A（無早退）"

        n = agg.get("fallback_hit_videos", 0)
        m = agg.get("total_videos", 0)
        elapsed = agg.get("total_elapsed_s", 0.0)
        status = "**作廢**（混入預設參數）" if agg.get("baseline_invalidated") else "有效"

        lines.append(
            f"| {model} | {date} | {unmet_str} | {vmaf_qualified_str} | {dual_qualified_str} | {pass_hat_k_str} "
            f"| {dist_str} | {n}/{m} | {elapsed:.0f} | {status} |"
        )

    lines.append("")
    return "\n".join(lines)


def regenerate_summary(results_dir: Path = RESULTS_DIR) -> str:
    """讀取 results_dir 下所有 *.json 結果檔，重新產生並寫入 summary.md。"""
    docs = []
    for p in sorted(results_dir.glob("*.json")):
        with p.open("r", encoding="utf-8") as f:
            docs.append(json.load(f))

    content = render_summary_md(docs)
    (results_dir / "summary.md").write_text(content, encoding="utf-8")
    return content


# ── 主流程：Phase 1 式參數搜尋迴圈（非純函式，含網路/轉碼/LLM 呼叫，不在單元測試範圍） ──


def _read_vmaf_feedback(vmaf_json_path: Optional[str]) -> Optional[Dict[str, Any]]:
    """讀取上一輪 vmaf.json 的 pooled_metrics，供下一輪 AI 分析當作反饋（仿 main.py _run_workflow）。"""
    if not vmaf_json_path:
        return None
    try:
        with open(vmaf_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("pooled_metrics")
    except Exception as e:
        print(f"[Baseline] 無法讀取 VMAF 反饋 {vmaf_json_path}：{e}")
        return None


def run_video_search(
    entry: Dict[str, Any],
    transcoder: VideoTranscoder,
    model: str,
    api_base: Optional[str],
    max_rounds: int,
    vmaf_threshold: float,
    preview_duration: int,
    vmaf_subsample: int,
    videos_dir: Path,
    scratch_dir: Path,
    size_target: float = DEFAULT_SIZE_TARGET,
) -> Dict[str, Any]:
    """對單支影片跑 Phase 1 式參數搜尋迴圈：preview 轉碼 + VMAF，讀回饋、記錄每輪候選。

    仿 main.py `_run_workflow` 的 Phase 1（見 main.py:310-380），但只跑 preview 迴圈，
    不執行 Phase 2 全片轉碼。轉碼與 VMAF 產生的暫存檔（preview 輸出、vmaf.json、params.json）
    全部寫入 scratch_dir，並在函式結束時清理，不污染 videos_dir。

    早退（early_exit）語意同 main.py 的雙目標判定（附錄 B 決議 7）：VMAF ≥ vmaf_threshold
    **且** compression_pct ≥ size_target 才算早退；只看 VMAF 的舊語意改由
    `build_aggregate` 的 `vmaf_qualified_ratio` 另外統計，不影響此處的 early_exit。
    """
    video_path = video_local_path(entry, videos_dir)
    original_info = get_video_info_ffprobe(str(video_path))
    original_bytes = video_path.stat().st_size
    original_duration_s = original_info.get("duration", 0.0)

    reset_fallback_count()
    rounds: List[Dict[str, Any]] = []
    current_vmaf_json: Optional[str] = None
    early_exit = False
    start = time.time()
    cleanup_paths: List[str] = []

    try:
        for round_idx in range(1, max_rounds + 1):
            loop_vmaf_feedback = _read_vmaf_feedback(current_vmaf_json)
            # 輸出容器固定用 .mp4：來源若是 webm（例如 vp8/vp9），沿用來源副檔名會讓 ffmpeg
            # 把 H.265 塞進 webm 容器，muxer 不支援直接失敗。
            round_output = scratch_dir / f"{entry['id']}_r{round_idx}_preview.mp4"
            round_start = time.time()

            result = (
                transcoder.process_video(
                    str(video_path),
                    output_path=str(round_output),
                    use_ffmpeg=True,
                    verify_quality=True,
                    quality_method="vmaf",
                    preview_mode=True,
                    preview_duration=preview_duration,
                    auto_confirm=True,
                    vmaf_feedback=loop_vmaf_feedback,
                    model=model,
                    vmaf_subsample=vmaf_subsample,
                    api_base=api_base,
                )
                or {}
            )
            round_elapsed = time.time() - round_start

            for key in ("output_path", "vmaf_json_path", "params_path"):
                p = result.get(key)
                if p:
                    cleanup_paths.append(p)

            vmaf_score = (result.get("quality_scores") or {}).get("vmaf", 0.0)
            output_path = result.get("output_path")
            preview_bytes = Path(output_path).stat().st_size if output_path and Path(output_path).exists() else 0
            preview_duration_actual = 0.0
            if output_path and Path(output_path).exists():
                try:
                    preview_duration_actual = get_video_info_ffprobe(output_path).get("duration", 0.0)
                except Exception:
                    preview_duration_actual = 0.0

            compression_pct = compute_compression_pct(
                original_bytes, original_duration_s, preview_bytes, preview_duration_actual
            )

            rounds.append(
                {
                    "round": round_idx,
                    "params": result.get("params"),
                    "vmaf": vmaf_score,
                    "preview_size_bytes": preview_bytes,
                    "compression_pct": compression_pct,
                    "elapsed_s": round_elapsed,
                }
            )

            current_vmaf_json = result.get("vmaf_json_path")

            if vmaf_score >= vmaf_threshold and compression_pct >= size_target:
                early_exit = True
                break
    finally:
        for p in cleanup_paths:
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:
                pass

    return {
        "id": entry["id"],
        "category": entry["category"],
        "rounds": rounds,
        "rounds_used": len(rounds),
        "early_exit": early_exit,
        "fallback_count": get_fallback_count(),
        "elapsed_s": time.time() - start,
        "error": None,
    }


def run_baseline(
    entries: List[Dict[str, Any]],
    model: str,
    api_base: Optional[str],
    max_rounds: int,
    vmaf_threshold: float,
    preview_duration: int,
    vmaf_subsample: int,
    videos_dir: Path = VIDEOS_DIR,
    size_target: float = DEFAULT_SIZE_TARGET,
) -> List[Dict[str, Any]]:
    """對多支影片依序跑 run_video_search；單支失敗記錄 error 後繼續，不中斷整批。"""
    transcoder = VideoTranscoder()
    video_results: List[Dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="hba-eval-") as scratch:
        scratch_dir = Path(scratch)
        for i, entry in enumerate(entries, 1):
            print(f"\n{'=' * 60}\n[Baseline] ({i}/{len(entries)}) {entry['id']}（{entry['category']}）\n{'=' * 60}")
            start = time.time()
            try:
                video_result = run_video_search(
                    entry,
                    transcoder,
                    model=model,
                    api_base=api_base,
                    max_rounds=max_rounds,
                    vmaf_threshold=vmaf_threshold,
                    preview_duration=preview_duration,
                    vmaf_subsample=vmaf_subsample,
                    videos_dir=videos_dir,
                    scratch_dir=scratch_dir,
                    size_target=size_target,
                )
            except Exception as e:
                print(f"[Baseline] {entry['id']} 失敗：{e}")
                video_result = {
                    "id": entry["id"],
                    "category": entry["category"],
                    "rounds": [],
                    "rounds_used": 0,
                    "early_exit": False,
                    "fallback_count": get_fallback_count(),
                    "elapsed_s": time.time() - start,
                    "error": str(e),
                }
            video_results.append(video_result)

    return video_results


# ── CLI 進入點 ───────────────────────────────────────────────────────────


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Phase B 基線評測：對 golden set 跑 Phase 1 式參數搜尋迴圈並彙整結果",
        prog="run_baseline.py",
    )
    parser.add_argument("--fetch", action="store_true", help="下載 golden set 中缺少或 checksum 不符的影片後結束")
    parser.add_argument("--config", metavar="CONFIG_YAML", help="provider 設定檔（同 hba 的 --config）")
    parser.add_argument("--model", metavar="MODEL", help="覆寫設定檔中的 model（provider 沿用設定檔）")
    parser.add_argument("--auto-loop", type=int, default=2, metavar="N", help="每支影片的 preview 迭代上限（預設 2）")
    parser.add_argument(
        "--vmaf-threshold",
        type=float,
        default=float(VMAF_GOOD_THRESHOLD),
        metavar="SCORE",
        help="VMAF 達標門檻（預設同 main.py 的 VMAF_GOOD_THRESHOLD）",
    )
    parser.add_argument(
        "--size-target",
        type=float,
        default=DEFAULT_SIZE_TARGET,
        metavar="PERCENT",
        help="壓縮率達標門檻，單位百分比（預設 30，同 main.py 的 --size-target）；"
        "早退改為雙目標判定：VMAF 與壓縮率須同時達標",
    )
    parser.add_argument(
        "--preview-duration",
        type=int,
        default=60,
        metavar="SECONDS",
        help="preview 時長（預設 60 秒；golden set 半數以上影片 ≥60 秒即為此設計）",
    )
    parser.add_argument("--vmaf-subsample", type=int, default=1, metavar="N", help="VMAF 取樣間隔（預設 1，逐幀精確）")
    parser.add_argument("--limit", type=int, default=None, metavar="N", help="只跑清單中前 N 支影片（煙霧測試用）")
    parser.add_argument("--videos", default=None, metavar="ID1,ID2", help="只跑指定 id（逗號分隔）")
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        metavar="N",
        help="同一組影片整批重複跑 N 次，用於計算 Pass^k/Pass@k（預設 1，即不重複）",
    )
    return parser


def _select_entries(entries: List[Dict[str, Any]], args: argparse.Namespace) -> List[Dict[str, Any]]:
    selected = entries
    if args.videos:
        wanted = {v.strip() for v in args.videos.split(",") if v.strip()}
        selected = [e for e in selected if e["id"] in wanted]
        missing = wanted - {e["id"] for e in selected}
        if missing:
            raise SystemExit(f"--videos 指定了不存在的 id：{sorted(missing)}")
    if args.limit is not None:
        selected = selected[: args.limit]
    return selected


def main(argv: Optional[List[str]] = None) -> None:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    entries = load_golden_set()

    if args.fetch:
        fetch_videos(entries)
        print("\n[Fetch] 全部完成")
        return

    # provider 解析放在任何影片處理之前，確保沒有設定時第一時間快速失敗
    # （而非跑到一半才在 LiteLLM 呼叫時炸開）。
    settings = load_provider_settings(args.config)
    try:
        model, api_base = resolve_llm(args.model, settings)
    except ValueError as e:
        parser.error(str(e))
        return  # pragma: no cover（parser.error 會 sys.exit，這行只為型別檢查器安心）

    selected = _select_entries(entries, args)
    if not selected:
        parser.error("沒有符合條件的影片可跑（檢查 --videos / --limit）")

    missing_local = [e["id"] for e in selected if not verify_local_file(e)]
    if missing_local:
        parser.error(
            f"以下影片尚未下載或 checksum 不符：{missing_local}；請先執行 `uv run evals/run_baseline.py --fetch`"
        )

    print(
        f"[Baseline] model={model}  auto_loop={args.auto_loop}  "
        f"vmaf_threshold={args.vmaf_threshold}  size_target={args.size_target}  repeat={args.repeat}"
    )
    print(f"[Baseline] 共 {len(selected)} 支影片：{[e['id'] for e in selected]}")

    # --repeat N：整批重複跑 N 次，每次呼叫 run_baseline 各自獨立（run_video_search 在每支
    # 影片開始前都會 reset_fallback_count，天然滿足「每次獨立 reset fallback」）。
    repeats: List[List[Dict[str, Any]]] = []
    for i in range(1, args.repeat + 1):
        if args.repeat > 1:
            print(f"\n{'#' * 60}\n[Baseline] Repeat {i}/{args.repeat}\n{'#' * 60}")
        repeats.append(
            run_baseline(
                selected,
                model=model,
                api_base=api_base,
                max_rounds=args.auto_loop,
                vmaf_threshold=args.vmaf_threshold,
                preview_duration=args.preview_duration,
                vmaf_subsample=args.vmaf_subsample,
                size_target=args.size_target,
            )
        )

    video_results = [v for run in repeats for v in run]

    doc = build_result_document(
        model=model,
        auto_loop_max=args.auto_loop,
        vmaf_threshold=args.vmaf_threshold,
        preview_duration_s=args.preview_duration,
        video_results=video_results,
        size_target=args.size_target,
        repeats=repeats,
    )

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    out_path = RESULTS_DIR / f"{now.strftime('%Y-%m-%d')}-{sanitize_model_for_filename(model)}.json"
    with out_path.open("w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    print(f"\n[Baseline] 結果已寫入：{out_path}")

    regenerate_summary()
    print(f"[Baseline] summary.md 已重新產生：{RESULTS_DIR / 'summary.md'}")

    agg = doc["aggregate"]
    print(f"\n{'=' * 60}")
    print("[Baseline] 完成")
    print(f"  已評估：{agg['evaluated_count']}  未雙達標比例：{agg['unmet_ratio']}")
    print(f"  VMAF 達標比例（舊語意）：{agg['vmaf_qualified_ratio']}  雙達標比例：{agg['dual_qualified_ratio']}")
    print(f"  Pass^k (k={agg['k']})：{agg['pass_hat_k_ratio']}  Pass@k：{agg['pass_at_k_ratio']}")
    print(f"  fallback 命中：{agg['fallback_hit_videos']}/{agg['total_videos']}")
    if agg["failed"]:
        print(f"  失敗影片：{agg['failed']}")
    if agg["baseline_invalidated"]:
        print("\n  ⚠️⚠️⚠️  fallback 命中 > 0 —— 本次基線作廢（混入預設參數，不是模型的真實基線）⚠️⚠️⚠️\n")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    main()
