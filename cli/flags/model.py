"""--model flag：覆寫設定檔中的 model（provider 沿用設定檔）"""


def add_to(parser, default=None):
    parser.add_argument("--model", default=default, metavar="MODEL", help="覆寫設定檔中的 model（provider 沿用設定檔）")
