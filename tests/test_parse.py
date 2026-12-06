"""番組表・競走成績の見出し（節タイトル・第N日）の読み取りのテスト。
行は 2026-12-06 の番組表（B）・2026-12-05 の競走成績（K）の実物と同じ並び。"""
from boatrace.parse import _title


def enc(lines):
    return [s.encode("cp932") for s in lines]


B_MIKUNI = [
    "ボートレース三　国   12月 6日  福井新聞社杯第３０回  第 1日",
    "",
    "                    ＊＊＊　番組表　＊＊＊",
    "",
    "          福井新聞社杯第３０回三国ボートレース大賞",
    "",
    "   第 1日          2026年12月 6日                  ボートレース三　国",
    "",
    "          －内容については主催者発行のものと照合して下さい－",
    "",
    "",
    "　１Ｒ  みくにあさイ          Ｈ１８００ｍ  電話投票締切予定08:51",
]

K_OMURA = [
    "大　村［成績］     12/ 5      ＰａｙＰａｙ銀行杯   第 3日",
    "",
    "                    ＊＊＊　競走成績　＊＊＊",
    "",
    "          ＰａｙＰａｙ銀行杯",
    "",
    "   第 3日          2026/12/ 5                             ボートレース大　村",
    "",
    "          －内容については主催者発行のものと照合して下さい－",
    "",
    "   ［払戻金］       ３連単           ３連複           ２連単         ２連複",
    "       1R  1-2-3     620    1-2-3     180    1-2     290    1-2     250",
]


def test_title_containing_boatrace():
    # 以前は「ボートレース」を含むタイトルを見出しとして捨て、1Rの行をタイトルにしていた
    assert _title(enc(B_MIKUNI)) == ("福井新聞社杯第30回三国ボートレース大賞", 1)


def test_results_file_title():
    assert _title(enc(K_OMURA)) == ("PayPay銀行杯", 3)


def test_race_line_is_never_a_title():
    lines = [l for l in B_MIKUNI if "大賞" not in l]
    assert _title(enc(lines)) == ("", 1)
    lines = [l for l in K_OMURA if "銀行杯" not in l or "成績" in l]
    assert _title(enc(lines))[0] == ""
