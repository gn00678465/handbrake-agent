"""--provider flag：覆寫設定檔中的 provider（model 沿用設定檔或 --model）"""


def add_to(parser):
    parser.add_argument(
        "--provider",
        default=None,
        metavar="PROVIDER",
        help="覆寫設定檔中的 provider（model 沿用設定檔或 --model）",
    )
