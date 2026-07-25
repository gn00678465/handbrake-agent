"""--vmaf-target / --size-target / --min-vmaf-gain flags：雙目標迴圈的門檻設定

三個門檻類數值皆抽成設定項（附錄 B 決議 5），不再硬編碼於 main.py 的迴圈邏輯中：
  --vmaf-target    達標所需的最低 VMAF 分數
  --size-target    達標所需的最低壓縮率（百分比）
  --min-vmaf-gain  連兩輪 VMAF 增益低於此值視為收益遞減，提前放棄迴圈
"""


def add_to(parser):
    parser.add_argument(
        "--vmaf-target",
        type=float,
        default=85,
        metavar="SCORE",
        help="達標所需的最低 VMAF 分數（預設 85）",
    )
    parser.add_argument(
        "--size-target",
        type=float,
        default=30,
        metavar="PERCENT",
        help="達標所需的最低壓縮率，單位百分比（預設 30）",
    )
    parser.add_argument(
        "--min-vmaf-gain",
        type=float,
        default=5,
        metavar="SCORE",
        help="連兩輪 VMAF 增益低於此值時提前結束迭代（預設 5）",
    )
