"use strict";
const BET_NAMES = { win: "単勝", place: "複勝", exacta: "2連単", quinella: "2連複", trifecta: "3連単" };
const $app = document.getElementById("app");
let TODAY = null;

const worker = navigator.serviceWorker;
const registered = worker?.register("sw.js").then(() => worker.ready).catch(() => null);

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const pct = (p, d = 1) => (p * 100).toFixed(d) + "%";
const waku = (n) => `<span class="waku w${n}">${n}</span>`;
const combo = (c) => c.split("-").map((n) => waku(n)).join("");
const fmtTime = (iso) => {
  if (!iso) return "-";
  const d = new Date(iso);
  return d.toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Tokyo" });
};

class MonthVersionError extends Error {}
async function getJSON(path, source, {version, cache = "no-cache"} = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 20000);
  try {
    const firstVisit = registered && !worker.controller;
    const r = await fetch(path, { cache, signal: controller.signal });
    if (!r.ok) throw new Error(path + " " + r.status);
    if (r.headers.get("X-Offline")) source.cached = true;
    if (r.headers.get("X-Older-Response")) source.older = source.cached = true;
    const bytes = firstVisit || version ? await r.arrayBuffer() : null;
    if (version) {
      // index は保存したファイル全体（空白・改行も含む）の SHA-256 を記録する。
      if (!globalThis.crypto?.subtle) {
        source.unverified = true;
      } else {
        const digest = await crypto.subtle.digest("SHA-256", bytes);
        const actual = Array.from(new Uint8Array(digest), x => x.toString(16).padStart(2,"0")).join("");
        if (actual !== version) throw new MonthVersionError(path);
      }
    }
    if (!bytes) return await r.json();
    const data = JSON.parse(new TextDecoder().decode(bytes));
    // 初回は SW が取得を仲介しない。表示を遅らせず、取得済みの内容を起動後に渡す。
    if (firstVisit) registered.then(reg => {
      reg?.active?.postMessage({type:"first-load", path, bytes}, [bytes]);
    }).catch(() => {});
    return data;
  } finally {
    clearTimeout(timeout);
  }
}

function deadlineDate(date, hhmm) {
  const [h, m] = hhmm.split(":").map(Number);
  return new Date(`${date}T${String(h % 24).padStart(2, "0")}:${String(m).padStart(2, "0")}:00+09:00`).getTime() + Math.floor(h / 24) * 864e5;
}

// ---------------------------------------------------------------- 買い目の方針（的中重視／期待値重視／回収率重視）
const MODE_KEY = "betMode";
const STEADY_P = 0.7; // 1着予測がこれ以上なら「堅実」
const validMode = (m) => ["value", "return"].includes(m) ? m : "hit";
function loadMode() {
  try { return validMode(localStorage.getItem(MODE_KEY)); }
  catch { return "hit"; }
}
let MODE = loadMode();
let FILTER = "all";
function setMode(m) {
  MODE = validMode(m);
  try { if (typeof localStorage !== "undefined") localStorage.setItem(MODE_KEY, MODE); } catch { /* 保存できなくても切り替えはする */ }
  renderToday();
}
function setFilter(f) {
  FILTER = ["open", "live", "pick"].includes(f) ? f : "all";
  renderToday();
}
function modeSwitch() {
  const b = (m, label) => `<button type="button" data-mode="${m}" class="${MODE === m ? "on" : ""}" aria-pressed="${MODE === m}">${label}</button>`;
  return `<div class="mode" role="group" aria-label="買い目の方針">${b("hit", "的中重視")}${b("value", "期待値重視")}${b("return", "回収率重視")}</div>`;
}
const topP = (r) => Math.max(0, ...r.boats.map((b) => b.p || 0));
const isSteady = (r) => !r.hold && topP(r) >= STEADY_P;
// 期待値重視の買い目（直前オッズが取れたレースだけ。null=まだ無い、全券種が空=見送り）
const valueOf = (r) => (r.hold ? null : (MODE === "return" ? r.return_picks : r.value_picks) ?? null);
const valueList = (vp) => Object.keys(BET_NAMES).flatMap((k) => (vp[k] || []).map((x) => ({ ...x, bt: k })));
const bestValue = (vp) => valueList(vp).reduce((m, x) => (!m || x.ev > m.ev ? x : m), null);
const hasPick = (r) => (MODE !== "hit" ? !!bestValue(valueOf(r) || {}) : isSteady(r));
const matchFilter = (r, done) => (
  FILTER === "open" ? !done :
  FILTER === "live" ? (!!r.live && !r.hold) :
  FILTER === "pick" ? hasPick(r) : true
);
function filterBar(all, now) {
  const nOpen = all.filter((x) => x.t > now).length;
  const nLive = all.filter((x) => x.r.live && !x.r.hold).length;
  const nPick = all.filter((x) => hasPick(x.r)).length;
  const pickLabel = MODE === "return" ? "候補あり" : MODE !== "hit" ? "妙味あり" : "堅実";
  const chip = (f, label) => `<button type="button" data-filter="${f}" class="chip ${FILTER === f ? "on" : ""}" aria-pressed="${FILTER === f}">${label}</button>`;
  return `<div class="filters" role="group" aria-label="レースの絞り込み">${chip("all", `すべて ${all.length}`)}${chip("open", `未締切 ${nOpen}`)}${chip("live", `直前済 ${nLive}`)}${chip("pick", `${pickLabel} ${nPick}`)}</div>`;
}
const evPct = (ev) => Math.round(ev * 100) + "%";
const fmtSt = (v) => (v == null ? "" : (v < 0 ? "F" + Math.abs(v).toFixed(2).replace(/^0/, "") : v.toFixed(2).replace(/^0/, "")));

function setNav(name) {
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("on", a.dataset.nav === name));
}

// 結果画面と一覧では締切前の最終公開版を使う。取得時の予想データは上書きしない。
function resultView(r) {
  const saved = r?.result?.published;
  if (!saved || saved.state === "same") return r;
  if (saved.state !== "snapshot") {
    const program_missing = saved.program_missing ?? r.program_missing;
    return {...r, noPublic:true, live:false, program_missing, hold:program_missing && r.program_missing ? r.hold : null,
      boats:[], pred_live:null, pred_pre:null,
      value_picks:null, return_picks:null};
  }
  const picks = Object.fromEntries(Object.entries(saved.hit).map(([kind,items])=>
    [kind,items.map(combo=>({combo}))]));
  const result = {...r.result, ...saved.scores};
  const boats = r.boats.map(b=>({...b,p:saved.p?.[b.waku-1]}));
  const prediction = {p:saved.p,confidence:saved.confidence,tri_v1:saved.tri_v1,win_blend_v1:saved.win_blend_v1};
  return {...r, result, boats, picks, live:saved.live, live_update_failed:false, hold:null, program_missing:false,
    pred_live:saved.live ? prediction : null, pred_pre:saved.live ? null : prediction,
    value_picks:saved.value_picks,return_picks:saved.return_picks,return_method:saved.return_method,
    odds_at:saved.odds_at,odds_updated:null};
}

function receiptLabel(r) {
  const receipt = r.result?.published;
  if (!receipt) return "";
  const time = receipt.at ? new Date(receipt.at).toLocaleTimeString("ja-JP",
    {hour:"2-digit",minute:"2-digit",second:"2-digit",timeZone:"Asia/Tokyo"}) : "";
  if (receipt.state === "missing") return "締切前の公開を確認できないため、的中判定はありません。";
  if (receipt.state === "held") return time+" 公開時は予想保留のため、的中判定はありません。";
  return "締切前の最終公開版　"+time+"（速報の着順で判定）";
}

// 取得版と異なる場合は、監査履歴にない倍率や推奨理由を補わない。
function archivedResult(v, r) {
  const header = `<div class="card"><h3>${esc(v.name)} ${r.rno}R　締切 ${esc(r.deadline)} ${r.cancelled ? "" : confidence(r)}</h3>
    ${r.cancelled ? "レース中止" : `結果 ${combo(r.result.order)} ${r.result.trifecta_yen ? "3連単 "+r.result.trifecta_yen.toLocaleString()+"円" : ""} ${esc(r.result.note)}
    <div class="sub">${receiptLabel(r)}</div>`}</div>` + (r.cancelled ? "" : reliabilityCard(r,TODAY?.reliability));
  if (r.noPublic || r.cancelled) return header;
  if (MODE !== "hit") {
    const vp = valueOf(r);
    return header + modeSwitch() + (vp ? valueSection(r) : '<div class="card sub">公開時の買い目はありません。</div>');
  }
  const list = Object.entries(BET_NAMES).map(([bt,name])=>{
    const picks = r.picks[bt];
    const mark = !picks.length ? "見送り" : r.result.hits[bt] ? "的中" : "不的中";
    return `<div class="card"><h3>${name}　${mark}</h3>
      <div class="tri-list">${picks.map(x=>`<span>${combo(x.combo)}</span>`).join("")}</div></div>`;
  }).join("");
  return header + modeSwitch() + triCard(r) + `<h2>公開した買い目・${r.live?"直前":"朝"}予想</h2>${list}`;
}

function hitMark(r) {
  if (!r.result) return "";
  if (r.noPublic || r.program_missing) return combo(r.result.order);
  const finish = `<span class="race-order">結果 ${combo(r.result.order)}</span>`;
  if (MODE !== "hit") {
    const vp = valueOf(r), h = (MODE === "return" ? r.result.hits_return : r.result.hits_value);
    if (!vp || !h) return finish;
    const bts = Object.keys(BET_NAMES).filter((k) => (vp[k] || []).length);
    if (!bts.length) return `${finish} <span class="sub">見送り</span>`;
    return `${finish} ${bts.map((k) => `<span class="${h[k] ? "hit" : "miss"}">${BET_NAMES[k]}${h[k] ? "○" : "×"}</span>`).join(" ")}`;
  }
  const h = r.result.hits;
  const parts = ["win", "exacta", "trifecta"].map((k) => `<span class="${h[k] ? "hit" : "miss"}">${BET_NAMES[k]}${h[k] ? "○" : "×"}</span>`);
  return `${finish} ${parts.join(" ")}`;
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
const programReason = r => esc(r.hold?.reason || "番組表の枠不足・重複");

// ---------------------------------------------------------------- トップ
function pendingResult(r) {
  if (r.result || r.cancelled) return "";
  return {multiple:"複数の的中組を確認中", invalid:"払戻情報を確認中",
    refund:"不成立・返還を確認中", special:"特払いを確認中"}[r.result_pending] || "";
}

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
  T.venues.forEach((v) => v.races.forEach((r) => all.push({ v, r:resultView(r), t: deadlineDate(T.date, r.deadline) })));
  const upcoming = all.filter((x) => x.t > now && matchFilter(x.r, false)).sort((a, b) => a.t - b.t);
  const row = ({ v, r, t }, showVenue) => {
    const done = t <= now;
    const soon = !done && t - now < 30 * 60e3;
    const age = staleRace(r,now);
    const pk = r.cancelled ? "レース中止" : r.program_missing
      ? `<span class="tag hold">予想保留</span> <span class="sub">${programReason(r)}</span>`
      : r.noPublic
      ? (r.result.published.state === "held" ? "公開時は保留" : "公開未確認")
      : r.hold
      ? '<span class="tag hold">予想保留</span> <span class="sub">選手交代</span>'
      : MODE !== "hit" ? valueLabel(r, done) : hitLabel(r);
    return `<a class="race-row ${showVenue ? "wide" : ""} ${done ? "done" : ""} ${soon ? "soon" : ""}" href="#/race/${v.jcd}/${r.rno}">
      <span class="rno">${showVenue ? esc(v.name) + " " : ""}${r.rno}R</span>
      <span class="dl">${r.deadline}${r.program_deadline && r.program_deadline !== r.deadline ? '<br><span class="tag hold">変更</span>' : ""}</span>
      <span class="pk">${r.live_update_failed && !done ? '<span class="tag hold">更新失敗</span> ' : ""}${confidence(r)}${pk}</span>
      <span class="res">${done && !r.cancelled ? (r.result ? hitMark(r) : `<span class="sub">${pendingResult(r) || "結果待ち"}</span>`) : ""}</span>
      ${age ? `<span class="tag hold age">${age}</span>` : ""}
    </a>`;
  };
  let h = statusBanner(T) + modeSwitch() + filterBar(all, now);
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
  let shown = 0;
  for (const v of venues) {
    const rows = all.filter((x) => x.v === v && matchFilter(x.r, x.t <= now)).sort((a, b) => {
      const ad = a.t <= now, bd = b.t <= now;
      if (ad !== bd) return ad ? 1 : -1; // 未締切を上、終了を下
      return ad ? b.t - a.t : a.t - b.t;
    });
    if (!rows.length) continue;
    shown += rows.length;
    h += `<div class="card"><div class="venue-h"><span class="name">${esc(v.name)}</span>
      <span class="tag ${v.grade !== "一般" ? "g" : ""}">${esc(v.grade || "")}</span>
      <span class="sub">${esc(v.title)} ${v.day ? "第" + v.day + "日" : ""}</span></div>
      ${rows.map((x) => row(x, false)).join("")}</div>`;
  }
  if (!shown) h += `<div class="empty">条件に合うレースはありません</div>`;
  $app.innerHTML = h;
}

const triMethods = {prob:"予測確率順", blend:"確率とオッズを併用", market:"6点内の人気順"};
const triRisk = {low:"低", mid:"中", high:"高"};

function expansionDetail(plan, order) {
  if (plan.action !== 6 || !plan.expansion) return "";
  const three = plan.options[plan.method];
  const added = plan.six.filter(c => !three.includes(c));
  const {n, days, yen, limited} = plan.expansion;
  const past = n ? `${days}日・${n}Rで追加分の回収率は${pct(yen/(300*n))}` : "対象履歴なし";
  const comparison = limited
    ? `比較用の抑制案は${plan.reduced === 3 ? "3点" : "見送り"}です。`
    : "比較用の抑制案も6点です。";
  const mark = order && added.includes(order) ? ' <span class="hit">追加分で的中</span>' : "";
  const group = (name, items) => `<div class="sub">${name}</div><div class="tri-list">${items.map(c => `<span>${combo(c)}</span>`).join("")}</div>`;
  return group("選抜3点", three) + group("追加3点（計6点）" + mark, added) +
    `<div class="sub">直近30日の全国集計（前日まで）　${past}。${comparison}</div>`;
}

function expansionStats(data, headers, summary) {
  const compared = data.filter(x => x.scores.reduced);
  if (!compared.length) return "";
  const expanded = compared.filter(x => x.scores.extra);
  const changed = compared.filter(x => x.scores.auto[0] !== x.scores.reduced[0]);
  const saved = changed.reduce((s,x) => s + 100*(6-x.scores.reduced[0]), 0);
  const lost = changed.reduce((s,x) => s + x.scores.auto[1] - x.scores.reduced[1], 0);
  return `<details><summary>6点に増やした効果と抑制案の比較</summary>
    ${expanded.length ? `<p class="sub">6点を選んだ${expanded.length}Rの内訳。追加3点は6点のうち選抜3点を除いた組です。</p>
    ${accuracyTable(headers,[summary("選抜3点","selected",expanded),summary("追加3点","extra",expanded),summary("計6点","six",expanded)])}` : '<p class="sub">まだ6点判定がありません。</p>'}
    <p class="sub">前日までの30日間に全国で5日以上・60R以上の通常決着があり、追加分の回収率が100%未満なら、比較用に3点（合計確率24%未満は見送り）で試算します。自動判定は変更しません。</p>
    ${accuracyTable(headers,[summary("現行","auto",compared),summary("抑制案","reduced",compared)])}
    <p class="sub">比較開始後の${compared.length}R中、判定の違いは${changed.length}R。購入額の減少 ${saved.toLocaleString()}円、払戻の減少 ${lost.toLocaleString()}円、収支差 ${money(saved-lost)}。対象Rは見送りを除いた件数です。</p>
  </details>`;
}

function triCard(r) {
  if (MODE !== "hit" || r.hold || r.live_update_failed) return "";
  const prediction = r.live ? r.pred_live : r.pred_pre;
  const plan = prediction?.tri_v1;
  const risk = plan || prediction?.tri_risk;
  if (!risk) return "";
  const names = {wide:"6点の合計確率が32%未満", open:"1着の最高確率が40%未満", split:"本命艇の確率差が15ポイント以上"};
  const flags = risk.flags.map(f => names[f]).join("、");
  if (!plan) return `<div class="card tri-plan">3連単の波乱リスク　${triRisk[risk.risk]}
    <div class="sub">上位6点の合計確率 ${pct(risk.mass)}　${esc(flags)}<br>点数の自動判定には6点分の直前オッズが必要です。</div></div>`;
  const reasons = {
    risk:flags,
    price:"的中しても購入額を下回る組があります",
    thin:"3点・6点とも合計確率が選択基準に届きません",
    focus:"選んだ3点の合計確率は" + pct(plan.mass-plan.extra),
    expand:"3点を追加すると合計確率が" + (100*plan.extra).toFixed(1) + "ポイント上がります"
  };
  const source = {default:"標準方式",global:"全国の成績で変更",venue:"この場の成績で変更"};
  const choices = plan.action === 6 ? plan.six : plan.action === 3 ? plan.options[plan.method] : [];
  const order = r.result?.order;
  const mark = order && choices.length ? (choices.includes(order) ? ' <span class="hit">的中</span>' : ' <span class="miss">不的中</span>') : "";
  return `<div class="card tri-plan">
    <h3>3連単の自動判定　${plan.action ? plan.action+"点" : "見送り"}${mark} <span class="tag">検証中</span></h3>
    ${expansionDetail(plan, order) || `<div class="tri-list">${choices.map(c => `<span>${combo(c)}</span>`).join("")}</div>`}
    <span class="tag ${plan.risk === "high" ? "hold" : ""}">波乱リスク ${triRisk[plan.risk]}</span> ${esc(reasons[plan.reason])}
    <details><summary>6点の合計確率 ${pct(plan.mass)} ・ 判定の根拠</summary>
    <div class="sub">波乱は上位6点が外れるリスクです。高い場合は見送ります。6点の合計40%以上かつ追加分16%以上なら6点、条件を満たさず3点の合計が24%以上なら3点を検討します。取得時の最低オッズが点数を下回る案は除きます。<br>
    3点の選び方は「${triMethods[plan.method]}」（${source[plan.scope]}）。過去90日の比較対象はこの場${plan.local_n}件、全国${plan.total_n}件。差が小さい時は標準方式を使います。<br>
    下の候補と重複します。成績は別集計で、収益性は未確認です。</div></details></div>`;
}

function triStats(days) {
  const data = days.flatMap(d => (d.list || []).map(r => r.tri_v1).filter(Boolean));
  if (!data.length) return "";
  const summary = (label, key, records=data) => {
    let races=0, hits=0, points=0, yen=0;
    for (const record of records) {
      const [n,paid,hit] = record.scores[key];
      if (!n) continue;
      races++; points+=n; yen+=paid; hits+=hit;
    }
    return [label,races,hits,races?pct(hits/races):"－",points,points?reviewRate(yen/points):"－",money(yen-100*points)];
  };
  const headers = ["方式","対象R","的中","的中率","点数","回収率","収支"];
  const bought = data.filter(x => x.scores.auto[0]);
  const auto3 = bought.filter(x => x.scores.auto[0] === 3).length;
  const byRisk = Object.entries(triRisk).map(([key,label]) => {
    const group = data.filter(x=>x.regular && x.risk===key);
    const missed = group.filter(x=>!x.scores.six[2]).length;
    return [label,group.length,missed,group.length?pct(missed/group.length):"－"];
  });
  return `<div class="card"><h3>3連単の点数別成績・締切前の公開版</h3>
    <div class="sub">${data.length}R中、自動判定は3点 ${auto3}R、6点 ${bought.length-auto3}R、見送り ${data.length-bought.length}R。各100円。的中率の分母から見送りを除きます。</div>
    ${accuracyTable(headers,[summary("選抜3点","selected"),summary("上位6点","six"),summary("自動（検証中）","auto")])}
    ${expansionStats(data,headers,summary)}
    <details><summary>同じレースで比較・波乱判定の結果</summary>
    <p class="sub">自動判定で見送らなかったレースだけで比較</p>
    ${accuracyTable(headers,[summary("選抜3点","selected",bought),summary("上位6点","six",bought),summary("自動","auto",bought)])}
    <p class="sub">3点の選び方を全対象で比較。場別の方式を採用したのは${data.filter(x=>x.scope==="venue").length}Rです。</p>
    ${accuracyTable(headers,Object.entries(triMethods).map(([key,label])=>summary(label,key)))}
    <p class="sub">波乱リスク別に上位6点が外れた割合を確認します。返還・同着・特払いなどを除きます。</p>
    ${accuracyTable(["リスク","対象R","不的中","不的中率"],byRisk)}
    <div class="sub">直前オッズが6点そろい、締切前に公開が確認できた最終版のみ集計。通常の成績に加算しません。</div></details></div>`;
}


function threePickCard(r) {
  const selected = r.pred_live?.shortlist;
  if (!r.live || r.hold || r.live_update_failed || selected?.length !== 3 || MODE !== "hit") return "";
  const order = r.result?.order;
  const mark = order ? (selected.includes(order) ? ' <span class="hit">的中</span>' : ' <span class="miss">不的中</span>') : "";
  return `<div class="card" style="margin-top:8px"><h3>3連単を3点に絞る場合${mark}</h3>
    <div style="display:flex;flex-wrap:wrap;gap:12px">${selected.map(c => `<span>${combo(c)}</span>`).join("")}</div>
    <div class="sub">選択方法は「${r.pred_live.tri_v1 ? triMethods[r.pred_live.tri_v1.method] : "確率とオッズを併用"}」です。${r.pred_live.tri_v1 ? "自動判定とは別に集計します。" : "通常成績は6点で集計します。"}</div></div>`;
}

function hitLabel(r) {
  const top = r.picks.trifecta[0];
  const prediction = r.live ? r.pred_live : r.pred_pre;
  const steady = (prediction?.tri_v1 || prediction?.tri_risk)?.risk === "high" ? '<span class="tag hold">3連単 波乱注意</span> ' : isSteady(r) ? '<span class="tag steady">堅実</span> ' : "";
  if (!top) return steady + "3連単なし";
  return `${steady}${r.live ? '<span class="tag live">直前</span> ' : ""}<span class="race-pick">最有力 ${combo(top.combo)} ${top.p == null ? "" : `<span class="sub">${pct(top.p)}</span>`}</span>`;
}
// 一覧の1行に出す予想（期待値重視）: 期待値が一番高い買い目、無ければ見送り
function valueLabel(r, done = false) {
  const vp = valueOf(r);
  if (!vp && MODE === "return" && r.value_picks) return '<span class="sub">補正記録なし</span>';
  if (!vp) return `<span class="sub">${done ? "期待値の記録なし" : r.live ? "オッズ未取得" : "直前オッズ待ち"}</span>`;
  const best = bestValue(vp);
  if (!best) return '<span class="tag skip">妙味なし（見送り）</span>';
  return `<span class="tag ev">${MODE === "return" ? "補正後" : "期待値"}${evPct(best.ev)}</span> <span class="race-pick">${BET_NAMES[best.bt]} ${combo(best.combo)}</span>`;
}

// ---------------------------------------------------------------- レース詳細
function motorCard(boats) {
  const active = boats.filter(b => !b.scratched);
  if (!active.some(b => b.motor_form)) return "";
  const rate = pair => pair?.[1] ? `${pct(pair[0] / pair[1], 0)}<br><span class="sub">${pair[0]}/${pair[1]}走</span>` : "－";
  return `<details class="card"><summary>モーターの直近成績</summary>
    <table class="boats"><thead><tr><th>枠</th><th>番号</th><th class="num">7日</th><th class="num">30日</th><th class="num">機力の変化</th></tr></thead>
    <tbody>${active.map(b => {
      const m = b.motor_form, t = m?.trend;
      const change = t == null ? "－" : `${t > 0 ? "+" : ""}${t.toFixed(2)}`;
      return `<tr><td>${waku(b.waku)}</td><td>${esc(b.motor_no)}</td><td class="num">${rate(m?.week)}</td>
        <td class="num">${rate(m?.month)}</td><td class="num">${change}</td></tr>`;
    }).join("")}</tbody></table>
    <div class="sub">前日までに集計できた完走分の2連率と、2着以内の回数／出走数。交換時期は推定です。<br>
    機力の変化は選手の全国勝率と進入を考慮した着順の伸びを、直近7日とその前の23日で比較した推定値です。プラスは上向き。どちらかが2走未満なら「－」です。</div></details>`;
}

const GRADES = ["S", "A", "B", "C"];
function confidence(r) {
  const g = (r.live ? r.pred_live : r.pred_pre)?.confidence;
  return !r.hold && GRADES.includes(g) ? `<span class="rank rank-${g}" title="単勝1番手の信頼度">単勝 ${g}</span>` : "";
}

function venueCard(r) {
  if (r.hold) return "";
  const local = r.boats.some(b => b.sub || b.scratched) ? null : r.pred_pre?.local;
  const wind = r.pred_live?.wind_model;
  if (!local && !wind) return "";
  const tide = local?.tide;
  const name = ["逃げ", "差し", "まくり", "まくり差し"];
  const body = (local?.p || wind?.p || []).map((_, i) => {
    const counts = local?.counts[i];
    const best = counts ? Math.max(...counts.slice(1)) : 0;
    return `<tr><td>${waku(i+1)}</td><td>${local ? pct(local.p[i]) : "－"}</td><td>${wind?.p ? pct(wind.p[i]) : "－"}</td>
      <td>${best ? name[counts.slice(1).indexOf(best)] + " " + best + "/" + counts[0] : "－"}</td></tr>`;
  }).join("");
  return `<details class="card scenario"><summary>場別予測と得意戦法${tide ? "　" + esc(tide.phase) : ""}</summary>
    ${tide ? `<div class="sub"><a href="https://www.data.jma.go.jp/kaiyou/db/tide/suisan/index.php">気象庁「潮位表」</a>を加工・${esc(tide.port)}地点の予測　${esc(tide.phase)}（締切に最も近い正時）。場内の実測値ではありません。</div>` : ""}
    ${wind ? `<div class="sub">風向コード ${Number(wind.code)}・同場の記録 ${wind.n}件${wind.p ? "" : "（20件から補正）"}</div>` : ""}
    ${body ? `<table><thead><tr><th>枠</th><th>朝・場別</th><th>直前・風向</th><th>最多戦法</th></tr></thead><tbody>${body}</tbody></table>` : ""}
    <div class="sub">1着確率の参考値。買い目には未反映です。最多戦法は選手の同じ枠区分（1、2〜4、5〜6）での決まり手別勝利数／出走数です。</div></details>`;
}

function oddsCard(r) {
  const history = r.odds_history;
  if (r.hold || !history?.length) return "";
  const keys = new Map();
  for (const snap of history) for (const [bt, group] of Object.entries(snap.quotes)) {
    for (const c of Object.keys(group)) keys.set(bt + "/" + c, [bt,c]);
  }
  const rows = [...keys.values()].map(([bt,c]) => {
    const values = history.map(s => s.quotes[bt]?.[c]);
    const dated = values.filter(v => v > 0);
    const change = dated.length >= 2 ? dated.at(-1) / dated[0] - 1 : null;
    const risk = r.drop_risk?.[bt]?.[c];
    const text = change == null ? "－" : (change > 0 ? "+" : "") + pct(change,0);
    return {change, html:`<tr><td>${esc(BET_NAMES[bt])}<br>${esc(c)}</td>
      ${values.map(v => `<td class="num">${v?.toFixed(1) ?? "－"}</td>`).join("")}
      <td class="num ${change != null && change <= -.1999999 ? "miss" : ""}">${text}</td>
      <td class="num">${risk ? pct(risk[1]/risk[0],0) + "<br>" + risk[0] + "件" : "－"}</td></tr>`};
  }).sort((a,b) => (a.change ?? Infinity) - (b.change ?? Infinity));
  if (!rows.length) return "";
  return `<details class="card scenario"><summary>オッズ推移　${history.length}回取得</summary>
    <div class="odds-scroll"><table><thead><tr><th>組番</th>${history.map(s => `<th>${esc(s.at.slice(11,16))}</th>`).join("")}<th>変化</th><th>急落率</th></tr></thead>
    <tbody>${rows.map(o => o.html).join("")}</tbody></table></div>
    <div class="sub">締切前に取得した候補のオッズ（倍）。変化は記録した最初と最後の比較です。急落率は同じ券種・初回オッズ帯・残り時間帯で20%以上下がった割合。過去30件以上で表示します。確定オッズは含みません。</div></details>`;
}

function confidenceStats(s) {
  const table = groups => {
    const rows = GRADES.filter(g => groups[g].races).map(g => row(g, groups[g]));
    return rows.length ? `<table class="stats">${head()}<tbody>${rows.join("")}</tbody></table>` : "";
  };
  const pre = table(s.publicGrades.pre), live = table(s.publicGrades.live);
  const reference = table(s.grades);
  const extra = Object.entries(s.compare).map(([kind,[n,a,b,pa,pb]]) =>
    `<p class="sub">${kind === "venue" ? "朝 → 場別" : "直前 → 風向補正"}（単勝・${n}R）<br>的中率 ${pct(a/n)} → ${pct(b/n)}　回収率 ${pct(pa/(n*100))} → ${pct(pb/(n*100))}</p>`);
  if (!pre && !live && !reference && !extra.length) return "";
  return `<details class="scenario"><summary>信頼度別成績と参考予測の比較</summary>
    <div class="sub">単勝1番手の確率を75%、60%、45%でS〜Cに分け、比較予測と1番手が異なる場合は1段階下げます。比較なしでは最高A。見込み利益のランクではありません。</div>
    <h4>締切前の最終公開版</h4>
    <div class="sub">保留と公開版のランク未記録分は除きます。</div>
    <p>朝予想${pre ? "" : "　集計待ち"}</p>${pre}
    <p>直前予想${live ? "" : "　集計待ち"}</p>${live}
    ${reference || extra.length ? `<h4>参考・取得版（未公開を含む）</h4>${reference}${extra.join("")}` : ""}</details>`;
}

function scenarioCard(r) {
  const trial = r.pred_pre?.scenario;
  if (!trial?.methods?.length || r.hold || r.boats.some(b => b.sub || b.scratched)) return "";
  const ranked = [...trial.methods].sort((a,b) => b.p - a.p);
  return `<details class="card scenario"><summary>朝の展開予測　${esc(ranked[0].name)} ${pct(ranked[0].p)}</summary>
    <div class="sub">決まり手ごとの予測確率と、その展開で最も勝つ可能性が高い枠</div>
    ${ranked.map(m => `<div class="scenario-row"><span>${esc(m.name)}</span>
      <meter min="0" max="1" value="${Number(m.p)}" aria-label="${esc(m.name)}"></meter>
      <b>${pct(m.p)}</b><span>${m.lane ? waku(m.lane) : "－"}</span></div>`).join("")}
    <div class="sub">朝の番組と過去の成績から6艇の組み合わせを分析。展示情報は含みません。検証中のため買い目には未反映です。学習は${esc(trial.through)}まで。</div></details>`;
}

function deadlineChange(r) {
  if (!r.program_deadline || r.program_deadline === r.deadline) return "";
  return `<div class="banner warn">締切変更　${esc(r.program_deadline)} → <strong>${esc(r.deadline)}</strong>（${fmtTime(r.deadline_updated)}確認）</div>`;
}

function winBlendCard(r) {
  const trial = r.pred_live?.win_blend_v1;
  if (!r.live || r.hold || r.live_update_failed || !trial || r.boats?.some(b => b.sub || b.scratched)) return "";
  const pre = r.pred_pre?.p, live = r.pred_live.p;
  if (![pre, live, trial].every(p => p?.length === 6 && p.every(x => x > 0 && x < 1))) return "";
  const top = trial.indexOf(Math.max(...trial));
  const first = Number(r.pred_live.picks?.win?.[0]?.combo);
  const change = first && first !== top+1 ? `直前の本命は${waku(first)}。合成すると${waku(top+1)}に変わります。` : "";
  const rows = trial.map((p,i) => {
    const shift = Math.round((live[i]-pre[i])*1000)/10;
    return `<tr><td>${waku(i+1)}</td><td class="num">${pct(pre[i])}</td><td class="num">${pct(live[i])}</td>
      <td class="num">${shift > 0 ? "+" : ""}${shift.toFixed(1)}</td>
      <td class="num">${i===top ? "<strong>"+pct(p)+"</strong>" : pct(p)}</td></tr>`;
  }).join("");
  return `<details class="card scenario"><summary>1着の合成予想（検証中）　${waku(top+1)} ${pct(trial[top])}</summary>
    <div class="sub">${change}朝25%・直前75%で計算。通常の買い目には反映していません。</div>
    <table><thead><tr><th>枠</th><th class="num">朝</th><th class="num">直前</th><th class="num">変化</th><th class="num">合成</th></tr></thead>
    <tbody>${rows}</tbody></table><div class="sub">変化は朝から直前までの1着確率の差（ポイント）です。</div></details>`;
}

const venueNames = ["","桐生","戸田","江戸川","平和島","多摩川","浜名湖","蒲郡","常滑","津","三国","びわこ","住之江",
    "尼崎","鳴門","丸亀","児島","宮島","徳山","下関","若松","芦屋","福岡","唐津","大村"];

function trialProgress(trial, days, races) {
  const remaining = [[days-trial.days,"日"],[races-trial.races,"R"]].filter(([n])=>n>0);
  const status = remaining.length ? "判定まであと"+remaining.map(([n,u])=>n+u).join("・")
    : trial.eligible ? "採用候補（未反映）" : "判定条件に届かず";
  const bar = (label,n,min) => `<div><span>${n.toLocaleString()} / ${min.toLocaleString()}${label}</span>
    <progress aria-label="${label === "日" ? "比較日数" : "比較レース数"}" max="${min}" value="${Math.min(n,min)}"></progress></div>`;
  return `<div class="trial-progress">${bar("日",trial.days,days)}${bar("R",trial.races,races)}</div>
    <div class="trial-status">${status}</div>`;
}

function trialChanges(records, key, label) {
  const changed = records.filter(([,r])=>r.hit_diff_v1[key]);
  const gained = changed.filter(([,r])=>r.hit_diff_v1[key]>0).length;
  const summary = `${label}　新案だけ ${gained}R ／ 現行だけ ${changed.length-gained}R`;
  if (!changed.length) return `<div class="sub">${summary}</div>`;
  const rows = changed.slice(0, 30).map(([d,r])=>[d.slice(2).replaceAll("-","/"),
    (venueNames[r.j] || r.j)+" "+r.r+"R",r.o,money(r.hit_diff_v1[key])]);
  return `<details><summary>${summary}</summary>
    <div class="sub">的中が分かれた直近${rows.length}R。払戻差は新案から現行を引いた金額です。</div>
    ${accuracyTable(["日付","レース","着順","払戻差"],rows)}</details>`;
}

function challengerCard(days, report) {
  if (!report?.conditional) return "";
  const records = Object.keys(days).sort().reverse().flatMap(d =>
    (days[d].list || []).filter(r=>r.hit_diff_v1).map(r=>[d,r]));
  const progress = t => trialProgress(t,report.min_days,report.min_races);
  const compare = (type,label) => {
    const rows = [["current","現行"],["blend","半々"],["market","オッズ"]].map(([key,title])=>{
      const row = report[key], roi = row[type+"_roi"];
      return [title,pct(row[type+"_hits"]),roi==null?"－":pct(roi),row[type+"_loss"].toFixed(4)];
    });
    return `<h4>${label}</h4>${accuracyTable(["方式","的中率","回収率","対数損失"],rows)}
      ${trialChanges(records,type,label.split(" ")[0])}`;
  };
  const t = report.conditional;
  const row = (name,label) => [label,t[name+"_hits"]+"R",pct(t[name+"_hits"]/t.races),pct(t[name+"_yen"]/(600*t.races))];
  return `<details class="card trial"><summary>直前予想とオッズの比較　${report.races}R</summary>
    <p class="sub">締切前の最終公開版に保存した予想を翌日に照合。1点100円で比較し、返還・同着・特払い・データ不足を除きます。買い目は自動で切り替わりません。</p>
    <h3>モデルとオッズを半々にした場合</h3>
    ${progress(report)}
    ${report.races ? compare("tri","3連単 6点")+compare("first","単勝 1点") : '<p class="sub">比較できる確定結果を待っています。</p>'}
    <p class="sub">全120通りのオッズから計算した確率と直前モデルの確率を平均。対数損失は小さいほど良好です。
      ${report.paid_races < report.races ? `回収率と的中の内訳は払戻記録がそろう${report.paid_races}Rのみ。` : ""}</p>
    <h3>3連単の6点目だけを入れ替えた場合</h3>
    ${progress(t)}
    <p class="sub">6点すべての1着がモデルの本命で、オッズから見た別の艇の1着確率が本命より10ポイント以上高いとき、その艇が1着の最人気の組に変更します。</p>
    ${t.races ? `<p>変更 ${t.changed}R ／ 比較対象 ${t.races}R</p>
      <div class="sub">的中数で新案が上回った日 ${t.days_won}日、下回った日 ${t.days_lost}日</div>
      ${accuracyTable(["方式","的中","的中率","回収率"],[row("current","現行"),row("trial","新案")])}
      ${trialChanges(records,"conditional","3連単")}` : '<p class="sub">新案を保存したレースの確定結果を待っています。</p>'}
    <details><summary>採用候補の条件</summary><p class="sub">方式ごとに${report.min_days}日・${report.min_races.toLocaleString()}R以上を集め、同じレースでの差を日単位の95%区間で判定します。半々の案は単勝・3連単の的中率がどちらも悪化せず一方以上が改善し、両方の対数損失も悪化しないこと。6点目の案は変更しなかったレースも含めて3連単の的中率が改善し、新案が勝った日も有意に多いことが条件です（同数の日を除く両側符号検定、5%水準）。</p></details>
  </details>`;
}

// docs/VALIDATION.md の固定期間。検証後に合成した参考値は将来の採用判定に混ぜない。
function replayComparison(days) {
  const period = ["2026-12-23","2026-12-24","2026-12-25"].map(d=>days[d]?.win_blend_v1);
  if (!period.every(x=>x?.n)) return "";
  const total = fn => period.reduce((s,x)=>s+fn(x),0);
  return `<details><summary>過去の再計算と当時の公開版</summary>
    <p class="sub">2026年12月23〜25日、単勝1点の的中数。再計算は当時の朝・直前の確率を後から合成した参考値です。合成案の保存状況や返還などの除外条件により対象レースが異なります。</p>
    ${accuracyTable(["検証方法","対象","直前","合成"],[["再計算",411,250,254],
      ["当時の公開版",total(x=>x.n),total(x=>x.live.hits),total(x=>x.blend.hits)]])}</details>`;
}

function winBlendStats(days, byDate) {
  const entries = days.map(d => d.win_blend_v1).filter(x => x?.n);
  if (!entries.length) return "";
  const sum = fn => entries.reduce((s,x) => s+fn(x), 0);
  const n = sum(x => x.n);
  const rows = [["pre","朝"],["live","直前"],["blend","合成"]].map(([key,label]) => {
    const hits = sum(x => x[key].hits);
    return [label, hits, pct(hits/n), (sum(x => x[key].loss)/n).toFixed(4), reviewRate(sum(x => x[key].yen)/n)];
  });
  return `<details class="card"><summary>1着の合成予想を検証　${n}R</summary>
    <p class="sub">朝25%・直前75%の合成で直前の本命が変わったのは${sum(x=>x.changed)}R。合成だけ的中 ${sum(x=>x.blend_only)}R、直前だけ的中 ${sum(x=>x.live_only)}R。</p>
    ${accuracyTable(["方式","的中","的中率","対数損失","回収率"],rows)}
    <div class="sub">締切前の最終公開版に3方式がそろった同じレースで比較。単勝各1点100円換算。欠場・交代・返還・単勝の同着や特払いは除きます。対数損失は実際に勝った艇に高い確率を付けるほど小さくなります。</div>
    ${byDate ? replayComparison(byDate) : ""}</details>`;
}

function insideCard(r) {
  if (r.hold || r.live_update_failed) return "";
  const p = (r.live ? r.pred_live : r.pred_pre)?.p;
  if (p?.length !== 6 || !p.every(x => x > 0 && x < 1)) return "";
  const other = Math.max(...p.slice(1));
  const rival = p.indexOf(other, 1) + 1;
  const pre = r.pred_pre?.p?.[0];
  const shift = r.live && pre > 0 && pre < 1 && !r.boats?.some(b => b.sub || b.scratched)
    ? `朝の${pct(1-pre)}から直前は${pct(1-p[0])}です。` : "";
  return `<details class="card scenario"><summary>1号艇が1着を逃す確率　${pct(1-p[0])}</summary>
    <div class="sub">${shift}2〜6号艇で1着確率が最も高いのは${waku(rival)}（${pct(other)}）。<br>
    通常予想の1号艇の1着確率を100%から引いた値です。進入コースや決まり手は問いません。</div></details>`;
}

function insideStats(days) {
  const rows = [];
  for (const [kind,label] of [["pre","朝"],["live","直前"]]) {
    const entries = days.map(d => d.inside_check?.[kind]).filter(Boolean);
    const n = entries.reduce((s,x)=>s+x.n,0);
    if (!n) continue;
    for (const key of ["base","candidate"]) {
      const correct = entries.reduce((s,x)=>s+x[key].correct,0);
      const error = entries.reduce((s,x)=>s+x[key].error,0);
      rows.push([label+(key==="base"?"・通常":"・専用"),n,pct(correct/n),(error/n).toFixed(5)]);
    }
  }
  if (!rows.length) return "";
  return `<details class="card"><summary>1号艇が1着を逃す予測の検証</summary>
    ${accuracyTable(["方式","対象R","正解率","Brier"],rows)}
    <div class="sub">締切前に公開された6艇の確率で検証。50%以上なら1号艇以外が勝つと判定します。Brierは予測確率の平均二乗誤差で、小さいほど良好です。専用モデルは過去30日のうち前日までに3日・150件以上ある場合に比較し、買い目には反映しません。</div></details>`;
}

function renderRace(jcd, rno) {
  setNav("");
  const v = TODAY && TODAY.venues.find((x) => x.jcd === +jcd);
  const r = resultView(v && v.races.find((x) => x.rno === +rno));
  if (!r) { $app.innerHTML = `<div class="empty">レースが見つかりません</div>`; return; }
  const now = Date.now();
  const next = [];
  TODAY.venues.forEach((vv) => vv.races.forEach((rr) => {
    const t = deadlineDate(TODAY.date, rr.deadline);
    if (t > now && !(vv.jcd === v.jcd && rr.rno === r.rno)) next.push({ v: vv, r: rr, t });
  }));
  next.sort((a, b) => a.t - b.t);
  const nextLink = next.length
    ? `<a class="next-dl" href="#/race/${next[0].v.jcd}/${next[0].r.rno}">次締切 ${esc(next[0].v.name)}${next[0].r.rno}R (${next[0].r.deadline}) ▶</a>`
    : "";
  const rtab = v.races.length > 1
    ? `<div class="rnav" role="navigation" aria-label="レース切替">${[...v.races].sort((a, b) => a.rno - b.rno).map((x) => {
        const xd = deadlineDate(TODAY.date, x.deadline) <= now;
        return `<a href="#/race/${v.jcd}/${x.rno}" class="${x.rno === r.rno ? "on" : ""} ${xd ? "done" : ""} ${x.live ? "lv" : ""}">${x.rno}R</a>`;
      }).join("")}</div>`
    : "";
  const nav = statusBanner(TODAY) + `<div class="detail-top"><a class="back" href="#/">← 今日の一覧</a>${nextLink}</div>${rtab}
    ${pendingResult(r) ? `<div class="banner warn">${pendingResult(r)}。速報の的中判定は保留しています。</div>` : ""}`;
  const done = !!r.result || now >= deadlineDate(TODAY.date, r.deadline);
  if (r.program_missing && !r.cancelled) {
    $app.innerHTML = nav + `<div class="card"><h3>${esc(v.name)} ${r.rno}R　予想保留</h3>
      <div class="sub">${TODAY.date}　締切 ${esc(r.deadline)}${done ? "（締切済み）" : ""}</div>
      <div class="banner warn">${programReason(r)}</div>
      ${r.result ? `結果 ${combo(r.result.order)}<div class="sub">${receiptLabel(r)}</div>` : ""}</div>`;
    return;
  }
  if (r.cancelled || r.noPublic || r.result?.published?.state === "snapshot") {
    $app.innerHTML = nav + archivedResult(v,r);
    return;
  }
  const boats = [...r.boats].sort((a, b) => a.waku - b.waku);
  const maxP = Math.max(...boats.map((b) => b.p));
  const w = r.weather;
  const age = staleRace(r,now);
  let h = nav + `
  <div class="card"><div class="venue-h"><span class="name">${esc(v.name)} ${r.rno}R</span>
    ${confidence(r)}<span class="tag">${esc(r.race_name)}</span><span class="tag">${r.distance}m</span>
    ${r.fixed_course ? '<span class="tag">進入固定</span>' : ""}
    ${MODE === "hit" && isSteady(r) ? '<span class="tag steady">堅実</span>' : ""}</div>
    ${deadlineChange(r)}
    <div class="sub">${TODAY.date}　締切 ${r.deadline} ${done ? "（締切済み）" : ""}　${esc(v.title)}</div>
    <div class="sub">${r.live
      ? `<span class="tag live">${r.live_update_failed ? "前回の直前情報" : "直前情報を反映済み"}</span> ${fmtTime(r.live_at)} 取得${w ? `／${esc(w.weather || "")} 風${w.wind ?? "-"}m 波${w.wave ?? "-"}cm（${esc(w.as_of || "")}時点）` : ""}`
      : `<span class="tag">直前情報は未反映</span>（番組表だけの予想${done ? "" : "。展示が終わったレースから締切までに順に更新"}）`}</div>
    ${age ? `<div class="banner warn">${age}。最新の情報と異なる場合があります。</div>` : ""}
    ${r.live_update_failed && !r.hold ? `<div class="banner warn">直前情報を更新できませんでした。${r.live ? "前回の直前予想" : "朝の予想"}を表示しています。${done ? "" : "欠場や選手交代にご注意ください。"}</div>` : ""}
    ${learningInfo((r.live ? r.pred_live : r.pred_pre)?.learning)}
    ${r.hold ? `<div class="banner warn" style="margin-top:6px">${done ? "予想保留のまま締切を迎えました。" : esc(r.hold.reason || HOLD_MSG)}</div>` : ""}
    ${r.result ? `<div style="margin-top:6px">結果 ${combo(r.result.order)} ${r.result.trifecta_yen ? `3連単 ${r.result.trifecta_yen.toLocaleString()}円` : ""} ${esc(r.result.note || "")}<div class="sub">${receiptLabel(r)}</div></div>` : ""}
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
    const exSub = [
      b.ex_st != null ? `<span class="${b.ex_st < 0 ? "miss" : ""}">${b.ex_st < 0 ? fmtSt(b.ex_st) : "ST" + fmtSt(b.ex_st)}</span>` : "",
      b.tilt != null && b.tilt !== -0.5 ? `チ${b.tilt > 0 ? "+" : ""}${b.tilt.toFixed(1)}` : "",
    ].filter(Boolean).join(" ");
    h += `<tr><td>${waku(b.waku)}${b.course && b.course !== b.waku ? `<div class="sub">${b.course}コ</div>` : ""}</td>
      <td><div class="nm">${esc(b.name)}${b.sub ? ' <span class="tag hold">交代</span>' : ""}</div><div class="sub">${esc(b.cls)} ${b.age ?? ""}歳 ${b.weight ?? ""}kg${b.avg_st != null ? ` ST${fmtSt(b.avg_st)}` : ""}${b.setsu_codes ? `<br>今節 ${esc(b.setsu_codes)}` : ""}${b.sub ? `<br>交代前: ${esc(b.sub.from_name)}` : ""}</div></td>
      <td class="num">${b.nat_win?.toFixed(2) ?? "-"}<br><span class="sub">${b.loc_win?.toFixed(2) ?? "-"}</span></td>
      <td class="num hide-s">${b.motor_no ?? ""}<br><span class="sub">${b.motor_2r?.toFixed(1) ?? "-"}%</span></td>
      <td class="num">${b.exhibition ? b.exhibition.toFixed(2) : "-"}${exSub ? `<br><span class="sub">${exSub}</span>` : ""}</td>
      <td>${r.hold ? '<span class="sub">保留</span>' : `<div class="bar"><i style="width:${(b.p / maxP) * 100}%"></i><b>${pct(b.p)}</b></div>`}</td></tr>
      <tr><td></td><td colspan="5" class="reasons">${!r.hold && b.reasons.length ? "根拠: " + b.reasons.map((x) => esc(x.f)).join("・") : ""}</td></tr>`;
  }
  h += `</tbody></table><div class="sub">モーター欄は「番号／2連率」。狭い画面では省略。</div></div>`;
  h += reliabilityCard(r, TODAY.reliability);
  h += winBlendCard(r);
  h += insideCard(r);
  h += uncertaintyCard(r) + venueCard(r) + oddsCard(r);
  h += scenarioCard(r);
  h += motorCard(boats);
  h += modeSwitch();
  h += triCard(r);
  const list = (bt, items) => {
    const comp = items.length > 1 && items.every((x) => x.odds > 0)
      ? 1 / items.reduce((s, x) => s + 1 / x.odds, 0) : null;
    const compNote = comp != null
      ? ` <span class="sub ${comp < 1 ? "miss" : ""}">合成${comp.toFixed(2)}倍${comp < 1 ? "・ガミ注意" : ""}</span>` : "";
    return `<div class="card"><h3>${BET_NAMES[bt]}${r.result ? (r.result.hits[bt] ? ' <span class="hit">的中</span>' : ' <span class="miss">不的中</span>') : ""}${compNote}</h3>
    ${items.map((x) => {
      const gami = items.length > 1 && x.odds != null && x.odds < items.length;
      const odTxt = x.odds != null ? `<span class="sub ${gami ? "miss" : ""}">${x.odds.toFixed(1)}倍${gami ? "(ガミ)" : ""}・</span>` : "";
      return `<div class="pick"><span>${x.band ? `<span class="band ${x.band}">${x.band}</span>` : ""}<span class="c">${combo(x.combo)}</span></span><span>${odTxt}${pct(x.p)}</span></div>`;
    }).join("")}</div>`;
  };
  if (r.hold) {
    h += `<div class="card sub">${done ? "" : "予想を一時停止しています。次回の更新で最新の出走表を取り直します。<br>"}参考: 朝の予想（番組表の選手で計算）は下の「朝の予想」。</div>`;
    h += morningCard(r);
    $app.innerHTML = h;
    return;
  }
  if (MODE !== "hit") {
    const vh = valueSection(r, done);
    h += vh;
    if (valueOf(r)) {
      if (r.live) h += morningCard(r);
      $app.innerHTML = h;
      return;
    }
  }
  h += `<h2>${MODE !== "hit" ? "参考: 的中重視の買い目" : "おすすめ（確率の高い順）"}${r.live ? "・直前予想" : "・朝の予想"}</h2><div class="picks">
    ${list("win", r.picks.win)}${list("place", r.picks.place)}
    ${list("exacta", r.picks.exacta)}${list("quinella", r.picks.quinella)}</div>
    <div class="picks" style="margin-top:8px">${list("trifecta", r.picks.trifecta)}
    <div class="card sub">3連単の帯: 本命=8%以上、中穴=3〜8%、大穴=3%未満（120通りの平均は約0.8%）。<br>
    複勝の確率は2着以内に入る確率。<br>
    ${r.pred_live?.third_adjustment ? "3連単は直前オッズを使って3着の確率を補正しています。<br>" : ""}
    ${(r.live ? r.pred_live : r.pred_pre)?.places_model
      ? `着順別モデル使用。2着・3着も先着艇の並びと${r.live ? "直前情報を含む" : ""}各艇の特徴量から計算します。`
      : "Harville方式で1着確率から計算。"}</div></div>`;
  h += threePickCard(r);
  if (r.live) h += morningCard(r);
  $app.innerHTML = h;
}

function learningInfo(info) {
  if (!info) return "";
  const items = [];
  if (info.form) items.push(`選手の近況は${esc(info.form)}まで`);
  if (info.training) items.push(`LightGBMの学習は${esc(info.training)}まで`);
  if (info.podium) items.push("当日の前走3着以内を反映");
  return items.length ? `<div class="sub">${items.join(" ／ ")}</div>` : "";
}

// 期待値重視の買い目（期待値 = 予測確率 × 直前オッズ）
function valueSection(r, done = !!r.result) {
  const adjusted = MODE === "return";
  const adaptive = adjusted && r.return_method === "adaptive-v2";
  const calibrated = adaptive || (adjusted && r.return_method === "calibrated-v1");
  const title = adjusted ? "回収率重視" : "期待値重視";
  const vp = valueOf(r);
  if (!vp) {
    if (adjusted && r.value_picks) return `<h2>${title}</h2><div class="card sub">このレースには補正の記録がありません。</div>`;
    if (done) return `<h2>${title}</h2><div class="card sub">締切前に${r.odds_at ? "買い目" : "直前オッズ"}を記録できませんでした。</div>`;
    return `<h2>${title}</h2><div class="card sub">直前オッズはまだありません。展示が終わったレースから、締切までの更新で取得します。</div>`;
  }
  const hv = r.result && (MODE === "return" ? r.result.hits_return : r.result.hits_value);
  const card = (bt) => {
    const items = vp[bt] || [];
    const mark = hv && items.length ? (hv[bt] ? ' <span class="hit">的中</span>' : ' <span class="miss">不的中</span>') : "";
    return `<div class="card"><h3>${BET_NAMES[bt]}${mark}</h3>${items.length
      ? items.map((x) => `<div class="pick"><span class="c">${combo(x.combo)}</span><span class="vp"><span class="sub">${x.odds.toFixed(1)}倍${adjusted ? ` → ${x.adjusted_odds.toFixed(2)}倍<br>` : "・"}${pct(x.p)}${calibrated && x.adjusted_p != null ? ` → ${pct(x.adjusted_p)}` : ""}</span> <b>${evPct(x.ev)}</b></span></div>`).join("")
      : '<div class="sub">見送り</div>'}</div>`;
  };
  const best = bestValue(vp);
  return `<h2>${title}の買い目${best ? `（最大 ${adjusted ? "補正後の" : ""}期待値${evPct(best.ev)}）` : "（すべて見送り）"}</h2>
    <div class="sub" style="padding:0 4px 6px">オッズ ${r.odds_updated ? esc(r.odds_updated)+" 時点・" : ""}${fmtTime(r.odds_at)} 取得。${done ? "確定オッズとは異なる場合があります。" : "オッズは締切まで変わります。"}</div>
    ${adjusted ? '<div class="card sub">試験運用中。取得オッズ → 補正後の想定オッズ、予測確率、補正後の期待値を表示します。実際の回収率は保証されません。</div>' : ""}
    <div class="picks">${card("win")}${card("place")}${card("exacta")}${card("quinella")}</div>
    <div class="picks" style="margin-top:8px">${card("trifecta")}
    <div class="card sub">${adaptive
      ? "券種別の学習結果を使用。的中時の払戻倍率と確率を補正し、券種別の期待値下限で最大3点に絞ります。残り時間と最大期待値が似た過去のレースで収支がマイナスなら見送ります。"
      : calibrated
      ? "予測確率とオッズの補正前 → 補正後を表示しています。前日までの的中実績と締切までの時間、オッズ帯を考慮し、補正後の期待値が110%以上で十分な記録がある買い目から全券種合計で最大3点を選びます。"
      : adjusted
      ? "期待値重視の候補から、補正後の期待値が110%以上の組だけを選びます。前日までの30日間で券種・期待値帯ごとに的中時の払戻額と取得オッズを比較し、下落分を割り引きます。的中例が10件未満の区分は見送ります。"
      : `期待値 = 予測確率 × オッズ。100%以上の組を期待値の高い順に、単勝1・複勝1・2連単3・2連複3・3連単6点まで。<br>
    予測確率が単勝5%・複勝10%・2連単2%・2連複3%・3連単0.8%未満の組は、ぶれが大きいので除外。<br>
    複勝は下限オッズで計算。該当なしの券種は見送り。`}</div></div>`;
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
const zero = () => ({ races: 0, skip: 0, bets: Object.fromEntries(KEYS.map((k) => [k, { points: 0, hits: 0, ret: 0, n: 0 }])) });
const gradeGroups = () => Object.fromEntries(GRADES.map(g => [g, zero()]));
function addPublicGrades(groups, list) {
  for (const rec of list || []) {
    const p = rec?.published;
    if (!p?.hit?.win?.[0] || !p.hit.trifecta?.[0] || p.hold ||
        !["pre","live"].includes(p.phase) || !GRADES.includes(p.confidence)) continue;
    const group = groups[p.phase][p.confidence];
    group.races++;
    for (const k of KEYS) {
      const [points, ret, hits] = p.hit[k] || [];
      if (!points) continue;
      const bet = group.bets[k];
      bet.n++;
      bet.points += points;
      bet.ret += ret;
      bet.hits += hits;
    }
  }
}
const addAgg = (o, a) => {
  if (!a) return;
  o.races += a.races;
  o.skip += a.skip || 0;
  KEYS.forEach((k) => { ["points", "hits", "ret", "n"].forEach((x) => (o.bets[k][x] += a.bets[k][x] || 0)); });
};
const addW1 = (o, a) => { if (a) { o.races += a.races; o.hits += a.hits; o.ret += a.ret; } };
function addThreshold(o, list, minEv) {
  (list || []).forEach((r) => {
    if (!r || !r.vp) return;
    o.races += 1;
    let boughtAny = false;
    KEYS.forEach((k) => {
      const items = (r.vp[k] || []).filter((it) => it[3] >= minEv);
      if (!items.length) return;
      boughtAny = true;
      o.bets[k].points += items.length;
      o.bets[k].ret += items.reduce((a, it) => a + it[4], 0);
      o.bets[k].hits += items.some((it) => it[5]) ? 1 : 0;
      o.bets[k].n += 1;
    });
    if (!boughtAny) o.skip += 1;
  });
}
function summarize(days) {
  // 旧形式の日（朝・直前の区別なし）は「表示していた予想」にだけ入る
  const s = { fin: zero(), pre: zero(), live: zero(), w1: { races: 0, hits: 0, ret: 0 },
    pp: zero(), pl: zero(), pw1: { races: 0, hits: 0, ret: 0 }, hold: 0,
    grades: gradeGroups(), publicGrades: {pre:gradeGroups(), live:gradeGroups()}, compare: {},
    mixed: zero(), control: zero(), known: 0, methodHits: 0,
    returns: zero(), baseline: zero(), value: zero(), vh: zero(), vv: zero(), ev120: zero() };
  days.forEach((d) => {
    addAgg(s.fin, { races: d.races, bets: d.bets });
    addPublicGrades(s.publicGrades, d.list);
    if (d.schema >= 2) {
      addAgg(s.pre, d.pred_pre); addAgg(s.live, d.pred_live); addW1(s.w1, d.waku1);
      addAgg(s.pp, d.paired.pre); addAgg(s.pl, d.paired.live); addW1(s.pw1, d.paired.waku1);
      s.hold += d.hold || 0;
      GRADES.forEach(g => addAgg(s.grades[g], d.confidence?.[g]));
      for (const [k,v] of Object.entries(d.compare_win || {})) {
        s.compare[k] = v.map((n,i) => n + (s.compare[k]?.[i] || 0));
      }
      if (d.scenario) {
        addAgg(s.mixed, d.scenario.mixed);
        addAgg(s.control, d.scenario.base);
        s.known += d.scenario.known;
        s.methodHits += d.scenario.hits;
      }
      addAgg(s.value, d.pred_value);
      addAgg(s.returns, d.pred_return);
      addAgg(s.baseline, d.return_baseline);
      if (d.paired_value) { addAgg(s.vh, d.paired_value.live); addAgg(s.vv, d.paired_value.value); }
      addThreshold(s.ev120, d.list, 1.2);
    }
  });
  return s;
}
const hitRate = (a, k) => (a.races ? a.bets[k].hits / a.races : null);
// 期待値重視は見送りがあるので、その券種を買ったレースを分母にする
const hitRateBought = (a, k) => (a.bets[k].n ? a.bets[k].hits / a.bets[k].n : null);
const roiOf = (a, k) => (a.bets[k].points ? a.bets[k].ret / (a.bets[k].points * 100) : null);
const fmtP = (x) => (x == null ? "-" : pct(x));
function row(label, a, bought = false) {
  return `<tr><td>${label}<div class="sub">${a.races}R${bought && a.skip ? `・見送り${a.skip}` : ""}</div></td>${KEYS.map((k) => {
    const roi = roiOf(a, k);
    return `<td class="num">${fmtP(bought ? hitRateBought(a, k) : hitRate(a, k))}<br><span class="sub ${roi != null && roi >= 1 ? "hit" : ""}">${fmtP(roi)}</span>${bought ? `<br><span class="sub">${a.bets[k].n}R買い</span>` : ""}</td>`;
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
function totalReturn(label, a) {
  const points = KEYS.reduce((n, k) => n + a.bets[k].points, 0);
  const paid = KEYS.reduce((n, k) => n + a.bets[k].ret, 0);
  return `${label} ${points}点・回収率${points ? pct(paid / (100 * points)) : "－"}`;
}
function block(title, days) {
  const s = summarize(days);
  let h = `<div class="card"><h3>${title}</h3><table class="stats">${head()}<tbody>
    ${row("取得時の予想", s.fin)}
    ${s.pre.races ? row("朝予想", s.pre) : ""}
    ${s.live.races ? row("直前予想", s.live) : ""}
    ${s.value.races ? row("期待値重視", s.value, true) : ""}
    ${s.w1.races ? w1row("1号艇の単勝", s.w1) : ""}
  </tbody></table>`;
  if (s.pp.races) {
    h += `<div class="sub" style="margin-top:8px">同じレースでの比較（朝予想と直前予想の両方があるレースだけ）</div>
    <table class="stats">${head()}<tbody>${row("朝予想", s.pp)}${row("直前予想", s.pl)}${w1row("1号艇の単勝", s.pw1)}${diffRow(s.pp, s.pl)}</tbody></table>`;
  }
  h += confidenceStats(s);
  if (s.mixed.races) {
    h += `<div class="sub" style="margin-top:8px">朝の展開予測の検証（同じレースで比較・返還艇ありを除く）<br>
      ${s.known ? `最有力の決まり手が一致した割合 ${pct(s.methodHits/s.known)}（${s.methodHits}/${s.known}）<br>` : ""}
      展開併用は検証用で、表示した買い目の成績には含みません。</div>
      <table class="stats">${head()}<tbody>${row("朝予想", s.control)}${row("展開併用", s.mixed)}</tbody></table>`;
  }
  if (s.vh.races) {
    h += `<div class="sub" style="margin-top:8px">的中重視 vs 期待値重視（直前オッズが取れた同じレースだけ。期待値重視の的中率は買ったレースが分母）</div>
    <table class="stats">${head()}<tbody>${row("的中重視", s.vh)}${row("期待値重視", s.vv, true)}${s.ev120.races ? row("期待値120%+", s.ev120, true) : ""}</tbody></table>`;
  }
  if (s.returns.races) {
    h += `<div class="sub" style="margin-top:8px">回収率重視の記録がある同じレースで比較（的中率は券種ごとに買ったレースが分母）</div>
    <div class="sub">全券種・各100円換算<br>${totalReturn("期待値重視", s.baseline)}<br>${totalReturn("回収率重視", s.returns)}</div>
    <table class="stats">${head()}<tbody>${row("期待値重視", s.baseline, true)}${row("回収率重視", s.returns, true)}</tbody></table>`;
  }
  if (s.hold) h += `<div class="sub">予想保留 ${s.hold}R（直前予想の集計から除外）</div>`;
  return h + `</div>`;
}

let view = 0, comparisonData = null;
let statsSnapshot = null, statsWarning = "", statsRequest = null, lastStatsRequest = 0;

// 照合済みの月は版が変わったときだけ取り直す。旧 index は毎回確認する。
async function historyMonth(idx, month, source) {
  const version = idx.month_versions?.[month];
  if (version && statsSnapshot?.versions?.[month] === version) return statsSnapshot.months.get(month);
  const path = `data/history/${month}.json`;
  let data;
  try {
    data = await getJSON(path, source, {version});
  } catch (e) {
    // 配信の切り替え中に index と月別ファイルがずれた場合だけ、1回取り直す。
    if (!(e instanceof MonthVersionError)) throw e;
    data = await getJSON(path, source, {version, cache:"reload"});
  }
  if (data?.month !== month || !data.days) throw new Error("Invalid history month");
  return data;
}

function displayStats(html) {
  // 定期更新で開いた詳細や比較中の方式・期間が元に戻らないようにする。
  const all = selector => Array.from($app.querySelectorAll?.(selector) || []);
  const key = el => el.querySelector("summary").textContent.split("　")[0];
  const panels = all("details");
  const selections = all("select").map(el => el.value);
  $app.innerHTML = html;
  all("select").forEach((el,i) => {
    if (selections[i] && [...el.options].some(opt => opt.value === selections[i])) {
      el.value = selections[i];
      el.dispatchEvent(new Event("change", {bubbles:true}));
    }
  });
  all("details").forEach((el,i) => {
    if (panels[i]?.open && key(panels[i]) === key(el)) el.open = true;
  });
}

async function renderStats() {
  if (statsRequest === view) return;
  const id = ++view;
  statsRequest = id;
  lastStatsRequest = Date.now();
  setNav("stats");
  const current = renderedPage === "stats";
  if (!current) $app.innerHTML = '<div class="empty">読み込み中…</div>';
  const source = {};
  try {
    const idx = await getJSON("data/history/index.json", source);
    if (id !== view) return;
    if (!Array.isArray(idx.months)) throw new Error("Invalid history index");
    if (olderData(idx, statsSnapshot)) throw new Error("Older history index");
    const months = await Promise.all(idx.months.map(m => historyMonth(idx, m, source)));
    if (id !== view) return;
    const notice = source.cached ? '<div class="banner warn">保存済みの成績を表示しています。最新の記録が含まれない場合があります。</div>' : "";
    const html = notice + (months.length ? statsHTML(months, idx.return_validation, idx.delivery, idx.pending, idx.hit_challenger_v1)
      : pendingCard(idx.pending) + deliveryCard([],idx.delivery) + '<div class="empty">まだ成績の記録がありません（翌朝から記録されます）</div>');
    comparisonData = idx.return_validation?.portfolios;
    displayStats(html);
    statsSnapshot = {html, updated_at:idx.updated_at, versions:source.cached || source.unverified ? null : idx.month_versions,
      months:new Map(months.map(m => [m.month,m]))};
    renderedPage = "stats";
    statsWarning = source.cached ? "保存済みの成績を表示中" : source.unverified ? "この環境では月別成績の版を確認できません" : "";
  } catch (e) {
    if (id !== view) return;
    const mismatch = e instanceof MonthVersionError;
    if (statsSnapshot) {
      statsWarning = (mismatch ? "月別成績の版が一致しません" : "更新失敗") + "。前回の成績を表示中";
      if (!current) displayStats(statsSnapshot.html);
      renderedPage = "stats";
    } else {
      statsWarning = mismatch ? "月別成績の版が一致しません" : "成績を読み込めませんでした";
      $app.innerHTML = `<div class="empty" role="alert">${statsWarning}。<br><button id="retry">もう一度読み込む</button></div>`;
      document.getElementById("retry").onclick = renderStats;
    }
  } finally {
    if (id === view) {
      statsRequest = null;
      showFreshness();
    }
  }
}

function reliabilityCard(r, history) {
  const grade = (r.live ? r.pred_live : r.pred_pre)?.confidence;
  if (r.hold || !history || !GRADES.includes(grade)) return "";
  const phase = r.live ? "live" : "pre";
  const published = history.published?.[phase]?.[grade], reference = history[phase]?.[grade];
  const label = `${r.live ? "直前" : "朝"}予想・単勝${grade}の過去成績`;
  const line = (name,[rate,lo,hi]) => `<div class="reliability-line">
    <span>${name}</span><span class="reliability-track" aria-hidden="true">
    <i style="left:${100*lo}%;width:${100*(hi-lo)}%"></i><b style="left:${100*rate}%"></b></span>
    <strong>${pct(rate)}</strong><small>${pct(lo,0)}〜${pct(hi,0)}</small></div>`;
  const lines = sample => line("単勝1番手",sample.win) + line("3連単",sample.tri)
    + (sample.n<30 ? '<div class="sub">少数のため参考値です。</div>' : "");
  return `<section class="card reliability"><h3>${label}</h3>
    <strong>締切前の最終公開版　${published?.n ? published.n+"R" : "集計待ち"}</strong>
    ${published?.n ? lines(published) : !history.published ? '<div class="sub">旧データには公開版のランク記録がありません。</div>' : ""}
    ${reference?.n ? `<details class="scenario"><summary>参考・取得版（未公開を含む）　${reference.n}R</summary>${lines(reference)}</details>` : ""}
    <div class="sub">前日までの30日間で同ランクのうち、3着までの着順を確認できたレースの的中率。帯は95%信頼区間、3連単は的中重視の買い目で1点以上的中した割合です。</div></section>`;
}

function accuracyTable(headers, rows) {
  return `<div class="odds-scroll"><table><thead><tr>${headers.map((h,i)=>`<th class="${i?"num":""}">${h}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(row=>`<tr>${row.map((v,i)=>`<td class="${i?"num":""}">${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

function orderTable(groups, legacy = false) {
  const names = {value:"期待値重視", current:legacy ? "オッズ取得時" : "最終公開", second:"2着補正", third:"3着補正", both:"両方"};
  const rows = Object.entries(groups).map(([key,[a,b,c,h,n,y]])=>
    [names[key],a,b,c,h,pct(h/(a+b+c+h)),reviewRate(n?y/n:null)]);
  if (!rows.length) return "";
  return `<details><summary>3連単はどの着順で外れたか${legacy ? "（旧集計）" : ""}</summary>
    ${legacy ? '<p class="sub">旧集計はオッズ取得時の候補です。最終公開版と異なる場合があります。</p>' : ""}
    <p class="sub">1着から順に照合し、候補から正解が初めて消えた着順ごとにレース数を集計します。${groups.value?"再計算は当時の期待値重視の候補（最大6点）を使用。":"公開版は1着の分布を固定し、2連単・3連単の市場支持率を使った追加補正を各6点で比較。"}各100円換算。</p>
    ${accuracyTable(["方式","1着","2着","3着","的中","的中率","回収率"],rows)}</details>`;
}

function accuracyPeriod(d) {
  const orders = orderTable(d.orders) + orderTable(d.legacy_orders || {}, true)
    + (d.orders_skipped ? `<p class="sub">直前予想とオッズの版が異なる${d.orders_skipped}Rは着順比較から除外しました。</p>` : "");
  const s = d.scores.all;
  if (!s) return orders || '<p class="sub">比較できる確定結果がまだありません。</p>';
  const methods = {raw:"補正なし", probability:"確率のみ", price:"倍率のみ", both:"両方"};
  const scores = Object.entries(d.scores).map(([bt,t])=>[BET_NAMES[bt] || "全体",t.n,
    ...[t.raw,t.prev,t.full,t.new].map(v=>v.toFixed(6))]);
  const roi = Object.entries(d.methods).map(([key,t])=>[methods[key],t.points,money(t.net),
    reviewRate(t.roi),reviewRate(t.stress),reviewRate(t.without_day)]);
  const bands = [["low","5%未満"],["mid","5〜20%未満"],["high","20%以上"]].filter(([k])=>d.bands[k]).map(([k,name])=>{
    const [n,h,p,q]=d.bands[k];
    return [name,n,pct(p,2),pct(q,2),pct(h,2)];
  });
  const gaps = (parts,label) => {
    if (!Object.keys(parts).length) return "";
    const rows = [["small","1.5倍未満"],["middle","1.5〜2倍未満"],["large","2倍以上"]].filter(([k])=>parts[k]).map(([k,name])=>{
      const [n,h,p,q,ref,y] = parts[k];
      return [name,n,pct(ref),pct(p),pct(q),pct(h),reviewRate(y)];
    });
    return accuracyTable(["比率","点数",label,"元","試験","的中率","回収率"],rows);
  };
  return `<div class="sub">${d.days}日・${d.races.toLocaleString()}レース・共通候補${s.n.toLocaleString()}件</div>
    <div class="error-pair"><div>確率の平均二乗誤差<b>${s.raw.toFixed(6)} → ${s.new.toFixed(6)}</b></div>
    <div>的中時の倍率誤差<b>${s.hits ? s.mae.toFixed(2)+" → "+s.adjusted.toFixed(2)+"倍" : "的中なし"}</b></div></div>
    <div class="sub">元の予測 → 試験補正。小さいほど正確です。倍率誤差は的中${s.hits}件の平均絶対誤差です。</div>
    <div class="sub">確率誤差の差（試験−元）の95%区間　${d.delta_interval ? d.delta_interval.map(n=>n.toFixed(6)).join("〜") : "5日未満のため未集計"}${d.delta_interval && d.delta_interval[0]<=0 && d.delta_interval[1]>=0 ? "。改善は未確認です。" : ""}</div>
    <details><summary>確率と倍率を別々に補正した収支</summary>
    ${accuracyTable(["補正","点数","収支","回収率","上位3件除外","1日除外"],roi)}
    <p class="sub">各方式とも同じ候補から期待値110%以上を上位3点まで、各100円換算。上位3件除外は購入額を固定して最大の払戻3件を差し引いた回収率。1日除外は購入日を1日ずつ外したときの最低回収率です。</p></details>
    <details><summary>確率の誤差と実際の的中率</summary>
    ${accuracyTable(["券種","件数","補正前","券種別","一律","試験"],scores)}
    <p class="sub">平均二乗誤差を比較。一律は学習できた券種すべてに補正を適用。試験は前日までの比較で誤差が減った券種に絞り、${s.changed}件の確率が変わりました。</p>
    ${accuracyTable(["予測帯","件数","補正前","試験","的中率"],bands)}</details>
    <details><summary>市場オッズと予測確率の差</summary>
    <p class="sub">複勝を除く共通候補を、予測確率が損益分岐点（取得倍率の逆数）の何倍かで分類。「元」が実際の的中率より高い区分では、元の予測が的中率を過大評価しています。</p>
    ${gaps(d.breakeven,"分岐点")}
    <p class="sub">市場支持率は全組の倍率がそろった券種で逆数の合計が1になるように補正した推定値です。</p>
    ${gaps(d.market,"市場") || '<div class="sub">市場支持率との比較は導入後の公開記録から集計します。</div>'}</details>
    ${orders}`;
}

function accuracyCard(data) {
  if (!data) return "";
  const hasData = s=>s?.[30]?.races || Object.keys(s?.[30]?.orders || {}).length || Object.keys(s?.[30]?.legacy_orders || {}).length || s?.[30]?.orders_skipped;
  if (!hasData(data.replay) && !hasData(data.published)) return "";
  const block = (title,source)=>`<section class="accuracy-window"><label>${title}
    <select aria-label="${title}の期間">${[30,7,3].map(n=>`<option value="${n}">直近${n}日</option>`).join("")}</select></label>
    ${[30,7,3].map(n=>`<div data-window="${n}" ${n===30?"":"hidden"}>${accuracyPeriod(source[n])}</div>`).join("")}</section>`;
  return `<div class="card accuracy"><h3>確率と払戻倍率の補正を検証</h3>
    <div class="sub">比較用の試験補正は公開する買い目には未反映です。今回の確率補正の対象　${data.enabled.map(k=>BET_NAMES[k]).join("・") || "なし"}</div>
    ${hasData(data.published) ? block("締切前の公開版",data.published) : '<p class="sub">公開版の結果は記録開始後に反映されます。</p>'}
    ${!hasData(data.replay) ? "" : hasData(data.published) ? `<details><summary>再計算も確認する</summary>${block("過去の候補で再計算",data.replay)}</details>` : block("過去の候補で再計算",data.replay)}</div>`;
}

function changeAccuracyPeriod(event) {
  const panel = event.target.closest(".accuracy-window");
  if (!panel) return;
  panel.querySelectorAll("[data-window]").forEach(el=>{ el.hidden = el.dataset.window !== event.target.value; });
}

function uncertaintyCard(r) {
  const u = (r.live ? r.pred_live : r.pred_pre)?.uncertainty;
  if (r.hold || !u) return "";
  return `<details class="card scenario"><summary>1着予測のばらつき　${Math.round(100*u.entropy)} / 100</summary>
    <div class="sub">0は1艇に集中、100は出走艇が横並び。的中率ではありません。<br>
    ${u.spread == null ? "比較できる別予測はありません。" : `${u.boat}号艇の1着確率は${u.models}通りの予測で最大${(100*u.spread).toFixed(1)}ポイントの差があります。`}</div></details>`;
}

function monitorCard(report) {
  if (!report?.stability) return "";
  const rate = n => n == null ? "－" : n.toFixed(1) + "%";
  const names = {base:"従来",calibrated:"補正",adaptive:"券種別"};
  const group = (name, parts) => `<details><summary>${name}</summary>
    <table class="stats"><thead><tr><th>区分</th><th>点数</th><th>収支（円）</th><th>回収率</th></tr></thead>
    <tbody>${Object.entries(parts).map(([k,[n,y]]) =>
      `<tr><td>${esc(k)}</td><td>${n}</td><td>${(y-100*n).toLocaleString()}</td><td>${rate(y/n)}</td></tr>`).join("")}</tbody></table></details>`;
  const risk = (label, s) => `<details><summary>${label}　${rate(s.roi)}（${s.points}点）</summary>
    <div class="sub">1日ずつ除いた最低回収率 ${rate(s.without_day)}<br>1場ずつ除いた最低回収率 ${rate(s.without_venue)}<br>
    ${s.timed ? `締切順で${s.timed}レース。最大連続不的中 ${s.misses}レース、最大連続赤字 ${s.streak}レース、最大累積赤字 ${s.deficit.toLocaleString()}円、資金の最大下落額 ${s.drawdown.toLocaleString()}円` : "締切順の記録を蓄積中です。"}
    </div>${group("日別",s.groups.date)}${group("場別",s.groups.venue)}${group("曜日別",s.groups.weekday)}</details>`;
  const guard = (label, s) => `<details><summary>${label}　${s.reasons.length ? "見合わせ" : "条件達成"}</summary>
    ${driftSummary(s)}
    <div class="sub">締切前の比較予想 ${s.points}点、回収率 ${rate(s.roi)}。直近3日の比較 ${s.count}件。<br>${s.reasons.map(esc).join("<br>")}</div></details>`;
  return `<div class="card"><h3>収益の安定性と自動切り替え</h3>
    <div class="sub">${esc(report.as_of)} 時点の回収率重視は${names[report.method]}方式。直近30日、各100円換算。締切前に公開した比較予想は${report.verified}レースです。</div>
    ${risk("取得時の回収率重視",report.recorded)}${risk("券種別の再計算",report.stability)}
    ${[report.base_drift,report.forward.drift,report.adaptive.forward.drift].some(d=>d?.alerts.length) ? '<p class="banner warn">一部の場・時間帯で確率誤差が悪化しています。各方式の内訳をご確認ください。</p>' : ""}
    ${report.base_drift ? `<details><summary>従来方式の場別・時間帯別の誤差</summary><p class="sub">${driftMessage(report.base_drift)}</p></details>` : ""}
    ${guard("補正方式",report.forward)}${guard("券種別方式",report.adaptive.forward)}
    <details><summary>不調の検出と採用停止の条件</summary>
      <p class="sub">直近3日の比較が30点未満、回収率が80%未満、または直近30日の最多払戻1レース分を差し引いた回収率が100%以下なら、その方式を採用しません。券種別・補正の順で条件を確認し、両方が未達なら従来に戻します。</p>
      <p class="sub">場別・締切時間帯別に直近3日をその前の27日と比較。双方10レース・候補100件以上で予測確率の平均二乗誤差が0.005以上かつ25%以上増えた区分を表示します。区分別の警告だけでは方式を変更しません。</p></details>
    <div class="sub">連続赤字と最大下落額は締切時刻があるレースのみ。見送りを除き、全券種の収支を合算。最大下落額は累積収支の最高値からその後の最安値までの差です。直近の確率誤差が従来方式を上回った方式は採用を停止します。</div></div>`;
}

function adaptiveCard(report) {
  const a = report?.adaptive;
  if (!a?.days) return "";
  const rate = v => v == null ? "－" : v.toFixed(1) + "%";
  const row = (name, r) => `<tr><td>${esc(name)}</td><td>${r.points}</td><td>${rate(r.roi)}</td><td>${rate(r.stress_roi)}</td><td>${rate(r.top3_roi)}</td></tr>`;
  const header = "<thead><tr><th>方式</th><th>点数</th><th>回収率</th><th>1件除外</th><th>3件除外</th></tr></thead>";
  const settings = Object.entries(a.settings).map(([bt,x]) =>
    `<tr><td>${esc(BET_NAMES[bt])}</td><td>${pct(x.threshold,0)}</td><td>${x.support}</td><td>${pct(x.p_weight,0)}</td><td>${pct(x.odds_weight,0)}</td></tr>`).join("");
  const err = (m,n) => m.n ? `${m.old.toFixed(n)} → ${m.new.toFixed(n)}（${m.n}件）` : "－";
  return `<div class="card"><h3>券種別の学習と高配当の影響</h3>
    <div class="sub">${a.active ? "回収率重視に採用中" : "検証中・買い目には未反映"}。前日までの情報で各日を再計算した${a.days}日・${a.races}レースの参考値。各100円換算で購入額は固定し、払戻の上位1件・3件を差し引いて比較します。</div>
    <table class="stats">${header}<tbody>${row("従来", a.base)}${row("補正", a.calibrated)}${row("券種別", a.adaptive)}</tbody></table>
    <div class="sub">券種別方式の見送り ${a.adaptive.skip}レース（うち過去の収支による除外 ${a.blocked}）。</div>
    <details><summary>券種ごとの回収率と学習結果</summary>
    <table class="stats">${header.replace("方式","券種")}<tbody>${Object.entries(a.by_type).map(([k,r]) => row(BET_NAMES[k],r)).join("")}</tbody></table>
    <table class="stats"><thead><tr><th>券種</th><th>期待値下限</th><th>点数</th><th>確率補正</th><th>倍率補正</th></tr></thead><tbody>${settings}</tbody></table>
    <div class="sub">下限は前日までの候補で比較し、30点未満なら110%を使用。右2列は各補正モデルの配分で、残りは元の確率と従来の想定倍率を使います。倍率は的中時の払戻から推定し、30的中未満は時間帯・オッズ帯の平均で補います。<br>
    誤差（従来 → 券種別）<br>確率の平均二乗誤差 ${err(a.brier,5)}<br>的中時の倍率の平均絶対誤差 ${err(a.mae,2)}<br>
    14日以上、3方式とも1,000点以上、共通の的中30件以上で判定。両誤差が従来より小さく、収支が他の2方式を上回り、除外前後の各回収率が他の2方式と100%を上回る場合に再計算の条件を満たします。採用には締切前に保存した比較予想の検証も必要です。</div></details></div>`;
}

function validationCard(report) {
  if (!report || !report.days) return "";
  const rate = n => n == null ? "－" : n.toFixed(1) + "%";
  const error = (label, metric, digits) => metric?.n
    ? `<br>${label}（${metric.n}件） ${metric.old.toFixed(digits)} → ${metric.new.toFixed(digits)}` : "";
  const row = (label, m) => `<tr><td>${label}</td><td>${m.points.toLocaleString()}点</td><td>${m.skip}</td><td>${rate(m.roi)}</td><td>${rate(m.stress_roi)}</td></tr>`;
  return `<div class="card"><h3>回収率重視の検証</h3>
    <div class="sub">${esc(report.as_of)} 時点で${report.adaptive?.active ? "券種別方式" : report.active ? "新方式" : "従来方式"}を採用。前日までの${report.days}日・${report.races}レースを各100円で再計算した参考値です。</div>
    <table class="stats"><thead><tr><th>方式</th><th>点数</th><th>見送り</th><th>回収率</th><th>最大除外</th></tr></thead>
    <tbody>${row("従来", report.current)}${row("新", report.candidate)}</tbody></table>
    <div class="sub">見送りは買い目がないレース数。最大除外は購入額を変えず、各方式で最大の払戻1件を差し引いた回収率です。</div>
    <details><summary>新方式の採用条件</summary><div class="sub">新方式は確率とオッズを補正して最大3点に絞ります。直近30日で${report.min_days}日以上、両方式とも${report.min_points}点以上、共通の評価対象で的中30件以上が必要です。確率・オッズの誤差と収支が改善し、通常・最大除外の両方で回収率が従来方式と100%を上回ると再計算の条件を満たします。別途、締切前の比較予想も検証します。将来の利益は保証されません。<br>誤差は従来 → 新の順で、小さいほど良好です。${error("予測確率の平均二乗誤差", report.brier, 5)}${error("的中時のオッズの平均絶対誤差", report.mae, 2)}</div></details></div>`;
}

const reviewRate = v => v == null ? "－" : v.toFixed(1)+"%";
const reviewCI = pair => pair ? pair.map(v=>v.toFixed(1)).join("〜")+"%" : "日数不足";

const plans = {
  base:"従来", adaptive:"券種別", head1:"同じ1着は1点", head2:"同じ1着は2点",
  top1:"上位1点", top2:"上位2点", diverse:"相関を抑制", variable:"点数可変", limited:"倍率上限"
};
const money = n => (n>0 ? "+" : "") + n.toLocaleString("ja-JP") + "円";

function profitChart(data, first, second) {
  const series = [first,second].map(k => [0,...data.methods[k].curve]);
  const days = ["開始",...data.dates.map(d=>d.slice(5).replace("-","/"))];
  const min = Math.min(...series.flat()), max = Math.max(...series.flat());
  const unit = Math.max(100, 100*Math.ceil((max-min)/400));
  const lo = Math.floor(min/unit), hi = Math.max(lo+1, Math.ceil(max/unit));
  const x = i => 62 + i*285/(days.length-1);
  const y = v => 13 + 135*(hi-v/unit)/(hi-lo);
  const grid = [];
  for(let j=lo;j<=hi;j++) {
    const amount = j*unit, top = y(amount);
    grid.push(`<line x1="61" y1="${top}" x2="348" y2="${top}" stroke="${j===0?"#8095aa":"#e5eaf0"}"/>
      <text x="55" y="${top+4}" text-anchor="end">${amount.toLocaleString("ja-JP")}</text>`);
  }
  const labels=days.map((d,i)=>i===days.length-1 || (i%Math.ceil(days.length/6)===0 && x(days.length-1)-x(i)>41)
    ? `<text x="${x(i)}" y="168" text-anchor="middle">${esc(d)}</text>`:"").join("");
  const lines=series.map((values,j)=>`<g stroke="${j?"#ba4c0a":"#155694"}" stroke-width="2.6">
    <polyline points="${values.map((v,i)=>x(i)+","+y(v)).join(" ")}" ${j?'stroke-dasharray="6 3"':""} fill="none"/>
    ${values.map((v,i)=>`<circle cx="${x(i)}" cy="${y(v)}" r="2.4" fill="white"><title>${esc(days[i])} ${plans[j?second:first]} ${money(v)}</title></circle>`).join("")}</g>`).join("");
  const legend = [first,second].map(k=>{
    const m=data.methods[k];
    return `<div><strong>${plans[k]}</strong><b>${money(m.net)}</b><small>${m.points.toLocaleString()}点・${reviewRate(m.roi)}</small></div>`;
  }).join("");
  return `<div class="curve-key">${legend}</div>
    <svg class="profit-plot" viewBox="0 0 372 178" role="img" aria-label="日別累積収支（円）。実線は${plans[first]}、破線は${plans[second]}">${grid.join("")}${labels}${lines}</svg>
    <details><summary>日別の累積収支（円）</summary>
    <table><thead><tr><th>日付</th><th class="num">${plans[first]}</th><th class="num">${plans[second]}</th></tr></thead>
    <tbody>${days.map((d,i)=>`<tr><td>${esc(d)}</td>${series.map(s=>`<td class="num">${money(s[i])}</td>`).join("")}</tr>`).join("")}</tbody></table></details>`;
}

function driftMessage(d) {
  return !d.checked ? "場別・時間帯別の比較は記録不足です。" :
    d.alerts.length ? d.alerts.map(a=>`${esc(a.label)}　${a.old.toFixed(4)} → ${a.recent.toFixed(4)}（${a.counts.join(" → ")}件）`).join("<br>") :
    `比較できた${d.checked}区分で誤差の悪化は検出されませんでした。`;
}

function driftSummary(s) {
  if (!s.drift) return "";
  return `<p class="sub">直近3日の回収率 ${reviewRate(s.recent_roi)}（${s.recent_points}点）<br>
    最多払戻の1レース分を差し引いた回収率 ${reviewRate(s.robust)}<br>${driftMessage(s.drift)}</p>`;
}

function equalBudget(e) {
  if (!e.races) return '<p class="sub">全9方式が選んだ共通レースはまだありません。</p>';
  const rows = Object.entries(e.methods).map(([name,m])=>`<tr><td>${plans[name]}<br><small>${money(m.net)}</small></td>
    <td class="num">${reviewRate(m.roi)}</td>
    <td class="num">${reviewRate(m.capped)}</td><td class="num">${reviewRate(m.stress)}</td></tr>`).join("");
  return `<details><summary>同じ予算で比較　${e.races}R</summary>
    <p class="sub">全9方式が1点以上を選んだ${e.days}日・${e.races}レースのみ。各方式で1レース${e.budget}円を点数で均等に割った理論値です。端数を含み、見送りの効果は含みません。</p>
    <div class="odds-scroll"><table class="budget"><thead><tr><th>方式・収支</th><th class="num">回収率</th>
      <th class="num">${e.cap}倍上限</th><th class="num">最大除外</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="sub">投入額を固定し、各レースの払戻合計を予算の${e.cap}倍までに制限した場合と、最大の1レースの払戻を差し引いた場合を別々に試しています。</p></details>`;
}

function changeExample(label, row) {
  if (!row) return "";
  const bets = xs => xs.map(([bt,c,y])=>`${BET_NAMES[bt]} ${esc(c)}（払戻${y.toLocaleString()}円）`).join("、") || "なし";
  return `<p class="sub"><strong>${label}　${money(row.delta)}</strong><br>${esc(row.day)} ${esc(row.venue)} ${row.race}R<br>
    外した買い目　${bets(row.removed)}<br>加えた買い目　${bets(row.added)}</p>`;
}

function studyPanel(data) {
  if (!data) return "";
  const budget = equalBudget(data.equal);
  if (!data.detailed) return budget + '<p class="sub">買い目の変更内訳は記録開始後の公開版から集計します。</p>';
  const rate = ([n,y])=>reviewRate(n ? y/n : null);
  const amounts = ([n,y]) => `${n}点・${rate([n,y])}・${money(y-100*n)}`;
  const [skipped, lost] = data.changes.screen.removed.quinella || [0,0];
  const rows = Object.entries(data.bands).map(([band,pair])=>`<tr><td>${esc(band)}</td><td class="num">${pair[0]}</td><td class="num">${rate(pair)}</td></tr>`).join("");
  const change = (name,label)=>{
    const m = data.changes[name];
    const parts = (group,sign)=>Object.entries(group).map(([bt,[n,paid]])=>
      `${BET_NAMES[bt]} ${n}点 ${money(sign*(paid-100*n))}`).join("、") || "なし";
    return `<details><summary>${label}　${money(m.delta)}</summary>
      <p class="sub">変更した${m.better+m.worse+m.flat}Rのうち改善${m.better}R・悪化${m.worse}R・同額${m.flat}R。<br>
      外した効果　${parts(m.removed,-1)}<br>加えた効果　${parts(m.added,1)}</p>
      ${changeExample("最大の改善",m.best)}${changeExample("最大の悪化",m.worst)}</details>`;
  };
  return budget + `<details><summary>買い目変更による収支差　${data.detailed}R</summary>
    <p class="sub">券種別方式と比較できる${data.detailed}レース。1点100円で、見送りによる差も含みます。</p>
    ${change("diverse","相関を抑制")}${change("variable","点数可変")}${change("screen","2連複の追加条件")}
    <p class="sub">2連複の補正後期待値別の内訳</p>
    ${rows ? `<table><thead><tr><th>期待値帯</th><th class="num">点数</th><th class="num">回収率</th></tr></thead><tbody>${rows}</tbody></table>` : '<p class="sub">対象なし</p>'}
    <p class="sub">2連複の見送り ${skipped}点・見送った分の払戻 ${lost.toLocaleString()}円</p>
    <p class="sub">全券種の合計<br>適用前　${amounts(data.before)}<br>適用後　${amounts(data.after)}</p>
    <p class="sub">追加条件は比較専用。前日までの30日間で2連複の候補が30点以上あり、最大払戻1件を差し引いても回収率100%を超えた下限を使います。条件がそろわない日は2連複を見送り、補充しません。</p></details>`;
}

function portfolioPanel(data, source, study) {
  if (!data?.dates?.length) return "";
  const select = (label,k) => `<label>${label}<select>${Object.entries(plans).map(([key,text])=>
    `<option value="${key}" ${key===k?"selected":""}>${text}</option>`).join("")}</select></label>`;
  const rows = Object.entries(plans).map(([k,label])=>{
    const m = data.methods[k];
    return `<tr><td>${label}</td><td class="num">${m.points}</td><td class="num">${reviewRate(m.roi)}</td>
      <td class="num">${reviewRate(m.stress)}</td><td class="num">${m.timed ? m.misses : "－"}</td>
      <td class="num">${m.timed ? m.drawdown.toLocaleString() : "－"}</td><td class="num">${reviewCI(m.ci)}</td></tr>`;
  }).join("");
  const counts=Object.entries(plans).map(([k,label])=>`<tr><td>${label}</td>${data.methods[k].counts.map(n=>`<td class="num">${n}</td>`).join("")}</tr>`).join("");
  return `<section class="portfolio" data-comparison="${source}">
    <div class="sub">${source==="published"?"締切前の公開版による比較":"過去の取得候補で再計算"}　${data.dates.length}日・${data.races}R・各100円</div>
    <div class="curve-inputs">${select("実線","adaptive")}${select("破線","variable")}</div>
    <div class="curve-result" aria-live="polite">${profitChart(data,"adaptive","variable")}</div>
    <details><summary>9方式の回収率と最大下落額</summary>
    <div class="odds-scroll"><table><thead><tr><th>方式</th><th>点数</th><th>回収率</th><th>上位3件除外</th><th>連敗</th><th>下落額（円）</th><th>95%信頼区間</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <div class="sub">投入額を変えず払戻上位3件を除外。連敗は最長の連続不的中、下落額は累積収支のピークからの最大下落で、ともに締切順が分かる分を集計します。</div></details>
    <details><summary>点数別のレース数</summary>
    <table><thead><tr><th>方式</th><th class="num">見送り</th><th class="num">1点</th><th class="num">2点</th><th class="num">3点以上</th></tr></thead><tbody>${counts}</tbody></table></details>
    ${studyPanel(study)}
    </section>`;
}

function portfolioCard(data, study) {
  if (!data?.replay && !data?.published) return "";
  return `<div class="card"><h3>買い目の選び方と仮想収支</h3>
    <div class="sub">比較専用。追加の7方式は実際の買い目に反映していません。購入点数や見送りの数が異なるため、収支と回収率を合わせて確認してください。</div>
    ${study ? `<div class="sub">今回の比較用2連複　${study.quinella_cut == null ? "見送り" : "補正後期待値"+Math.round(study.quinella_cut*100)+"%以上"}</div>` : ""}
    ${data.published ? portfolioPanel(data.published, "published", study?.published) : '<p class="sub">公開版の実績は導入後の結果照合から集計します。</p>'}
    ${data.published ? `<details><summary>過去の候補でも比較する</summary>${portfolioPanel(data.replay,"replay",study?.replay)}</details>` : portfolioPanel(data.replay,"replay",study?.replay)}
    <details><summary>各方式の違い</summary><div class="sub">券種別の上位3点から、同じ艇を1着とする単勝・2連単・3連単を1点または2点までに制限した場合と、上位1点・2点までに絞った場合を比較します。<br>
    相関を抑制する方式は、通常6艇の着順120通りを等重みで比較し、同時に的中しやすい組を減らします。点数可変は収益の見込みとばらつきから見送りを含む最大3点を選びます。倍率上限は想定倍率を30倍までとして選び、集計には実際の払戻を使います。</div></details></div>`;
}

function priceCard(errors) {
  if (!errors?.all) return "";
  const render = (name,table) => `<details ${name==="全券種"?"open":""}><summary>${name}（${table[0][0]}件）</summary>
    <table><thead><tr><th>締切まで</th><th class="num">取得倍率</th><th class="num">従来補正</th><th class="num">券種別補正</th></tr></thead>
    <tbody>${[5,3,1,0].map(t=>`<tr><td>${t?t+"分前":"最終"}</td>${table[t].slice(1).map(n=>`<td class="num">${n.toFixed(2)}</td>`).join("")}</tr>`).join("")}</tbody></table></details>`;
  return `<div class="card"><h3>締切までの時間と払戻倍率の誤差</h3>
    <div class="sub">4時点で比較できる同じ的中組について、実際の払戻倍率との差を絶対値で平均（倍）。小さいほど正確です。返還・特払いを除き、複勝の取得倍率は下限を使用。復元分は当時の候補と前日までの実績から補正を再計算しています。</div>
    ${render("全券種",errors.all)}${KEYS.filter(k=>errors[k]).map(k=>render(BET_NAMES[k],errors[k])).join("")}</div>`;
}

function executionCard(data) {
  if (!data?.groups?.final) return "";
  const g = data.groups, d = data.drops;
  const label = k=>k==="0" ? "最終" : k+"分前";
  const stats = pairs=>accuracyTable(["区分","R","点数","収支","回収率"],pairs.filter(([,s])=>s).map(([name,s])=>
    [name,s.races,s.points,money(s.net),reviewRate(s.roi)]));
  const dayRows = data.days.map(({date,full,other})=>{
    const rate = ([r,n,y])=>r+"R・"+reviewRate(n ? y/n : null);
    return [date.slice(5),rate(full),rate(other)];
  });
  const prices = [["20%以上低下",d.drop],["その他",d.other]].map(([name,[n,y,h,early,last]])=>
    [name,n,reviewRate(n?y/n:null),h,h?money(last-early):"－",h?money(y-early):"－"]);
  const skipped = g.skipped;
  const timed = ["5","3","1","0"].map(k=>{
    const t=data.scores[k];
    return [label(k),t.days,t.points,reviewRate(t.roi),reviewRate(t.worst)];
  });
  return `<div class="card accuracy execution"><h3>公開と更新のタイミング</h3>
    <p class="sub">回収率重視の最終公開版。直近30日内の${data.days.length}日間、1点100円換算。4時点は締切5分前・3分前・1分前・最終です。</p>
    ${stats([["4時点あり",g.full],["一部なし",g.other],["全体",g.final]])}
    <p class="sub">レースの構成が異なるため、この差だけで公開を早める効果は判断できません。</p>
    ${data.detail_dates?.length ? `<div class="sub">初回公開・買い目変更・急落の詳細記録は${esc(data.detail_dates[0])}〜${esc(data.detail_dates.at(-1))}の${data.detail_dates.length}日分です。</div>` : ""}
    <details><summary>日別の差と初回公開の時刻</summary>
    ${accuracyTable(["日付","4時点あり","一部なし"],dayRows)}
    ${g.first_early || g.first_delivery || g.first_acquisition || g.first_unknown ?
      `<p class="sub">公開時刻を追えたレースの初回公開で分類。5分前に間に合わなかった場合、最初に公開したオッズの取得時刻で区別します。</p>
       ${stats([["5分前まで",g.first_early],["取得が後",g.first_acquisition],["公開だけ後",g.first_delivery],["時刻不明",g.first_unknown]])}` : ""}
    </details>
    <details><summary>5分前からの買い目変更とオッズ急落</summary>
    <p class="sub">詳細記録がある4時点共通の${(g.updates_changed?.races||0)+(g.updates_same?.races||0)}R中、オッズ再取得は${data.counts.refreshed||0}R。買い目が変わったレースで変更前後を比較します。</p>
    ${stats([["変更前",g.changed_before],["変更後",g.updates_changed],["変更なし",g.updates_same]])}
    <p class="sub">5分前の買い目を最終公開版の取得倍率まで追跡。複勝・返還・特払いを除き、比較できなかった${data.counts.unknown||0}点は集計外です。</p>
    ${accuracyTable(["倍率変化","点数","回収率","的中","最終との差","確定との差"],prices)}
    <p class="sub">差額は的中分のみ。5分前の想定払戻を基準に、最終取得倍率での想定額と実際の払戻額の差をそれぞれ表示します。取得時の倍率で払戻は確定しません。</p></details>
    <details><summary>見送りの仮想収支${skipped?"　"+money(skipped.net):""}</summary>
    <p class="sub">最終公開版で回収率重視が0点のとき、同じ版の期待値重視の候補を全点選んだ場合の収支です。未取得と保留は含みません。</p>
    ${skipped ? stats([["見送り",skipped]]) : '<p class="sub">比較対象なし</p>'}
    <p class="sub">両方とも0点　${g.empty?.races||0}R</p></details>
    <details><summary>更新時刻の検証　${data.ready?label(data.selected)+"を試験中":"記録を蓄積中"}</summary>
    <p class="sub">前日までの共通レースで、購入日を1日ずつ外した最低回収率が最も高い時点を試します。全時点で5日・100点に届くまでは最終版を使用。公開中の買い目は変わりません。</p>
    ${accuracyTable(["時点","購入日数","点数","回収率","1日除外"],timed)}
    <h4>新しいレースでの検証</h4>
    <p class="sub">${esc(data.cutoff)}より後、4時点で同じルールを締切前に記録できたレースだけで比較します。</p>
    ${g.holdout_choice ? stats([["事前選択",g.holdout_choice],["最終",g.holdout_final],["5分前",g.holdout_five]]) : '<p class="sub">新しい結果を待っています。</p>'}
    </details></div>`;
}

function timingCard(report) {
  const timing = report?.timing;
  if (!timing) return "";
  const panels = [["hit","的中重視"],["value","期待値重視"],["return","回収率重視"]].map(([key,title])=>{
    const m = timing.modes[key];
    if (!m.covered) return "";
    const rows = [5,3,1,0].map(t=>{
      const x = m.paired[t];
      return `<tr><td>${t ? t+"分前" : "最終"}</td><td>${x.points}</td><td>${reviewRate(x.roi)}</td><td>${reviewCI(x.ci)}</td></tr>`;
    }).join("");
    return `<details ${key==="value" ? "open" : ""}><summary>${title}　最終版全体 ${reviewRate(m.roi)}（${m.covered}R）</summary>
      <div class="sub">4時点すべてで比較できた${m.paired[0].races}Rに限定した成績</div>
      <table class="stats"><thead><tr><th>締切まで</th><th>点数</th><th>回収率</th><th>95%信頼区間</th></tr></thead><tbody>${rows}</tbody></table></details>`;
  }).join("");
  if (!panels) return "";
  return `<div class="card"><h3>公開時刻別の回収率</h3>
    <div class="sub">直近30日内の${timing.days}日分（うちGitHubから復元 ${timing.restored}日）。各時点で最後に公開成功を確認した版を使用。最終版全体には途中から予想が出たレースも含みます。</div>
    ${panels}<div class="sub">同じ版が複数の時点に残る場合があります。区間は日ごとに5,000回再抽出した概算です。購入対象がある日が5日未満なら表示しません。短期間の差から有利な時刻は断定できません。</div></div>`;
}

function diagnosisCard(report) {
  const d = report?.diagnostics;
  if (!d?.methods?.adaptive) return "";
  const labels = {base:"従来",calibrated:"補正",adaptive:"券種別"};
  const yen = n => n.toLocaleString()+"円";
  const roi = (y,n) => reviewRate(n ? y/n : null);
  const panels = Object.entries(d.methods).map(([key,x])=>{
    const t = x.totals, s = x.span;
    const linked = t.linked_n || 0, paid = t.linked_yen || 0;
    const period = a => esc(a[0].slice(5))+" "+esc(a[1]);
    return `<details><summary>${labels[key]}　${roi(t.yen,t.n)}（95%信頼区間 ${reviewCI(x.ci)}）</summary>
      <div class="sub">${x.timed ? `最大連続不的中 ${x.misses}R・連続赤字 ${x.streak}R` : "締切順の記録なし"}
      ${s ? `<br>${period(s.start)}〜${period(s.end)}の連続不的中で${yen(s.net)}。うち1着艇の重なり ${s.linked}R。` : ""}
      ${x.worst ? `<br>期間内の最大赤字は${BET_NAMES[x.worst]} ${yen(x.losses[x.worst])}。` : ""}
      <br>同一券種・組番の重複 ${t.duplicates||0}点。複数点の${t.multi||0}R中、1着艇が重なるのは${t.linked||0}R。
      <br>重なりあり ${roi(paid,linked)}（${linked}点）／その他 ${roi(t.yen-paid,t.n-linked)}（${t.n-linked}点）</div></details>`;
  }).join("");
  const days = Object.keys(d.methods.adaptive.days).sort().reverse().map(day=>{
    const a = d.methods.adaptive.days[day], b = d.methods.base.days[day];
    const reasons = {adjustment:"確率・倍率補正", group:"レース見送り", threshold:"券種別下限", limit:"上位3点まで"};
    const rows = Object.entries(d.removed[day]||{}).map(([k,v]) =>
      `<tr><td>${reasons[k]}</td><td>${v.n}</td><td>${yen(v.yen)}</td><td>${yen(v.yen-100*v.n)}</td></tr>`).join("");
    return `<details><summary>${esc(day.slice(5))}　従来 ${roi(b.yen,b.n)} → 券種別 ${roi(a.yen,a.n)}</summary>
      <div class="sub">券種別は${a.races}R・${a.n}点、的中${a.hit}R、払戻${yen(a.yen)}。うち1着艇の重なりがあるレースは${a.linked||0}R・${a.linked_n||0}点、払戻${yen(a.linked_yen||0)}。</div>
      ${rows ? `<table class="stats"><thead><tr><th>除外理由</th><th>点数</th><th>払戻</th><th>収支</th></tr></thead><tbody>${rows}</tbody></table>` : ""}</details>`;
  }).join("");
  return `<div class="card"><h3>連敗と買い目の集中</h3><div class="sub">3方式を過去の候補で再計算。単勝・2連単・3連単で同じ艇の1着を複数回選ぶと、外れ方が重なります。95%信頼区間は日単位の参考値です。</div>
    ${panels}<details><summary>従来方式から除外した買い目の日別内訳</summary>
    <div class="sub">最初に該当した除外理由で分類。表の収支は除外した買い目を各100円で買った場合です。券種別で新たに加わった買い目は含みません。</div>${days}</details></div>`;
}

function liveCoverage(days, current) {
  const rows = days.map(d => d.delivery?.coverage).filter(Boolean);
  const sum = {published:0, unconfirmed:0, missing:0, held:0};
  for (const row of rows) {
    for (const key of Object.keys(sum)) sum[key] += row[key];
  }
  function line(label, counts) {
    if (!counts) return "";
    const {published, unconfirmed, missing, held} = counts;
    const total = published + unconfirmed + missing + held;
    if (!total) return "";
    return `<p class="sub">${label}　<strong>${pct(published/total)}（${published}/${total}R）</strong><br>
      公開未確認 ${unconfirmed}R ／ 直前予想なし ${missing}R ／ 保留 ${held}R</p>`;
  }
  const result = line(esc(current?.date || "")+" 速報", current?.coverage)
    + line("確定 "+rows.length+"日間", sum);
  return result ? `<h4>直前予想の締切前公開率</h4>${result}
    <div class="sub">結果を取得したレースが対象。公開未確認は直前予想を作成したものの、締切前の最終公開版で確認できなかったレースです。</div>` : "";
}

function pendingCard(pending) {
  if (!pending?.length) return "";
  return `<details class="card" open><summary>成績の照合待ち　${pending.length}日分</summary>
    <p class="sub">照合が済むまで成績を確定せず、選手の平均ST・調子は古い日から順に反映します。</p>
    ${pending.map(d=>`<p><strong>${esc(d.date)}</strong>　${esc(d.reason)}</p>
      <div class="sub">${d.retry_at ? "再取得可能 "+fmtTime(d.retry_at)+" 以降　" : ""}${d.applied_through ? "選手データは"+esc(d.applied_through)+"まで反映" : ""}</div>
      ${d.races?.length ? `<details><summary>未確認のレース　${d.races.length}R</summary>
        ${d.races.map(x=>`<p class="sub">${esc(venueNames[x.jcd] || x.jcd)} ${esc(x.rno)}R　${esc(x.reason)}</p>`).join("")}</details>` : ""}`).join("")}</details>`;
}

function publicationWindows(days, current) {
  const confirmed = days.map(d=>d.delivery?.windows).filter(x=>x?.n);
  function table(label, groups) {
    const n = groups.reduce((s,g)=>s+g.n,0);
    if (!n) return "";
    const rows = [5,3,1,0].map(m=>{
      const counts = ["live","odds"].map(key=>{
        const count = groups.reduce((s,g)=>s+g[m][key],0);
        return pct(count/n)+"（"+count+"R）";
      });
      return [m ? m+"分前" : "最終",...counts];
    });
    return `<p class="sub">${label}・結果あり ${n}R</p>${accuracyTable(["締切","直前予想","オッズ"],rows)}`;
  }
  const tables = table(esc(current?.date)+" 速報",current?.windows ? [current.windows] : [])
    + table("確定 "+confirmed.length+"日間",confirmed);
  const codes = {program:"番組表の枠不足・重複",held:"選手交代で保留",unconfirmed:"作成済み・締切前の公開未確認",budget:"公開を優先して延期",
    waiting:"展示待ち",limit:"追加更新の件数上限",blocked:"取得拒否・取得停止",late:"処理中に締切",
    incomplete:"展示情報が不完全",parse:"ページ解析失敗",fetch:"通信障害・再試行待ち",
    prediction:"予想計算失敗",deadline:"延長時刻を再確認できず",rescheduled:"時刻変更で取得対象外",unknown:"記録なし"};
  function issueDetails(report, dated = false) {
    if (!report?.issues?.length) return "";
    const issues = report.issues;
    const byReason = new Map();
    for (const x of issues) {
      const name = codes[x.code] || codes.unknown;
      if (!byReason.has(name)) byReason.set(name,[]);
      byReason.get(name).push(esc(x.venue)+esc(x.rno)+"R"+(x.at ? "（"+fmtTime(x.at)+"）" : ""));
    }
    const reasons = [...byReason].sort((a,b)=>b[1].length-a[1].length).map(([name,items])=>
      `<p><b>${esc(name)}　${items.length}R</b><br><span class="sub">${items.join("、")}</span></p>`).join("");
    return `<details><summary>${dated ? esc(report.date)+"　" : ""}直前予想が届かなかったレース　${issues.length}R</summary>
      <p class="sub">${esc(report.date)}の結果取得分。最後に記録した状態別に表示します。</p>${reasons}</details>`;
  }
  const past = days.map(d=>d.delivery).filter(d=>d?.issues?.length)
    .sort((a,b)=>b.date.localeCompare(a.date)).slice(0,7);
  return (tables ? `<details><summary>締切何分前に公開できたか</summary>${tables}
    <p class="sub">各時点の最終公開版で集計。未取得と保留も分母に含みます。過去の未記録日は除きます。</p></details>` : "")
    + issueDetails(current)
    + (past.length ? `<details><summary>直前予想が届かなかった日（直近${past.length}日分）</summary>
      ${past.map(d=>issueDetails(d,true)).join("")}</details>` : "");
}

function modeBudget(days) {
  // 同じレース、同じ金額を各方式の全点に均等配分。端数は最後にだけ丸める。
  const modes = ["hit","value","return"];
  const totals = [];
  for (const day of days) {
    const item = {n:0,paid:[0,0,0]};
    for (const race of day.list || []) {
      const v = race.published;
      if (!v || v.hold || !modes.every(m=>v[m])) continue;
      const shares = modes.map(m=>{
        let points = 0, yen = 0;
        for (const [n,pay] of Object.values(v[m])) {points+=n; yen+=pay;}
        return points ? yen/(100*points) : null;
      });
      if (shares.some(x=>x == null || !Number.isFinite(x))) continue;
      shares.forEach((share,i)=>item.paid[i]+=1000*share);
      item.n++;
    }
    if (item.n) totals.push(item);
  }
  const n = totals.reduce((s,d)=>s+d.n,0);
  if (!n) return "";
  const rows = ["的中重視","期待値重視","回収率重視"].map((name,i)=>{
    const paid = totals.reduce((s,d)=>s+d.paid[i],0);
    const rates = totals.length>1 ? totals.map(d=>(paid-d.paid[i])/(1000*(n-d.n))) : [];
    return [name,money(Math.round(paid-1000*n)),pct(paid/(1000*n)),
      rates.length ? pct(Math.min(...rates))+"〜"+pct(Math.max(...rates)) : "－"];
  });
  return `<details class="mode-budget"><summary>同じ予算での収支比較　${n}R</summary>
    <p class="sub">締切前の公開版で3方式とも買い目がある${totals.length}日間。1Rあたり各方式1,000円、合計${(n*1000).toLocaleString()}円ずつで比較します。</p>
    ${accuracyTable(["方式","収支","回収率","1日除外"],rows)}
    <p class="sub">全券種の各点に均等配分した仮想計算です。100円未満の端数を含み、実際の購入額とは異なります。見送り・保留を除外。1日除外は各日を順に外した最低〜最高の回収率です。</p></details>`;
}

function deliveryCard(days, current) {
  const recorded = days.filter(d => d.published);
  const info = current?.attempts ? `<div class="sub">${esc(current.date)} 前回までの更新処理の公開成功率 ${pct(current.successes/current.attempts)}（${current.successes}/${current.attempts}回）。開始から公開まで平均 ${current.average == null ? "－" : current.average+"秒"}。最終成功 ${fmtTime(current.last)}</div>` : "";
  const delay = current?.quotes ? `<div class="sub">オッズ取得から初回公開まで平均 ${current.odds_delay}秒。公開した${current.quotes}件のうち締切前は${current.on_time}件。</div>` : "";
  if (!recorded.length && !info && !current?.windows) return "";
  const modes = [["hit","的中重視"],["value","期待値重視"],["return","回収率重視"]];
  const totals = modes.map(([key,label]) => {
    const agg = zero();
    recorded.forEach(d => addAgg(agg,d.published[key]));
    return [label,agg];
  });
  return `<div class="card"><h3>締切前に公開できた予想</h3>${info}${delay}
    ${liveCoverage(recorded, current)}
    ${publicationWindows(recorded, current)}
    ${modeBudget(recorded)}
    ${recorded.length ? `<div class="sub">公開記録のある${recorded.length}日間・各100円換算<br>${totals.map(([label,a]) => totalReturn(label,a)).join("<br>")}</div>
    <table class="stats">${head()}<tbody>${totals.map(([label,a]) => row(label,a,true)).join("")}</tbody></table>` : '<div class="sub">公開後、翌日の結果照合から集計します。</div>'}
    <div class="sub">締切より前にGitHub Pagesの公開成功を確認した最後の版で集計。未公開・保留は除外します。端末への到着時刻とは異なります。</div></div>`;
}

function staleRace(r, now) {
  const left = deadlineDate(TODAY.date,r.deadline) - now;
  if (r.hold || left <= 0 || r.result) return "";
  const messages = [];
  if (r.live && r.live_at && now-Date.parse(r.live_at) >= 10*60000) messages.push("直前予想が10分以上前");
  if (!r.live && left <= 5*60000) messages.push("朝予想のみ");
  if (r.odds_at) {
    const source = /^\d\d:\d\d$/.test(r.odds_updated) ? deadlineDate(TODAY.date,r.odds_updated) : Infinity;
    if (now-Math.min(source,Date.parse(r.odds_at)) >= 5*60000) messages.push("オッズが5分以上前");
  }
  return messages.join("・");
}

function pollingInterval(now) {
  const [name,j,rno] = page();
  const near = name !== "stats" && !TODAY?.stale && TODAY?.venues.some(v =>
    (name !== "race" || v.jcd === +j) && v.races.some(r => {
      if (r.cancelled || r.result || (name === "race" && r.rno !== +rno)) return false;
      const remaining = deadlineDate(TODAY.date,r.deadline) - now;
      return remaining > 0 && remaining <= 10*60000;
    }));
  return near ? 30000 : 300000;
}

function statsHTML(months, report, delivery, pending, challenger) {
  const days = {};
  months.forEach((M) => Object.assign(days, M.days));
  const all = Object.values(days);
  let h = `<h2>成績（予想した買い目を100円ずつ買った場合）</h2>
    <div class="sub" style="padding:0 4px 6px">各欄の上が的中率（1点でも当たったレースの割合）、下が回収率。</div>`;
  h += pendingCard(pending);
  h += challengerCard(days, challenger);
  h += triStats(all);
  h += winBlendStats(all, days);
  h += insideStats(all);
  h += deliveryCard(all, delivery);
  h += executionCard(report?.execution);
  h += accuracyCard(report?.accuracy);
  h += portfolioCard(report?.portfolios, report?.study);
  h += timingCard(report);
  h += priceCard(report?.timing?.errors);
  h += diagnosisCard(report);
  h += monitorCard(report);
  h += adaptiveCard(report);
  h += validationCard(report);
  h += block(`通算 ${all.length}日`, all);
  months.slice().reverse().forEach((M) => { h += block(`${M.month}`, Object.values(M.days)); });
  const dk = Object.keys(days).sort().reverse().slice(0, 31);
  h += `<div class="card"><h3>日別（直近31日・取得時の予想）</h3><table class="stats">${head()}<tbody>${dk.map((d) => row(d.slice(5), summarize([days[d]]).fin)).join("")}</tbody></table></div>`;
  h += `<div class="sub" style="padding:0 4px">点数は単勝1・複勝1・2連単3・2連複3・3連単6点/レース。返還は100円戻りとして計算。
    「取得時の予想」は締切前に取得した情報で作った最終予想（直前予想があればそれ）。朝予想・直前予想はそれぞれ作った時点の予想で、締切後に作り直したものは含まない。<br>
    期待値重視は締切前に取った直前オッズで選んだ買い目（点数は上限で、見送りあり）。払戻は確定オッズなので、選んだ時のオッズとは違うことがある。</div>`;
  return h;
}

// 起動と表示中の更新
let warning = "", loading = false, lastRequest = 0, renderedPage = "";
function showFreshness() {
  const el = document.getElementById("updated");
  if (page()[0] === "stats") {
    const stamp = statsSnapshot?.updated_at;
    const late = stamp && Date.now() - Date.parse(stamp) > 40 * 60e3;
    const msg = statsWarning || (late ? "成績の更新から40分以上経過" : "");
    el.textContent = [msg, `成績の更新 ${fmtTime(stamp)}`].filter(Boolean).join("　");
    el.classList.toggle("warn", !!msg);
    return;
  }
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
  const key = TODAY?.date + location.hash;
  const panels = () => Array.from($app.querySelectorAll?.("details") || []);
  const label = el => el.querySelector("summary").textContent.split("　")[0];
  const opened = new Set(key === renderedPage ? panels().filter(el=>el.open).map(label) : []);
  if (name === "race") renderRace(venue, race);
  else renderHome();
  renderedPage = key;
  for (const panel of panels()) if (opened.has(label(panel))) panel.open = true;
}

// 一部の取得に失敗しても成功した場の締切は更新される。成功時刻より試行時刻を優先。
function olderData(next, previous) {
  if (!previous) return false;
  const stamp = d => Date.parse(d.attempted_at || d.fetched_at || d.updated_at);
  const old = stamp(previous);
  return (next.target_date || next.date) < (previous.target_date || previous.date)
    || (Number.isFinite(old) && !(stamp(next) >= old));
}

async function load() {
  if (loading) return;
  loading = true;
  lastRequest = Date.now();
  const source = {};
  try {
    const data = await getJSON("data/today.json", source);
    if (!Array.isArray(data?.venues)) throw new Error("Invalid races");
    if (olderData(data, TODAY)) {
      warning = "古い更新を受信したため前回のデータを表示中";
    } else {
      TODAY = data;
      warning = source.older ? "古い更新を受信したため新しい保存済みデータを表示中"
        : source.cached ? "通信できないため保存済みデータを表示中" : "";
    }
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
  showFreshness();
  if (page()[0] === "stats") renderStats();
  else {
    renderToday();
    if (!TODAY || Date.now()-lastRequest >= pollingInterval(Date.now())) load();
  }
  window.scrollTo(0, 0);
}

// 締切は端末の時計で毎分判定。公開JSONは表示中の締切10分前から30秒ごとに確認。
function tick() {
  if (document.visibilityState === "visible") {
    showFreshness();
    renderToday();
  }
  setTimeout(tick, 60000 - Date.now() % 60000);
}
function comparePlans(event) {
  const panel=event.target.closest("[data-comparison]");
  if (!panel) return;
  const [a,b]=panel.querySelectorAll("select");
  const data=comparisonData?.[panel.dataset.comparison];
  if (data) panel.querySelector(".curve-result").innerHTML=profitChart(data,a.value,b.value);
}
window.addEventListener("hashchange", route);
$app.addEventListener("change", comparePlans);
$app.addEventListener("change", changeAccuracyPeriod);
$app.addEventListener("click", (e) => {
  const b = e.target.closest && e.target.closest("[data-mode]");
  if (b) setMode(b.dataset.mode);
  const f = e.target.closest && e.target.closest("[data-filter]");
  if (f) setFilter(f.dataset.filter);
});
const $reload = document.getElementById("reload");  // 古い index.html が残っていても動くように
if ($reload) $reload.addEventListener("click", () => reloadNow($reload));
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  if (page()[0] === "stats") renderStats();
  else {
    renderToday();
    load();
  }
});
setInterval(() => {
  const now = Date.now();
  if (document.visibilityState !== "visible") return;
  const interval = pollingInterval(now);
  if (page()[0] === "stats") {
    if (now-lastStatsRequest >= interval-500) renderStats();
  } else if (interval === 30000 || now-lastRequest >= interval-500) load();
}, 30000);
setTimeout(tick, 60000 - Date.now() % 60000);
if (page()[0] === "stats") renderStats();
else load();
