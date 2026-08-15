# `hba` CLI Help

```text
usage: main.py [-h] [--batch] [--config CONFIG_YAML] [--ffmpeg] [--no-verify]
               [--vmaf [N]] [--preview] [--preview-duration SECONDS] [--yes]
               [--vmaf-feedback VMAF_JSON] [--model MODEL]
               [--provider PROVIDER] [--auto-loop [N]] [--prompt TEXT]
               [--params-file PARAMS_JSON] [--vmaf-target SCORE]
               [--size-target PERCENT] [--min-vmaf-gain SCORE] [--version]
               [input]

AI 影片轉碼工具 (LiteLLM 版)

positional arguments:
  input                 輸入影片路徑或資料夾（搭配 --config + inputs: 時可省略）

options:
  -h, --help            show this help message and exit
  --batch               批次處理模式
  --config CONFIG_YAML  載入 YAML 設定檔，可指定共用 flag 設定與 inputs 批次清單；CLI flag
                        仍會覆寫檔案值
  --ffmpeg              使用 FFmpeg 而非 HandBrake
  --no-verify           停用品質驗證
  --vmaf [N]            啟用 VMAF 品質驗證。不帶數字=N=1（逐幀精確）；--vmaf 5 表示每 5 幀取樣，加速
                        ~5x，誤差 ±1-2 分。
  --preview             預覽模式：只轉換影片開頭部分（vmaf json 與 params 僅在此模式下保留）
  --preview-duration SECONDS
                        預覽模式的時長（秒，預設 30 秒）
  --yes, -y             自動確認執行轉碼，不需要手動輸入 y/n
  --vmaf-feedback VMAF_JSON
                        提供上次轉碼的 vmaf.json 路徑，讓 AI 依品質指標調整參數建議
  --model MODEL         覆寫設定檔中的 model（provider 沿用設定檔）
  --provider PROVIDER   覆寫設定檔中的 provider（model 沿用設定檔或 --model）
  --auto-loop [N]       自動連續執行 preview + vmaf 迭代。不帶數字時預設執行 3 次；--auto-loop 2
                        最多執行 2 次。
  --prompt, -p TEXT     使用者自訂的額外提示詞，會附加在 AI 分析 prompt 後面
  --params-file PARAMS_JSON
                        載入先前儲存的 params.json，略過 AI 分析直接使用指定參數
  --vmaf-target SCORE   達標所需的最低 VMAF 分數（預設 85）
  --size-target PERCENT
                        達標所需的最低壓縮率，單位百分比（預設 30）
  --min-vmaf-gain SCORE
                        連兩輪 VMAF 增益低於此值時提前結束迭代（預設 5）
  --version, -V         show program's version number and exit

範例:
  # 基本使用
  main.py video.mp4

  # 預覽模式（只轉換前 30 秒，儲存 vmaf json 與 params）
  main.py video.mp4 --preview --vmaf

  # 完整工作流程（自動迭代 + 轉檔 + 清理）
  main.py run video.mp4

  # 互動式建立 provider 設定檔
  main.py config init

  # 使用 FFmpeg + 預覽
  main.py video.mp4 --ffmpeg --preview

  # 批次處理 + 預覽模式
  main.py ./videos/ --batch --preview

  # 使用 YAML 設定檔（含 inputs 清單）
  main.py --config docs/example/config.example.yaml
        
```

## `--config` 補充說明

YAML 檔頂層 key 對應 CLI 長 flag（破折號改底線，例如 `--auto-loop` → `auto_loop`）。
`inputs:` 為批次清單，省略時搭配 CLI 上的 `input` 路徑使用。

優先序為「**CLI > 檔案 > 預設**」：CLI 顯式給定的 flag 永遠優先於檔案值；
不在白名單內的 key 會被忽略並印警告。

範例設定檔：[`docs/example/config.example.yaml`](example/config.example.yaml)

互斥規則：
- `--batch`（資料夾 glob）與 `--config` 內的 `inputs:` 不能同時使用，會直接報錯
- `--config` + CLI positional `input` 同時出現時，以 CLI 為準，忽略檔案的 `inputs:` 並印警告

`--config` 讀取的是**任務設定檔**（flags + inputs）。若要建立或診斷 `provider` / `model` /
`api_base` 這組 **LLM provider 設定**，請改用 `hba config` 子命令群，見
[`docs/hba_config_cli.md`](hba_config_cli.md)。
