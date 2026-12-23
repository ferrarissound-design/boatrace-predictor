"""公式ページの読み取り（boatrace.live）のテスト。ページの形を真似た最小限のHTMLを使う。"""
import pytest

from boatrace import live


def before_tbody(w, toban, ex=None, miss=False):
    exh = f'<td rowspan="4">{ex:.2f}</td>' if ex else '<td rowspan="4">&nbsp;</td>'
    return f'''<tbody class="is-fs12{' is-miss' if miss else ''}"><tr>
<td class="is-boatColor{w} is-fs14" rowspan="4">{w}</td>
<td rowspan="4"><a href="/owpc/pc/data/racersearch/profile?toban={toban}">x</a></td>
<td rowspan="2">{'' if miss else '52.0kg'}</td>{exh}<td rowspan="4">0.0</td>
</tr></tbody>'''


def start_rows(order):
    return "".join(f'<span class="table1_boatImage1Number is-type{w}">{w}</span>'
                   f'<span class="table1_boatImage1Time">.1{i}</span>' for i, w in enumerate(order))


def before_page(scratched=(), ready=True):
    body = "".join(before_tbody(w, 4000 + w, None if (w in scratched or not ready) else 6.8 + w / 100,
                                w in scratched) for w in range(1, 7))
    st = "スタート展示" + (start_rows([w for w in range(1, 7) if w not in scratched]) if ready else "")
    wx = ('<div class="weather1">水面気象情報 3R時点 <span class="weather1_bodyUnitLabelTitle">風速</span>'
          '<span class="weather1_bodyUnitLabelData">3m</span>'
          '<span class="weather1_bodyUnitLabelTitle">波高</span>'
          '<span class="weather1_bodyUnitLabelData">2cm</span></div>')
    return body + st + wx


def test_beforeinfo_ready():
    i = live.parse_beforeinfo(before_page())
    assert i["ready"]
    assert i["boats"][1]["toban"] == 4001 and i["boats"][1]["course"] == 1
    assert i["weather"]["wind"] == 3.0 and i["weather"]["wave"] == 2.0


def test_beforeinfo_not_ready():
    assert not live.parse_beforeinfo(before_page(ready=False))["ready"]


def test_beforeinfo_scratched():
    i = live.parse_beforeinfo(before_page(scratched=(2,)))
    assert i["ready"]                       # 欠場艇の展示が無くても出揃ったとみなす
    assert i["boats"][2]["scratched"] and not i["boats"][1]["scratched"]
    assert "course" not in i["boats"][2]


def racelist_tbody(w, toban, cls="A1", miss=False):
    z = "１２３４５６"[w - 1]
    return f'''<tbody class="{'is-miss ' if miss else ''}is-fs12"><tr>
<td class="is-boatColor{w} is-fs14" rowspan="4">{z}</td>
<td rowspan="4"><div class="is-fs11">{toban} / <span class="is-fColor1 ">{cls}</span> </div>
<div class="is-fs18 is-fBold"><a href="/x?toban={toban}">山田　太郎</a> </div>
<div class="is-fs11">東京/東京 <br />30歳/52.4kg </div></td>
<td class="is-lineH2" rowspan="4">F0 <br />L0 <br />0.15 </td>
<td class="is-lineH2" rowspan="4">6.44 <br />43.97 <br />64.66 </td>
<td class="is-lineH2" rowspan="4">7.17 <br />55.56 <br />66.67 </td>
<td class=" is-lineH2" rowspan="4">34 <br />40.12 <br />59.30 </td>
<td class=" is-lineH2" rowspan="4">74 <br />33.33 <br />77.78 </td>
</tr></tbody>'''


def test_racelist():
    s = "".join(racelist_tbody(w, 4000 + w, miss=(w == 6)) for w in range(1, 7))
    b = live.parse_racelist(s)
    assert set(b) == {1, 2, 3, 4, 5, 6}
    assert b[1] | {} == b[1]
    x = b[3]
    assert (x["toban"], x["cls"], x["name"], x["age"], x["weight"]) == (4003, "A1", "山田太郎", 30, 52)
    assert (x["nat_win"], x["nat_2r"], x["loc_win"], x["loc_2r"]) == (6.44, 43.97, 7.17, 55.56)
    assert (x["motor_no"], x["motor_2r"], x["boat_no"], x["boat_2r"]) == (34, 40.12, 74, 33.33)
    assert b[6]["scratched"] and not b[1]["scratched"]


def test_racelist_parse_error():
    with pytest.raises(live.ParseError):
        live.parse_racelist("<html>メンテナンス中</html>")
    with pytest.raises(live.ParseError):
        live.parse_racelist('<tbody class="is-fs12"><tr><td>壊れた行</td></tr></tbody>')


def test_beforeinfo_parse_error(monkeypatch):
    monkeypatch.setattr(live.http, "get", lambda url: "<html>想定外のページ</html>".encode())
    with pytest.raises(live.ParseError):
        live.beforeinfo("2026-12-06", 4, 1)


def test_beforeinfo_network_error(monkeypatch):
    def boom(url):
        raise ConnectionError("reset")
    monkeypatch.setattr(live.http, "get", boom)
    with pytest.raises(ConnectionError):
        live.beforeinfo("2026-12-06", 4, 1)


def test_missing_row_does_not_count_as_completed_exhibition():
    page = before_page().replace(before_tbody(4, 4004, 6.84), "")
    assert not live.parse_beforeinfo(page)["ready"]
