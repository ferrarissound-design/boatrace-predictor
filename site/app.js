"use strict";
const BET_NAMES = { win: "単勝", place: "複勝", exacta: "2連単", quinella: "2連複", trifecta: "3連単" };
const $app = document.getElementById("app");
let TODAY = null;

if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js");

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const pct = (p, d = 1) => (p * 100).toFixed(d) + "%";
const waku = (n) => `<span class="waku w${n}">${n}</span>`;
const combo = (c) => c.split("-").map((n) => waku(n)).join("");
const fmtTime = (iso) => {
  if (!iso) return "-";
  const d = new Date(iso);
  return d.toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Tokyo" });
};

async function getJSON(path, source) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 20000);
  try {
    const r = await fetch(path, { cache: "no-cache", signal: controller.signal });
    if (!r.ok) throw new Error(path + " " + r.status);
    if (r.headers.get("X-Offline")) source.cached = true;
    return await r.json();
  } finally {
    clearTimeout(timeout);
  }
}

function deadlineDate(date, hhmm) {
  const [h, m] = hhmm.split(":").map(Number);
  return new Date(`${date}T${String(h % 24).padStart(2, "0")}:${String(m).padStart(2, "0")}:00+09:00`).getTime() + Math.floor(h / 24) * 864e5;
}

function setNav(name) {
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("on", a.dataset.nav === name));
}

function hitMark(r) {
  if (!r.result) return "";
  const h = r.result.hits;
  const parts = ["win", "exacta", "trifecta"].map((k) => `<span class="${h[k] ? "hit" : "miss"}">${BET_NAMES[k]}${h[k] ? "○" : "×"}</span>`);
  return `${combo(r.result.order)}<br>${parts.join(" ")}`;
}

// ---------------------------------------------------------------- 状態
const STATUS_MSG = {
  waiting: "番組表の公開を待っています",
  fetch_error: "データ取得に失敗しました。次回更新時に再試行します",
  parse_error: "データ取得に失敗しました。次回更新時に再試行します",
  no_races: "本日の開催はありません",
};
function statusBanner(T) {
  if (!T) return "";
  const msgs = [];
  const st = T.status || (T.no_races ? "no_races" : "ok");
  if (st !== "ok" && STATUS_MSG[st]) msgs.push(STATUS_MSG[st]);
  if (T.stale && T.venues && T.venues.length) msgs.push(`前回取得したデータを表示しています（${T.date.slice(5).replace("-", "/")}）`);
  return msgs.length ? `<div class="banner ${st === "no_races" ? "" : "warn"}">${msgs.map(esc).join("<br>")}</div>` : "";
}
const HOLD_MSG = "選手交代を検知しました。最新情報を取得できないため、予想を一時停止しています。";

// ---------------------------------------------------------------- トップ
function renderHome() {
  setNav("home");
  const T = TODAY;
  if (!T || !T.venues.length) {
    const st = T && (T.status || (T.no_races ? "no_races" : "ok"));
    $app.innerHTML = statusBanner(T) || `<div class="empty">${st === "no_races" ? "本日の開催はありません" : "予想データがまだありません"}</div>`;
    return;
  }
  const now = Date.now();
  const all = [];
  T.venues.forEach((v) => v.races.forEach((r) => all.push({ v, r, t: deadlineDate(T.date, r.deadline) })));
  const upcoming = all.filter((x) => x.t > now).sort((a, b) => a.t - b.t);
  const row = ({ v, r, t }, showVenue) => {
    const done = t <= now;
    const soon = !done && t - now < 30 * 60e3;
    const top = r.picks.trifecta[0];
    const pk = r.hold
      ? '<span class="tag hold">予想保留</span> <span class="sub">選手交代</span>'
      : !top ? "3連単なし"
      : `${r.live ? '<span class="tag live">直前</span> ' : ""}最有力 ${combo(top.combo)} <span class="sub">${pct(top.p)}</span>`;
    return `<a class="race-row ${showVenue ? "wide" : ""} ${done ? "done" : ""} ${soon ? "soon" : ""}" href="#/race/${v.jcd}/${r.rno}">
      <span class="rno">${showVenue ? esc(v.name) + " " : ""}${r.rno}R</span>
      <span class="dl">${r.deadline}</span>
      <span class="pk">${pk}</span>
      <span class="res">${done ? (r.result ? hitMark(r) : '<span class="sub">結果待ち</span>') : ""}</span>
    </a>`;
  };
  let h = statusBanner(T);
  if (upcoming.length && !T.stale) {
    h += `<h2>まもなく締切</h2><div class="card">${upcoming.slice(0, 6).map((x) => row(x, true)).join("")}</div>`;
  }
  h += `<h2>${T.date.replace(/-/g, "/")} 開催 ${T.venues.length}場</h2>`;
  // 場の順: 次の締切が近い場を上に、全レース終了の場は下に
  const nextOf = (v) => {
    const u = all.filter((x) => x.v === v && x.t > now).map((x) => x.t);
    return u.length ? Math.min(...u) : Infinity;
  };
  const venues = [...T.venues].sort((a, b) => nextOf(a) - nextOf(b));
  for (const v of venues) {
    const rows = all.filter((x) => x.v === v).sort((a, b) => {
      const ad = a.t <= now, bd = b.t <= now;
      if (ad !== bd) return ad ? 1 : -1; // 未締切を上、終了を下
      return ad ? b.t - a.t : a.t - b.t;
    });
    h += `<div class="card"><div class="venue-h"><span class="name">${esc(v.name)}</span>
      <span class="tag ${v.grade !== "一般" ? "g" : ""}">${esc(v.grade || "")}</span>
      <span class="sub">${esc(v.title)} ${v.day ? "第" + v.day + "日" : ""}</span></div>
      ${rows.map((x) => row(x, false)).join("")}</div>`;
  }
  $app.innerHTML = h;
}

// ---------------------------------------------------------------- レース詳細
function renderRace(jcd, rno) {
  setNav("");
  const v = TODAY && TODAY.venues.find((x) => x.jcd === +jcd);
  const r = v && v.races.find((x) => x.rno === +rno);
  if (!r) { $app.innerHTML = `<div class="empty">レースが見つかりません</div>`; return; }
  const boats = [...r.boats].sort((a, b) => a.waku - b.waku);
  const maxP = Math.max(...boats.map((b) => b.p));
  const w = r.weather;
  let h = `<a class="back" href="#/">← 今日の一覧</a>
  <div class="card"><div class="venue-h"><span class="name">${esc(v.name)} ${r.rno}R</span>
    <span class="tag">${esc(r.race_name)}</span><span class="tag">${r.distance}m</span>
    ${r.fixed_course ? '<span class="tag">進入固定</span>' : ""}</div>
    <div class="sub">${TODAY.date}　締切 ${r.deadline} ${Date.now() >= deadlineDate(TODAY.date, r.deadline) ? "（締切済み）" : ""}　${esc(v.title)}</div>
    <div class="sub">${r.live
      ? `<span class="tag live">直前情報を反映済み</span> ${fmtTime(r.live_at)} 取得${w ? `／${esc(w.weather || "")} 風${w.wind ?? "-"}m 波${w.wave ?? "-"}cm（${esc(w.as_of || "")}時点）` : ""}`
      : `<span class="tag">直前情報は未反映</span>（番組表だけの予想。展示が終わったレースから締切までに順に更新）`}</div>
    ${r.hold ? `<div class="banner warn" style="margin-top:6px">${esc(r.hold.reason || HOLD_MSG)}</div>` : ""}
    ${r.result ? `<div style="margin-top:6px">結果 ${combo(r.result.order)} ${r.result.trifecta_yen ? `3連単 ${r.result.trifecta_yen.toLocaleString()}円` : ""} ${esc(r.result.note || "")}</div>` : ""}
  </div>
  <div class="card"><table class="boats"><thead><tr>
    <th>枠</th><th>選手</th><th class="num">勝率<br>全国/当地</th><th class="num hide-s">モーター</th><th class="num">展示</th><th>1着確率</th>
  </tr></thead><tbody>`;
  for (const b of boats) {
    if (b.scratched) {
      h += `<tr class="scratched"><td>${waku(b.waku)}</td><td><div class="nm">${esc(b.name)}</div><div class="sub">${esc(b.cls)}</div></td>
        <td colspan="4" class="sub">欠場</td></tr><tr><td></td><td colspan="5"></td></tr>`;
      continue;
    }
    h += `<tr><td>${waku(b.waku)}${b.course && b.course !== b.waku ? `<div class="sub">${b.course}コ</div>` : ""}</td>
      <td><div class="nm">${esc(b.name)}${b.sub ? ' <span class="tag hold">交代</span>' : ""}</div><div class="sub">${esc(b.cls)} ${b.age ?? ""}歳 ${b.weight ?? ""}kg${b.sub ? `<br>交代前: ${esc(b.sub.from_name)}` : ""}</div></td>
      <td class="num">${b.nat_win?.toFixed(2) ?? "-"}<br><span class="sub">${b.loc_win?.toFixed(2) ?? "-"}</span></td>
      <td class="num hide-s">${b.motor_no ?? ""}<br><span class="sub">${b.motor_2r?.toFixed(1) ?? "-"}%</span></td>
      <td class="num">${b.exhibition ? b.exhibition.toFixed(2) : "-"}</td>
      <td>${r.hold ? '<span class="sub">保留</span>' : `<div class="bar"><i style="width:${(b.p / maxP) * 100}%"></i><b>${pct(b.p)}</b></div>`}</td></tr>
      <tr><td></td><td colspan="5" class="reasons">${!r.hold && b.reasons.length ? "根拠: " + b.reasons.map((x) => esc(x.f)).join("・") : ""}</td></tr>`;
  }
  h += `</tbody></table><div class="sub">モーター欄は「番号／2連率」。狭い画面では省略。</div></div>`;
  const list = (bt, items) => `<div class="card"><h3>${BET_NAMES[bt]}${r.result ? (r.result.hits[bt] ? ' <span class="hit">的中</span>' : ' <span class="miss">不的中</span>') : ""}</h3>
    ${items.map((x) => `<div class="pick"><span>${x.band ? `<span class="band ${x.band}">${x.band}</span>` : ""}<span class="c">${combo(x.combo)}</span></span><span>${pct(x.p)}</span></div>`).join("")}</div>`;
  if (r.hold) {
    h += `<div class="card sub">予想を一時停止しています。次回の更新で最新の出走表を取り直します。<br>参考: 朝の予想（番組表の選手で計算）は下の「朝の予想」。</div>`;
    h += morningCard(r);
    $app.innerHTML = h;
    return;
  }
  h += `<h2>おすすめ（確率の高い順）${r.live ? "・直前予想" : "・朝の予想"}</h2><div class="picks">
    ${list("win", r.picks.win)}${list("place", r.picks.place)}
    ${list("exacta", r.picks.exacta)}${list("quinella", r.picks.quinella)}</div>
    <div class="picks" style="margin-top:8px">${list("trifecta", r.picks.trifecta)}
    <div class="card sub">3連単の帯: 本命=8%以上、中穴=3〜8%、大穴=3%未満（120通りの平均は約0.8%）。<br>
    複勝の確率は2着以内に入る確率。<br>
    ${(r.live ? r.pred_live : r.pred_pre)?.places_model
      ? "着順別モデル使用。2着・3着は朝用モデルで計算し、先着艇によって確率が変わります。"
      : "Harville方式で1着確率から計算。"}</div></div>`;
  if (r.live) h += morningCard(r);
  $app.innerHTML = h;
}

// 朝の予想（直前予想で上書きせずに残しているもの）
function morningCard(r) {
  const pre = r.pred_pre;
  if (!pre) return "";
  const hp = r.result && r.result.hits_pre;
  const mark = (bt) => (hp ? (hp[bt] ? ' <span class="hit">的中</span>' : ' <span class="miss">不的中</span>') : "");
  const row = (x) => `<div class="pick"><span>${x.band ? `<span class="band ${x.band}">${x.band}</span>` : ""}<span class="c">${combo(x.combo)}</span></span><span>${pct(x.p)}</span></div>`;
  return `<h2>朝の予想（${pre.places_model ? "着順別モデル" : "Harville方式"}${pre.at ? "・" + fmtTime(pre.at) + " 作成" : ""}）</h2><div class="picks">
    <div class="card"><h3>単勝${mark("win")}</h3>${pre.picks.win.map(row).join("")}</div>
    <div class="card"><h3>2連単${mark("exacta")}</h3>${pre.picks.exacta.map(row).join("")}</div></div>
    <div class="picks" style="margin-top:8px"><div class="card"><h3>3連単${mark("trifecta")}</h3>${pre.picks.trifecta.map(row).join("")}</div></div>`;
}

// ---------------------------------------------------------------- 成績
const KEYS = Object.keys(BET_NAMES);
const zero = () => ({ races: 0, bets: Object.fromEntries(KEYS.map((k) => [k, { points: 0, hits: 0, ret: 0 }])) });
const addAgg = (o, a) => {
  if (!a) return;
  o.races += a.races;
  KEYS.forEach((k) => { ["points", "hits", "ret"].forEach((x) => (o.bets[k][x] += a.bets[k][x])); });
};
const addW1 = (o, a) => { if (a) { o.races += a.races; o.hits += a.hits; o.ret += a.ret; } };
function summarize(days) {
  // 旧形式の日（朝・直前の区別なし）は「表示していた予想」にだけ入る
  const s = { fin: zero(), pre: zero(), live: zero(), w1: { races: 0, hits: 0, ret: 0 },
    pp: zero(), pl: zero(), pw1: { races: 0, hits: 0, ret: 0 }, hold: 0 };
  days.forEach((d) => {
    addAgg(s.fin, { races: d.races, bets: d.bets });
    if (d.schema >= 2) {
      addAgg(s.pre, d.pred_pre); addAgg(s.live, d.pred_live); addW1(s.w1, d.waku1);
      addAgg(s.pp, d.paired.pre); addAgg(s.pl, d.paired.live); addW1(s.pw1, d.paired.waku1);
      s.hold += d.hold || 0;
    }
  });
  return s;
}
const hitRate = (a, k) => (a.races ? a.bets[k].hits / a.races : null);
const roiOf = (a, k) => (a.bets[k].points ? a.bets[k].ret / (a.bets[k].points * 100) : null);
const fmtP = (x) => (x == null ? "-" : pct(x));
function row(label, a) {
  return `<tr><td>${label}<div class="sub">${a.races}R</div></td>${KEYS.map((k) => {
    const roi = roiOf(a, k);
    return `<td class="num">${fmtP(hitRate(a, k))}<br><span class="sub ${roi != null && roi >= 1 ? "hit" : ""}">${fmtP(roi)}</span></td>`;
  }).join("")}</tr>`;
}
function w1row(label, w) {
  const cells = KEYS.map((k) => (k === "win"
    ? `<td class="num">${w.races ? pct(w.hits / w.races) : "-"}<br><span class="sub">${w.races ? pct(w.ret / (w.races * 100)) : "-"}</span></td>`
    : `<td class="num sub">-</td>`)).join("");
  return `<tr><td>${label}<div class="sub">${w.races}R</div></td>${cells}</tr>`;
}
function diffRow(a, b) {
  return `<tr><td>改善幅<div class="sub">直前−朝</div></td>${KEYS.map((k) => {
    const x = hitRate(b, k), y = hitRate(a, k);
    if (x == null || y == null) return `<td class="num">-</td>`;
    const d = (x - y) * 100;
    return `<td class="num ${d > 0 ? "hit" : d < 0 ? "miss" : ""}">${d >= 0 ? "+" : ""}${d.toFixed(1)}pt</td>`;
  }).join("")}</tr>`;
}
const head = () => `<thead><tr><th></th>${KEYS.map((k) => `<th class="num">${BET_NAMES[k]}</th>`).join("")}</tr></thead>`;
function block(title, days) {
  const s = summarize(days);
  let h = `<div class="card"><h3>${title}</h3><table class="stats">${head()}<tbody>
    ${row("表示した予想", s.fin)}
    ${s.pre.races ? row("朝予想", s.pre) : ""}
    ${s.live.races ? row("直前予想", s.live) : ""}
    ${s.w1.races ? w1row("1号艇の単勝", s.w1) : ""}
  </tbody></table>`;
  if (s.pp.races) {
    h += `<div class="sub" style="margin-top:8px">同じレースでの比較（朝予想と直前予想の両方があるレースだけ）</div>
    <table class="stats">${head()}<tbody>${row("朝予想", s.pp)}${row("直前予想", s.pl)}${w1row("1号艇の単勝", s.pw1)}${diffRow(s.pp, s.pl)}</tbody></table>`;
  }
  if (s.hold) h += `<div class="sub">予想保留 ${s.hold}R（直前予想の集計から除外）</div>`;
  return h + `</div>`;
}

let view = 0;
async function renderStats() {
  const id = ++view;
  setNav("stats");
  $app.innerHTML = '<div class="empty">読み込み中…</div>';
  const source = {};
  try {
    const idx = await getJSON("data/history/index.json", source);
    if (id !== view) return;
    if (!Array.isArray(idx.months)) throw new Error("Invalid history index");
    const months = await Promise.all(idx.months.map(m => getJSON(`data/history/${m}.json`, source)));
    if (id !== view) return;
    const notice = source.cached ? '<div class="banner warn">保存済みの成績を表示しています。最新の記録が含まれない場合があります。</div>' : "";
    $app.innerHTML = notice + (months.length ? statsHTML(months)
      : '<div class="empty">まだ成績の記録がありません（翌朝から記録されます）</div>');
  } catch {
    if (id !== view) return;
    $app.innerHTML = '<div class="empty" role="alert">成績を読み込めませんでした。<br><button id="retry">もう一度読み込む</button></div>';
    document.getElementById("retry").onclick = renderStats;
  }
}

function statsHTML(months) {
  const days = {};
  months.forEach((M) => Object.assign(days, M.days));
  const all = Object.values(days);
  let h = `<h2>成績（予想した買い目を100円ずつ買った場合）</h2>
    <div class="sub" style="padding:0 4px 6px">各欄の上が的中率（1点でも当たったレースの割合）、下が回収率。</div>`;
  h += block(`通算 ${all.length}日`, all);
  months.slice().reverse().forEach((M) => { h += block(`${M.month}`, Object.values(M.days)); });
  const dk = Object.keys(days).sort().reverse().slice(0, 31);
  h += `<div class="card"><h3>日別（直近31日・表示した予想）</h3><table class="stats">${head()}<tbody>${dk.map((d) => row(d.slice(5), summarize([days[d]]).fin)).join("")}</tbody></table></div>`;
  h += `<div class="sub" style="padding:0 4px">点数は単勝1・複勝1・2連単3・2連複3・3連単6点/レース。返還は100円戻りとして計算。
    「表示した予想」は締切時点で画面に出ていた予想（直前予想があればそれ）。朝予想・直前予想はそれぞれ作った時点の予想で、締切後に作り直したものは含まない。</div>`;
  return h;
}

// 起動と表示中の更新
let warning = "", loading = false;
function showFreshness() {
  const el = document.getElementById("updated");
  const ok = TODAY?.fetched_at || TODAY?.updated_at;
  const tried = TODAY?.attempted_at;
  const late = ok && Date.now() - Date.parse(ok) > 40 * 60e3;
  const msg = warning || (TODAY?.update_failed ? "一部の更新に失敗しました" :
    late ? "最終成功から40分以上経過" : "");
  el.textContent = [msg, TODAY && `最終成功 ${fmtTime(ok)}`, tried && `最終試行 ${fmtTime(tried)}`].filter(Boolean).join("　");
  el.classList.toggle("warn", !!msg || !!(TODAY?.status && !["ok", "no_races"].includes(TODAY.status)));
}

const page = () => location.hash.replace(/^#\/?/, "").split("/");
function renderToday() {
  const [name, venue, race] = page();
  if (name === "stats") return;
  if (name === "race") renderRace(venue, race);
  else renderHome();
}

async function load() {
  if (loading) return;
  loading = true;
  const source = {};
  try {
    const data = await getJSON("data/today.json", source);
    if (!Array.isArray(data?.venues)) throw new Error("Invalid races");
    TODAY = data;
    warning = source.cached ? "通信できないため保存済みデータを表示中" : "";
  } catch {
    warning = TODAY ? "取得失敗。前回のデータを表示中" : "データを読み込めませんでした";
  } finally {
    loading = false;
  }
  showFreshness();
  renderToday();
}

// 更新ボタン：公開済みのJSONをその場で読み直す（成績ページなら成績も）
async function reloadNow(btn) {
  if (btn) { btn.disabled = true; btn.textContent = "更新中…"; }
  try {
    await Promise.all([load(), page()[0] === "stats" ? renderStats() : null]);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "更新"; }
  }
}

function route() {
  ++view;
  if (page()[0] === "stats") renderStats();
  else renderToday();
  window.scrollTo(0, 0);
}

// 締切は端末の時計で毎分判定。公開JSONの再取得は5分ごと。
function tick() {
  if (document.visibilityState === "visible") {
    showFreshness();
    renderToday();
  }
  setTimeout(tick, 60000 - Date.now() % 60000);
}
window.addEventListener("hashchange", route);
const $reload = document.getElementById("reload");  // 古い index.html が残っていても動くように
if ($reload) $reload.addEventListener("click", () => reloadNow($reload));
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    renderToday();
    load();
  }
});
setInterval(() => { if (document.visibilityState === "visible") load(); }, 300000);
setTimeout(tick, 60000 - Date.now() % 60000);
if (page()[0] === "stats") renderStats();
load();
