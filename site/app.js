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

async function getJSON(path) {
  const r = await fetch(path, { cache: "no-cache" });
  if (!r.ok) throw new Error(path + " " + r.status);
  return r.json();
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

// ---------------------------------------------------------------- トップ
function renderHome() {
  setNav("home");
  const T = TODAY;
  if (!T || !T.venues.length) {
    $app.innerHTML = `<div class="empty">${T && T.no_races ? "今日は開催がありません" : "予想データがまだありません"}</div>`;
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
    return `<a class="race-row ${showVenue ? "wide" : ""} ${done ? "done" : ""} ${soon ? "soon" : ""}" href="#/race/${v.jcd}/${r.rno}">
      <span class="rno">${showVenue ? esc(v.name) + " " : ""}${r.rno}R</span>
      <span class="dl">${r.deadline}</span>
      <span class="pk">${r.live ? '<span class="tag live">直前</span> ' : ""}本命 ${combo(top.combo)} <span class="sub">${pct(top.p)}</span></span>
      <span class="res">${done ? (r.result ? hitMark(r) : '<span class="sub">結果待ち</span>') : ""}</span>
    </a>`;
  };
  let h = "";
  if (upcoming.length) {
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
    <div class="sub">締切 ${r.deadline}　${esc(v.title)}</div>
    <div class="sub">${r.live
      ? `<span class="tag live">直前情報を反映済み</span> ${fmtTime(r.live_at)} 取得${w ? `／${esc(w.weather || "")} 風${w.wind ?? "-"}m 波${w.wave ?? "-"}cm（${esc(w.as_of || "")}時点）` : ""}`
      : `<span class="tag">直前情報は未反映</span>（番組表だけの予想。展示が終わったレースから締切までに順に更新）`}</div>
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
      <td><div class="nm">${esc(b.name)}</div><div class="sub">${esc(b.cls)} ${b.age ?? ""}歳 ${b.weight ?? ""}kg</div></td>
      <td class="num">${b.nat_win?.toFixed(2) ?? "-"}<br><span class="sub">${b.loc_win?.toFixed(2) ?? "-"}</span></td>
      <td class="num hide-s">${b.motor_no ?? ""}<br><span class="sub">${b.motor_2r?.toFixed(1) ?? "-"}%</span></td>
      <td class="num">${b.exhibition ? b.exhibition.toFixed(2) : "-"}</td>
      <td><div class="bar"><i style="width:${(b.p / maxP) * 100}%"></i><b>${pct(b.p)}</b></div></td></tr>
      <tr><td></td><td colspan="5" class="reasons">${b.reasons.length ? "根拠: " + b.reasons.map((x) => esc(x.f)).join("・") : ""}</td></tr>`;
  }
  h += `</tbody></table><div class="sub">モーター欄は「番号／2連率」。狭い画面では省略。</div></div>`;
  const list = (bt, items) => `<div class="card"><h3>${BET_NAMES[bt]}${r.result ? (r.result.hits[bt] ? ' <span class="hit">的中</span>' : ' <span class="miss">不的中</span>') : ""}</h3>
    ${items.map((x) => `<div class="pick"><span>${x.band ? `<span class="band ${x.band}">${x.band}</span>` : ""}<span class="c">${combo(x.combo)}</span></span><span>${pct(x.p)}</span></div>`).join("")}</div>`;
  h += `<h2>おすすめ（確率の高い順）</h2><div class="picks">
    ${list("win", r.picks.win)}${list("place", r.picks.place)}
    ${list("exacta", r.picks.exacta)}${list("quinella", r.picks.quinella)}</div>
    <div class="picks" style="margin-top:8px">${list("trifecta", r.picks.trifecta)}
    <div class="card sub">3連単の帯: 本命=8%以上、中穴=3〜8%、大穴=3%未満（120通りの平均は約0.8%）。<br>
    複勝の確率は2着以内に入る確率。2連単以下はHarville方式で1着確率から計算。</div></div>`;
  $app.innerHTML = h;
}

// ---------------------------------------------------------------- 成績
async function renderStats() {
  setNav("stats");
  $app.innerHTML = `<div class="empty">読み込み中…</div>`;
  let idx;
  try { idx = await getJSON("data/history/index.json"); } catch { idx = { months: [] }; }
  if (!idx.months.length) { $app.innerHTML = `<div class="empty">まだ成績の記録がありません（翌朝から記録されます）</div>`; return; }
  const months = await Promise.all(idx.months.map((m) => getJSON(`data/history/${m}.json`)));
  const days = {};
  months.forEach((M) => Object.assign(days, M.days));
  const keys = Object.keys(BET_NAMES);
  const agg = (ds) => {
    const o = {}; keys.forEach((k) => (o[k] = { points: 0, hits: 0, ret: 0, races: 0 }));
    ds.forEach((d) => keys.forEach((k) => { const b = d.bets[k]; o[k].points += b.points; o[k].hits += b.hits; o[k].ret += b.ret; o[k].races += d.races; }));
    return o;
  };
  const tbl = (title, rows) => `<div class="card"><h3>${title}</h3><table class="stats"><thead><tr><th></th>
    ${keys.map((k) => `<th class="num">${BET_NAMES[k]}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>`;
  const line = (label, o) => `<tr><td>${label}<div class="sub">的中率<br>回収率<br>点数</div></td>${keys.map((k) => {
    const b = o[k]; const roi = b.points ? b.ret / (b.points * 100) : 0;
    return `<td class="num"><br>${b.races ? pct(b.hits / b.races) : "-"}<br><span class="${roi >= 1 ? "hit" : ""}">${b.points ? pct(roi) : "-"}</span><br>${b.points}</td>`;
  }).join("")}</tr>`;
  const all = Object.values(days);
  let h = `<h2>成績（予想した買い目を100円ずつ買った場合）</h2>`;
  h += tbl("通算", line(`${all.length}日 ${all.reduce((s, d) => s + d.races, 0)}R`, agg(all)));
  h += tbl("月別", months.slice().reverse().map((M) => line(M.month, agg(Object.values(M.days)))).join(""));
  const dk = Object.keys(days).sort().reverse().slice(0, 31);
  h += tbl("日別（直近31日）", dk.map((d) => line(d.slice(5), agg([days[d]]))).join(""));
  h += `<div class="sub" style="padding:0 4px">的中率は「レースのうち1点でも当たった割合」。点数は単勝1・複勝1・2連単3・2連複3・3連単6点/レース。返還は100円戻りとして計算。</div>`;
  $app.innerHTML = h;
}

// ---------------------------------------------------------------- 起動
async function load() {
  try {
    TODAY = await getJSON("data/today.json");
    document.getElementById("updated").textContent = `データ更新: ${fmtTime(TODAY.updated_at)}`;
  } catch (e) {
    document.getElementById("updated").textContent = "データを読み込めませんでした";
  }
}

function route() {
  const h = location.hash.replace(/^#\/?/, "").split("/");
  if (h[0] === "race") renderRace(h[1], h[2]);
  else if (h[0] === "stats") renderStats();
  else renderHome();
  window.scrollTo(0, 0);
}

window.addEventListener("hashchange", route);
document.addEventListener("visibilitychange", async () => {
  if (document.visibilityState === "visible") { await load(); if (!location.hash.startsWith("#/stats")) route(); }
});
load().then(route);
