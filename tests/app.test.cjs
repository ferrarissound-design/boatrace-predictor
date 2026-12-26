const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const {webcrypto, createHash} = require("node:crypto");
const sha256 = bytes => createHash("sha256").update(bytes).digest("hex");

function screen(fetch, extra = {}) {
  const app = {}, retry = {}, updated = {classList:{toggle(){}}};
  const context = vm.createContext({
    crypto:webcrypto, TextDecoder,
    ...extra,
    fetch, AbortController, navigator:{}, location:{hash:"#/stats"},
    window:{addEventListener(){},scrollTo(){}},
    document:{getElementById:id=>({app,retry,updated})[id],querySelectorAll:()=>[],
      addEventListener(){},visibilityState:"visible"},
    setInterval(){},setTimeout(){},clearTimeout(){}
  });
  const js = fs.readFileSync("site/app.js","utf8");
  vm.runInContext(js.slice(0,js.indexOf('window.addEventListener("hashchange"')),context);
  return {app,retry,updated,run:code=>vm.runInContext(code,context)};
}
const json = value => ({ok:true,headers:new Map(),json:async()=>value});

test("締切をまたぐと一覧と詳細が切り替わる",()=>{
  const {app,run}=screen();
  run(`TODAY={date:"2026-12-06",venues:[{jcd:1,races:[{rno:1,deadline:"10:00",
    boats:[],picks:{trifecta:[{combo:"1-2-3",p:0.04,band:"中穴"}],win:[],place:[],exacta:[],quinella:[]}}]}]};
    location.hash="#/";Date.now=()=>deadlineDate(TODAY.date,"09:59");tick()`);
  assert.match(app.innerHTML,/まもなく締切/);
  assert.match(app.innerHTML,/最有力/);
  run('Date.now=()=>deadlineDate(TODAY.date,"10:00");tick()');
  assert.doesNotMatch(app.innerHTML,/まもなく締切/);
  run('location.hash="#/race/1/1";tick()');
  assert.match(app.innerHTML,/締切済み/);
  assert.match(app.innerHTML,/中穴/);
});

test("月別取得失敗から再試行できる",async()=>{
  let fail=true;
  const {app,retry,run}=screen(async path=>path.includes("index")?json({months:["2026-12"]}):
    fail?{ok:false}:json({month:"2026-12",days:{}}));
  await run("renderStats()");
  assert.match(app.innerHTML,/もう一度/);
  fail=false;
  await retry.onclick();
  assert.match(app.innerHTML,/通算/);
});

test("遅れて届いた成績で一覧を上書きしない",async()=>{
  let resolve;
  const {app,run}=screen(path=>path.includes("index")
    ? new Promise(r=>{resolve=r}) : Promise.resolve(json({date:"2026-12-07",venues:[]})));
  const pending=run("renderStats()");
  run('location.hash="#/";route()');
  const before=app.innerHTML;
  resolve(json({months:[]}));
  await pending;
  assert.equal(app.innerHTML,before);
});

test("更新ボタンでその場で読み直す",async()=>{
  const paths=[];
  const {app,run}=screen(async path=>{paths.push(path);return json({date:"2026-12-07",
    fetched_at:"2026-12-07T06:08:00+09:00",venues:[{jcd:1,name:"桐生",title:"t",races:[]}]});});
  run('location.hash="#/";var B={textContent:"更新"}');
  const done=run("reloadNow(B)");
  assert.equal(run("B.disabled"),true);
  await done;
  assert.deepEqual(paths,["data/today.json"]);
  assert.match(app.innerHTML,/2026\/12\/07 開催 1場/);
  assert.equal(run("B.disabled"),false);
  assert.equal(run("B.textContent"),"更新");
});

// ---------------------------------------------------------------- 的中重視／期待値重視
function storage(init = {}) {
  const m = new Map(Object.entries(init));
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), m };
}
const boats = (p) => p.map((x, i) => ({ waku: i + 1, name: "選手" + (i + 1), cls: "A1", p: x, reasons: [] }));
const noPicks = { win: [], place: [], exacta: [], quinella: [], trifecta: [] };
const basePicks = { win: [{ combo: "1", p: 0.75 }], place: [{ combo: "1", p: 0.9 }], exacta: [{ combo: "1-2", p: 0.3 }],
  quinella: [{ combo: "1-2", p: 0.35 }], trifecta: [{ combo: "1-2-3", p: 0.12, band: "本命" }] };
const DAY = `TODAY={date:"2026-12-08",venues:[{jcd:7,name:"蒲郡",title:"t",grade:"一般",races:[
  {rno:1,deadline:"20:00",live:true,boats:${JSON.stringify(boats([0.75, 0.1, 0.05, 0.04, 0.03, 0.03]))},picks:${JSON.stringify(basePicks)},
   value_picks:{win:[],place:[],exacta:[{combo:"2-1",p:0.05,odds:30.0,ev:1.5}],quinella:[],trifecta:[{combo:"1-3-2",p:0.02,odds:62.0,ev:1.24}]},
   odds_updated:"19:40",odds_at:"2026-12-08T19:41:00+09:00"},
  {rno:2,deadline:"20:30",live:true,boats:${JSON.stringify(boats([0.4, 0.2, 0.15, 0.1, 0.1, 0.05]))},picks:${JSON.stringify(basePicks)},
   value_picks:${JSON.stringify(noPicks)}},
  {rno:3,deadline:"21:00",live:false,boats:${JSON.stringify(boats([0.4, 0.2, 0.15, 0.1, 0.1, 0.05]))},picks:${JSON.stringify(basePicks)},
   value_picks:null}]}]};
  location.hash="#/";Date.now=()=>deadlineDate(TODAY.date,"19:45");`;

test("的中重視では1着予測70%以上に「堅実」",()=>{
  const {app,run}=screen(undefined, {localStorage:storage()});
  run(DAY + "renderToday()");
  assert.match(app.innerHTML,/data-mode="hit" class="on" aria-pressed="true"/);
  assert.equal((app.innerHTML.match(/class="tag steady">堅実/g)||[]).length, 2); // 1Rだけ（締切間近と場の一覧に1回ずつ）
  assert.doesNotMatch(app.innerHTML,/tag ev/);
});

test("期待値重視に切り替えると期待値と見送りを出し、選択を保存する",()=>{
  const st=storage();
  const {app,run}=screen(undefined, {localStorage:st});
  run(DAY + 'setMode("value")');
  assert.equal(st.m.get("betMode"),"value");
  assert.match(app.innerHTML,/data-mode="value" class="on" aria-pressed="true"/);
  assert.match(app.innerHTML,/期待値150%/);           // 一番期待値が高い買い目
  assert.match(app.innerHTML,/妙味なし（見送り）/);
  assert.match(app.innerHTML,/直前オッズ待ち/);
  assert.doesNotMatch(app.innerHTML,/堅実/);
  run('Date.now=()=>deadlineDate(TODAY.date,"21:05");renderToday()');
  assert.match(app.innerHTML,/期待値の記録なし/);
  assert.doesNotMatch(app.innerHTML,/直前オッズ待ち/);
  run('Date.now=()=>deadlineDate(TODAY.date,"19:45")');
  run('location.hash="#/race/7/1";renderToday()');
  assert.match(app.innerHTML,/期待値重視の買い目（最大 期待値150%）/);
  assert.match(app.innerHTML,/30\.0倍/);
  assert.match(app.innerHTML,/19:40 時点/);
  run('location.hash="#/race/7/3";renderToday()');
  assert.match(app.innerHTML,/直前オッズはまだありません/);
  assert.match(app.innerHTML,/参考: 的中重視の買い目/);
});

test("締切後に直前情報やオッズの再取得を予告しない",()=>{
  const {app,run}=screen();
  run(DAY + `location.hash="#/race/7/3";setMode("value")`);
  assert.match(app.innerHTML,/締切までの更新で取得/);
  run('Date.now=()=>deadlineDate(TODAY.date,"21:00");tick()');
  for (const mode of ["value","return"]) {
    run(`setMode("${mode}")`);
    assert.match(app.innerHTML,/締切前に直前オッズを記録できませんでした/);
    assert.doesNotMatch(app.innerHTML,/締切までに順に更新|まだありません|更新で取得/);
  }
  run('location.hash="#/race/7/1";setMode("value")');
  assert.match(app.innerHTML,/確定オッズとは異なる/);
  assert.doesNotMatch(app.innerHTML,/締切まで変わります/);
  run('Date.now=()=>deadlineDate(TODAY.date,"19:45");TODAY.venues[0].races[2].result={order:"1-2-3",hits:{}};renderRace(7,3)');
  assert.match(app.innerHTML,/締切済み/);
  assert.doesNotMatch(app.innerHTML,/締切までに順に更新|まだありません|更新で取得/);
});

test("保存した方針で起動し、詳細でも切り替えられる",()=>{
  const {app,run}=screen(undefined, {localStorage:storage({betMode:"value"})});
  run(DAY + 'location.hash="#/race/7/2";renderToday()');
  assert.match(app.innerHTML,/すべて見送り/);
  run('setMode("hit")');
  assert.match(app.innerHTML,/おすすめ（確率の高い順）/);
  run('location.hash="#/race/7/1";renderToday()');
  assert.match(app.innerHTML,/class="tag steady">堅実/);
});

test("localStorage が使えなくても切り替えられる",()=>{
  const {app,run}=screen(undefined, {localStorage:{getItem(){throw new Error("x")},setItem(){throw new Error("x")}}});
  run(DAY + 'renderToday();setMode("value")');
  assert.match(app.innerHTML,/期待値150%/);
});

test("成績に的中重視と期待値重視の比較を出す",()=>{
  const {run}=screen();
  const agg=(races,skip,win)=>({races,skip,bets:{win,place:{points:0,hits:0,ret:0,n:0},exacta:{points:0,hits:0,ret:0,n:0},
    quinella:{points:0,hits:0,ret:0,n:0},trifecta:{points:0,hits:0,ret:0,n:0}}});
  const d={schema:2,races:2,hold:0,bets:agg(2,0,{points:2,hits:1,ret:150,n:2}).bets,
    pred_pre:agg(2,0,{points:2,hits:1,ret:150,n:2}),pred_live:agg(2,0,{points:2,hits:1,ret:150,n:2}),
    paired:{races:0,pre:agg(0,0,{points:0,hits:0,ret:0,n:0}),live:agg(0,0,{points:0,hits:0,ret:0,n:0}),waku1:{races:0,hits:0,ret:0}},
    waku1:{races:2,hits:1,ret:150},
    pred_value:agg(2,1,{points:1,hits:1,ret:450,n:1}),
    paired_value:{races:2,live:agg(2,0,{points:2,hits:1,ret:150,n:2}),value:agg(2,1,{points:1,hits:1,ret:450,n:1})}};
  const html=run(`statsHTML([{month:"2026-12",days:{"2026-12-08":${JSON.stringify(d)}}}])`);
  assert.match(html,/的中重視 vs 期待値重視/);
  assert.doesNotMatch(html,/回収率重視の記録/);
  d.pred_return = agg(2,1,{points:1,hits:1,ret:230,n:1});
  d.return_baseline = d.pred_value;
  const comparison = run(`block("テスト", [${JSON.stringify(d)}])`);
  assert.match(comparison,/回収率重視 1点・回収率230\.0%/);
  assert.match(comparison,/期待値重視 1点・回収率450\.0%/);
  assert.match(html,/見送り1/);
  assert.match(html,/450\.0%/);   // 期待値重視の単勝回収率
  assert.match(html,/1R買い/);
  // 旧形式の日（期待値の記録なし）が混じっても壊れない
  const old=run(`statsHTML([{month:"2026-11",days:{"2026-11-30":{schema:2,races:1,hold:0,bets:${JSON.stringify(d.bets)},
    pred_pre:${JSON.stringify(d.pred_pre)},pred_live:${JSON.stringify(d.pred_live)},paired:${JSON.stringify(d.paired)},waku1:{races:1,hits:1,ret:150}}}}])`);
  assert.doesNotMatch(old,/NaN/);
  assert.doesNotMatch(old,/的中重視 vs/);
});

test("一覧の絞り込みで直前済・堅実・妙味ありだけにできる",()=>{
  const {app,run}=screen(undefined, {localStorage:storage()});
  run(DAY + "renderToday()");
  assert.match(app.innerHTML,/直前済 2/);
  assert.match(app.innerHTML,/堅実 1/);
  run('setFilter("pick")');
  assert.match(app.innerHTML,/1R/);
  assert.doesNotMatch(app.innerHTML,/2R/);
  assert.doesNotMatch(app.innerHTML,/3R/);
  run('setMode("value")');
  assert.match(app.innerHTML,/妙味あり 1/);
  assert.match(app.innerHTML,/期待値150%/);
  assert.doesNotMatch(app.innerHTML,/妙味なし/);
  run('setFilter("all")');
  assert.match(app.innerHTML,/3R/);
});

test("詳細で同場レース切替・次締切リンク・ST/今節・トリガミ注意を出す",()=>{
  const {app,run}=screen(undefined, {localStorage:storage()});
  run(DAY);
  run(`TODAY.venues[0].races[0].boats[0].avg_st=0.14;
    TODAY.venues[0].races[0].boats[0].setsu_codes="121";
    TODAY.venues[0].races[0].boats[0].exhibition=6.72;
    TODAY.venues[0].races[0].boats[0].ex_st=-0.02;
    TODAY.venues[0].races[0].boats[0].tilt=0.5;
    TODAY.venues[0].races[0].picks.exacta=[
      {combo:"1-2",p:0.35,odds:2.1},{combo:"1-3",p:0.2,odds:4.0},{combo:"1-4",p:0.1,odds:6.0}];
    location.hash="#/race/7/1";renderToday()`);
  assert.match(app.innerHTML,/次締切 蒲郡2R \(20:30\)/);
  assert.match(app.innerHTML,/href="#\/race\/7\/2"/);
  assert.match(app.innerHTML,/ST\.14/);
  assert.match(app.innerHTML,/今節 121/);
  assert.match(app.innerHTML,/F\.02/);
  assert.match(app.innerHTML,/チ\+0\.5/);
  assert.match(app.innerHTML,/2\.1倍\(ガミ\)/);
  assert.match(app.innerHTML,/合成1\.12倍/);
});

test("成績に vp 詳細がある日は期待値120%+の集計も出す",()=>{
  const {run}=screen();
  const agg=(races,skip,win)=>({races,skip,bets:{win,place:{points:0,hits:0,ret:0,n:0},exacta:{points:0,hits:0,ret:0,n:0},
    quinella:{points:0,hits:0,ret:0,n:0},trifecta:{points:0,hits:0,ret:0,n:0}}});
  const d={schema:2,races:2,hold:0,bets:agg(2,0,{points:2,hits:1,ret:300,n:2}).bets,
    pred_pre:agg(2,0,{points:2,hits:1,ret:300,n:2}),pred_live:agg(2,0,{points:2,hits:1,ret:300,n:2}),
    paired:{races:0,pre:agg(0,0,{points:0,hits:0,ret:0,n:0}),live:agg(0,0,{points:0,hits:0,ret:0,n:0}),waku1:{races:0,hits:0,ret:0}},
    waku1:{races:2,hits:1,ret:150},
    pred_value:agg(2,0,{points:2,hits:1,ret:300,n:2}),
    paired_value:{races:2,live:agg(2,0,{points:2,hits:1,ret:300,n:2}),value:agg(2,0,{points:2,hits:1,ret:300,n:2})},
    list:[
      {j:7,r:1,vp:{win:[["2",0.25,5.0,1.25,300,1]]}},
      {j:7,r:2,vp:{win:[["3",0.10,10.5,1.05,0,0]]}}
    ]};
  const html=run(`statsHTML([{month:"2026-12",days:{"2026-12-09":${JSON.stringify(d)}}}])`);
  assert.match(html,/期待値120%\+/);
  assert.match(html,/300\.0%/);   // 1.25 の1Rだけ買い、300円払戻 → 回収率300%
});

test("回収率重視は補正後の候補・的中だけを表示し、未記録と見送りを区別する",()=>{
  const {run}=screen(null,{localStorage:{getItem:()=>"return"}});
  run(`var r={live:true,value_picks:{},return_picks:{win:[{combo:"1",p:.2,odds:8,adjusted_odds:6,ev:1.2}]},
    result:{order:"1-2-3",hits_value:{win:false},hits_return:{win:true}}}`);
  assert.match(run("modeSwitch()"),/data-mode="return" class="on"/);
  assert.match(run("valueSection(r)"),/8.0倍 → 6.00倍/);
  assert.match(run("hitMark(r)"),/単勝○/);
  assert.equal(run("hasPick(r)"),true);
  assert.match(run("r.return_picks={};valueSection(r)"),/すべて見送り/);
  assert.equal(run("hasPick(r)"),false);
  assert.match(run("delete r.return_picks;valueSection(r)"),/補正の記録がありません/);
  assert.match(run('MODE="value";valueSection(r)'),/期待値重視の買い目/);
});

test("モーター成績は欠場と履歴なしを区別し、7日と30日の分母を表示",()=>{
  const {run}=screen();
  assert.equal(run("motorCard([{waku:1}])"),"");
  const html=run(`motorCard([{waku:1,motor_no:42,motor_form:{week:[2,4],month:[4,12],trend:0.35}},
    {waku:2,motor_no:16},{waku:3,motor_no:88,scratched:true}])`);
  assert.match(html,/2\/4走/);
  assert.match(html,/4\/12走/);
  assert.match(html,/\+0\.35/);
  assert.doesNotMatch(html,/88|undefined|NaN/);
});

test("モデルの学習日、選手近況、当日入着の反映を別々に表示",()=>{
  const {run}=screen();
  assert.equal(run("learningInfo()"), "");
  const info=run("learningInfo({training:'2026-12-04',form:'2026-12-12',podium:true})");
  assert.match(info,/学習は2026-12-04/);
  assert.match(info,/近況は2026-12-12/);
  assert.match(info,/当日の前走/);
  assert.doesNotMatch(run("learningInfo({form:'2026-12-12'})"),/当日|学習/);
});

test("更新失敗時はレースごとに古い予想と前日データを明示",()=>{
  const {app,run}=screen();
  run(DAY + "TODAY.venues[0].races.forEach(r=>r.live_update_failed=true); renderToday()");
  assert.match(app.innerHTML,/更新失敗/);
  run("renderRace(7,1)");
  assert.match(app.innerHTML,/前回の直前予想/);
  run("TODAY.stale=true; renderRace(7,3)");
  assert.match(app.innerHTML,/朝の予想を表示/);
  assert.match(app.innerHTML,/前回取得したデータ/);
});

test("回収率の再計算を実際の成績と区別し、補正した確率を表示",()=>{
  const {run}=screen(null,{localStorage:{getItem:()=>"return"}});
  assert.equal(run("validationCard()"),"");
  const html=run(`var m={points:30,skip:5,roi:105,stress_roi:85};
    validationCard({as_of:"2026-12-14",days:4,races:10,min_days:14,min_points:1000,current:m,candidate:m,active:false})`);
  assert.match(html,/従来方式を採用/);
  assert.match(html,/85.0%/);
  const card=run(`valueSection({return_method:"calibrated-v1",return_picks:{win:[{
    combo:"1",p:.25,adjusted_p:.2,odds:8,adjusted_odds:6,ev:1.2}]}})`);
  assert.match(card,/25.0% → 20.0%/);
  assert.match(card,/最大3点/);
});

test("朝の展開予測を確率順に表示し交代・欠場・旧記録では非表示",()=>{
  const {run}=screen();
  run(DAY + 'var race=TODAY.venues[0].races[0]');
  assert.equal(run("scenarioCard(race)"),"");
  const html=run(`race.pred_pre={scenario:{through:"2026-12-04",methods:[
    {name:"差し",p:.25,lane:2},{name:"逃げ",p:.75,lane:1}]}};
    scenarioCard(race)`);
  assert.match(html,/逃げ 75.0%/);
  assert.match(html,/買い目には未反映/);
  assert.equal(run("race.boats[0].sub={}; scenarioCard(race)"),"");
  assert.equal(run("delete race.boats[0].sub;race.boats[1].scratched=true;scenarioCard(race)"),"");
});

test("展開併用は通常の成績に加算せず同一レースで比較",()=>{
  const {run}=screen();
  run(`var trial={schema:2,races:1,bets:zero().bets,paired:{},scenario:{
    known:1,hits:1,base:{...zero(),races:1},mixed:{...zero(),races:1}}}`);
  assert.equal(run("summarize([trial]).fin.races"),1);
  assert.match(run('block("通算",[trial])'),/展開併用/);
  assert.match(run('block("通算",[trial])'),/100.0%（1\/1）/);
});

test("詳細に信頼度・場別予測・潮位・オッズ推移と急落率を表示",()=>{
  const {app,run}=screen();
  run(DAY+`var r=TODAY.venues[0].races[0];
    r.pred_pre={picks:r.picks,local:{p:[.7,.1,.1,.05,.03,.02],counts:Array(6).fill([12,5,1,0,0]),tide:{port:'東京',phase:'上げ'}}};
    r.pred_live={confidence:"S",wind_model:{n:21,code:3,p:[.7,.1,.1,.05,.03,.02]}};
    r.odds_history=[{at:"2026-12-08T19:30:00+09:00",quotes:{win:{"1":10}}},{at:"2026-12-08T19:40:00+09:00",quotes:{win:{"1":7}}}];
    r.drop_risk={win:{"1":[50,9]}};renderRace(7,1)`);
  for(const pattern of [/単勝 S/,/場別/,/東京/,/-30%/,/18%/]) assert.match(app.innerHTML,pattern);
});

test("信頼度と同一レースでの単勝成績を集計",()=>{
  const {run}=screen();
  const html=run(`var d={schema:2,races:1,bets:zero().bets,paired:{},confidence:{A:{...zero(),races:1}},compare_win:{venue:[1,0,1,0,230]}};
    block('成績',[d])`);
  assert.match(html,/信頼度別成績/);
  assert.match(html,/230.0%/);
});

test("券種別の試算は上位3件を除いた成績と採用状況を明記",()=>{
  const {run}=screen(null,{localStorage:{getItem:()=>"return"}});
  assert.equal(run("adaptiveCard({})"),"");
  const html=run(`var row2={points:200,skip:10,roi:115,stress_roi:101,top3_roi:72.4};
    adaptiveCard({adaptive:{days:4,races:650,blocked:5,base:row2,calibrated:row2,adaptive:row2,
      by_type:{win:row2},settings:{win:{threshold:1.25,support:55,p_weight:.4,odds_weight:.6}},
      brier:{n:0},mae:{n:0},active:false}})`);
  for (const re of [/未反映/,/3件除外/,/72.4%/,/単勝/,/125%/]) assert.match(html,re);
  const card=run(`valueSection({return_method:"adaptive-v2",return_picks:{win:[{
    combo:"1",p:.25,adjusted_p:.2,odds:8,adjusted_odds:6,ev:1.2}]}})`);
  assert.match(card,/25.0% → 20.0%/);
  assert.match(card,/券種別の学習結果/);
});

test("成績に集中度・採用理由・時刻のない記録の扱いを表示",()=>{
  const {run}=screen();
  const report=JSON.parse(fs.readFileSync("docs/return_validation.json","utf8"));
  const html=run(`monitorCard(${JSON.stringify(report)})`);
  for (const re of [/95.2%/,/曜日別/,/児島/,/蓄積中/,/直近3日/,/従来方式/]) assert.match(html,re);
  report.recorded.timed=22;
  assert.match(run(`monitorCard(${JSON.stringify(report)})`),/最大累積赤字/);
  assert.equal(run("monitorCard({})"),"");
});

test("予測のばらつきと本命艇の差を表示し、保留では非表示",()=>{
  const {run}=screen();
  const html=run(`var race2={live:true,pred_live:{uncertainty:{entropy:.85,boat:2,spread:.123,models:3}}};
    uncertaintyCard(race2)`);
  assert.match(html,/85 \/ 100/);
  assert.match(html,/12.3ポイント/);
  assert.equal(run("race2.hold=true;uncertaintyCard(race2)"),"");
});

test("締切10分前から表示対象だけ30秒間隔で再取得する",()=>{
  const {run}=screen();
  run(DAY);
  assert.equal(run('pollingInterval(Date.now())'),300000);
  assert.equal(run('pollingInterval(deadlineDate(TODAY.date,"19:50"))'),30000);
  assert.equal(run('location.hash="#/race/7/2"; pollingInterval(deadlineDate(TODAY.date,"19:59"))'),300000);
  assert.equal(run('location.hash="#/race/7/1"; pollingInterval(deadlineDate(TODAY.date,"20:00"))'),300000);
  assert.equal(run('location.hash="#/stats"; pollingInterval(deadlineDate(TODAY.date,"19:59"))'),300000);
});

test("公式更新時刻が古いオッズと10分経過した直前予想に警告",()=>{
  const {run,app}=screen();
  run(DAY+'var a=TODAY.venues[0].races[0]; a.live_at="2026-12-08T19:35:00+09:00";renderToday()');
  assert.match(app.innerHTML,/オッズが5分以上前/);
  run("renderRace(7,1)");
  assert.match(app.innerHTML,/直前予想が10分以上前/);
  assert.match(app.innerHTML,/オッズが5分以上前/);
  assert.equal(run('staleRace(a,deadlineDate(TODAY.date,"20:00"))'),"");
  assert.equal(run('staleRace(a,deadlineDate(TODAY.date,"19:44"))'),"");
  assert.equal(run('staleRace(TODAY.venues[0].races[2],deadlineDate(TODAY.date,"20:56"))'),"朝予想のみ");
});

test("公開実績は取得時の予想と混ぜず成功率と公開所要時間を表示",()=>{
  const {run}=screen();
  assert.equal(run('deliveryCard([{}])'),"");
  const html=run(`var a=zero();a.races=1;a.bets.win={n:1,points:1,hits:1,ret:150};
    deliveryCard([{published:{hit:a,value:zero(),return:zero()}},{bets:a.bets}],
      {date:"2026-12-14",attempts:4,successes:3,average:88})`);
  for(const re of [/75.0%/, /平均 88秒/,/的中重視 1点・回収率150.0%/,/締切前に公開/]) assert.match(html,re);
});

test("公開版の全体と比較可能レースを区別して連敗と除外要因も表示",()=>{
  const {run}=screen();
  const report=JSON.parse(fs.readFileSync("docs/review_20261215.json","utf8"));
  const html=run(`var report38=${JSON.stringify(report)};timingCard(report38)+diagnosisCard(report38)`);
  for(const re of [/825R/,/620R/,/95%信頼区間/,/103.4%/,/最大連続不的中 46R/,/89点/,/48,910円/,/レース見送り/]) assert.match(html,re);
  assert.equal(run("timingCard({})+diagnosisCard(null)"),"");
});

test("収支グラフは比較方式を切り替えても公開版と再計算を混ぜない",()=>{
  const fixture=JSON.parse(fs.readFileSync("docs/portfolios_20261215.json","utf8"));
  const result={};
  const panel={dataset:{comparison:"replay"},querySelectorAll:()=>[{value:"base"},{value:"head1"}],
    querySelector:()=>result};
  const {run}=screen(null,{fixture, panel});
  const html=run("comparisonData=fixture.portfolios; portfolioCard(comparisonData)+priceCard(fixture.timing.errors)");
  assert.match(html,/実線は券種別、破線は点数可変/);
  assert.match(html,/上位3件除外/);
  assert.match(html,/全券種（455件）/);
  assert.match(html,/77\.2%/);
  run("comparePlans({target:{closest:()=>panel}})");
  assert.match(result.innerHTML,/実線は従来、破線は同じ1着は1点/);
  assert.match(result.innerHTML,/\+15,000円/);
  panel.dataset.comparison="published";
  run(`comparisonData.published=JSON.parse(JSON.stringify(comparisonData.replay));
       comparisonData.published.dates=["2026-12-15"];
       for (const m of Object.values(comparisonData.published.methods)) {
         Object.assign(m,{net:0,curve:[0],points:0,roi:null});
       }
       comparePlans({target:{closest:()=>panel}})`);
  assert.match(result.innerHTML,/12\/15/);
  assert.doesNotMatch(result.innerHTML,/15,000|NaN|undefined|Infinity/);
  assert.equal(run("portfolioCard(null)+portfolioCard({})+priceCard({})"),"");
});

test("共通レースの予算・入れ替え差額・2連複の条件を明示し、旧公開版を区別",()=>{
  const {study}=JSON.parse(fs.readFileSync("docs/study_20261217.json","utf8"));
  const {run}=screen(null,{study});
  const html=run("studyPanel(study.replay)");
  assert.match(html,/同じ予算で比較　334R/);
  assert.match(html,/1レース600円/);
  assert.match(html,/10倍上限/);
  assert.match(html,/改善6R・悪化2R・同額35R/);
  assert.match(html,/2連複の見送り 208点・見送った分の払戻 12,610円/);
  assert.match(html,/多摩川 10R/);
  assert.match(html,/最大の悪化　-870円/);
  assert.doesNotMatch(html,/NaN|undefined|Infinity/);
  const published=run("studyPanel(study.published)");
  assert.match(published,/同じ予算で比較　8R/);
  assert.doesNotMatch(published,/最大の悪化/);
  assert.equal(run("studyPanel(null)"),"");
  assert.match(run("equalBudget({races:0})"),/まだありません/);
});

test("確率誤差の記録不足と悪化の警告を区別する",()=>{
  const {run}=screen();
  assert.equal(run("driftSummary({})"),"");
  run("var sample={recent_points:10,recent_roi:50,robust:0,drift:{checked:0,alerts:[]}}");
  assert.match(run("driftSummary(sample)"),/記録不足/);
  run("sample.drift={checked:1,alerts:[{label:'<場>',old:.02,recent:.04,counts:[101,120]}]}");
  const html=run("driftSummary(sample)");
  assert.match(html,/&lt;場&gt;　0.0200 → 0.0400/);
  assert.match(html,/直近3日の回収率 50.0%/);
});

test("信頼度の参考成績は朝と直前を分け、保留中は表示しない",()=>{
  const {accuracy}=JSON.parse(fs.readFileSync("docs/accuracy_20261218.json","utf8"));
  const {run}=screen(null,{accuracy});
  run("var race41={pred_pre:{confidence:'S'},pred_live:{confidence:'S'}}");
  const pre=run("reliabilityCard(race41,accuracy.confidence)");
  assert.match(pre,/朝予想・単勝Sの過去成績.*最終公開版　集計待ち.*旧データ.*参考・取得版（未公開を含む）　13R/s);
  run("race41.live=true");
  const live=run("reliabilityCard(race41,accuracy.confidence)");
  assert.match(live,/直前予想・単勝Sの過去成績.*最終公開版　集計待ち.*参考・取得版（未公開を含む）　75R/s);
  assert.match(live,/76.0%/);
  assert.match(live,/95%信頼区間/);
  assert.equal(run("race41.hold=true;reliabilityCard(race41,accuracy.confidence)"),"");
});

test("信頼度の主表示は同じ予想段階の公開版で、取得版の件数・成績は混ぜない",()=>{
  const sample=(n,rate)=>({n,win:[rate,0,1],tri:[.25,0,1]});
  const history={pre:{S:sample(75,.8)},live:{S:sample(50,.7)},
    published:{pre:{S:sample(9,.33)},live:{S:sample(12,.5)}}};
  const {run}=screen(null,{history});
  run("var race={pred_pre:{confidence:'S'},pred_live:{confidence:'S'}}");
  assert.match(run("reliabilityCard(race,history)"),/最終公開版　9R.*33.0%.*参考・取得版（未公開を含む）　75R.*80.0%/s);
  assert.match(run("race.live=true;reliabilityCard(race,history)"),/最終公開版　12R.*50.0%.*参考・取得版（未公開を含む）　50R.*70.0%/s);
  history.published.live={};
  assert.match(run("reliabilityCard(race,history)"),/最終公開版　集計待ち.*参考・取得版（未公開を含む）　50R/s);
});

test("ランク別成績は公開時の朝・直前と買い目で集計し、保留・ランク未記録を除外",()=>{
  const published={phase:"pre",confidence:"A",hit:{win:[1,300,1],trifecta:[6,0,0]}};
  const live={phase:"live",confidence:"S",hit:{win:[1,0,0],trifecta:[6,1200,1]}};
  const list=[published,live,{...live,hit:{win:[1,200,1],trifecta:[6,0,0]}},
    {...live,hold:true},{...live,confidence:null},{...live,phase:null},{...live,hit:{}}]
    .map(published=>({published}));
  const {run}=screen(null,{list});
  run(`const day={schema:2,races:7,bets:zero().bets,paired:{},list,
    confidence:{C:{...zero(),races:7}}}; const s=summarize([day]);`);
  assert.equal(run("s.publicGrades.pre.A.races"),1);
  assert.equal(run("s.publicGrades.live.S.races"),2);
  assert.equal(run("s.publicGrades.live.S.bets.trifecta.points"),12);
  assert.equal(run("s.publicGrades.live.S.bets.trifecta.ret"),1200);
  const html=run("confidenceStats(s)");
  assert.match(html,/最終公開版.*朝予想.*<td>A.*1R.*300.0%.*直前予想.*<td>S.*2R.*50.0%.*100.0%.*参考・取得版（未公開を含む）.*<td>C.*7R/s);
  assert.match(run("confidenceStats(summarize([{...day,list:[]}]))"),/朝予想　集計待ち.*直前予想　集計待ち.*参考・取得版/s);
});

test("補正比較の期間と公開版の成績を分けて表示する",()=>{
  const {accuracy}=JSON.parse(fs.readFileSync("docs/accuracy_20261218.json","utf8"));
  const windows=[3,7,30].map(n=>({dataset:{window:String(n)}}));
  const {run}=screen(null,{accuracy,windows});
  assert.equal(run("accuracyCard(null)"),"");
  const html=run("accuracyCard(accuracy)");
  assert.match(html,/0.072080 → 0.072054/);
  assert.match(html,/3連単はどの着順で外れたか/);
  assert.match(html,/上位3件除外/);
  assert.match(html,/改善は未確認/);
  assert.match(html,/市場支持率との比較は導入後/);
  assert.doesNotMatch(html,/NaN|Infinity|undefined/);
  run('changeAccuracyPeriod({target:{value:"7",closest:()=>({querySelectorAll:()=>windows})}})');
  assert.deepEqual(windows.map(w=>w.hidden),[true,false,true]);
  run("accuracy.published[30].orders={current:[1,0,0,0,6,0]}");
  const fresh=run("accuracyCard(accuracy)");
  assert.match(fresh,/締切前の公開版/);
  assert.match(fresh,/再計算も確認する/);
});

test("公開時刻の記録・買い目の更新・見送りを区別し、未評価の結果を埋めない",()=>{
  const {execution}=JSON.parse(fs.readFileSync("docs/timing_20261218.json","utf8"));
  const {run}=screen(null,{execution});
  assert.equal(run("executionCard()"),"");
  const html=run("executionCard(execution)");
  assert.match(html,/4時点あり.*297.*140\.3%/);
  assert.match(html,/一部なし.*254.*84\.5%/);
  assert.match(html,/見送りの仮想収支　-9,920円/);
  assert.match(html,/更新時刻の検証　1分前/);
  assert.match(html,/20%以上低下.*52\.1%/);
  assert.match(html,/新しい結果を待っています/);
  assert.doesNotMatch(html,/NaN|undefined|Infinity/);
  const fresh=run(`for (const k of ["choice","five","final"]) {
    execution.groups["holdout_"+k]={races:1,points:2,net:-200,roi:0};
  }
  executionCard(execution)`);
  assert.match(fresh,/事前選択.*-200円/);
  assert.doesNotMatch(fresh,/新しい結果を待っています/);
});

test("3連単3点は的中重視の直前だけに表示し、6点とは別に判定する", () => {
  const {run} = screen();
  run('MODE="hit"; var race3={live:true,pred_live:{shortlist:["1-2-3","1-3-2","1-4-2"]},result:{order:"1-2-3"}}');
  assert.match(run("threePickCard(race3)"), /class="hit"/);
  assert.match(run('race3.result.order="3-2-1";threePickCard(race3)'), /class="miss"/);
  assert.equal(run('threePickCard({live:true})'), "");
  assert.equal(run('MODE="value";threePickCard(race3)'), "");
});

test("3連単の自動判定とリスクは的中重視だけに表示",()=>{
  const {run}=screen();
  run(`MODE="hit"; var p3={risk:"high",reason:"risk",flags:["wide"],action:0,mass:.2,extra:.08,
    scope:"default",method:"blend",local_n:0,total_n:0,options:{blend:["1-2-3","1-3-2","1-2-4"]}};
    var raceTri={live:true,pred_live:{tri_v1:p3},result:{order:"1-2-3"}}`);
  assert.match(run("triCard(raceTri)"), /見送り.*検証中/);
  assert.match(run("triCard(raceTri)"), /32%未満/);
  assert.doesNotMatch(run("triCard(raceTri)"), /不的中/);
  assert.match(run('p3.action=3; p3.reason="focus"; triCard(raceTri)'), /3点.*的中/);
  assert.equal(run('triCard({...raceTri,hold:true})'),"");
  assert.equal(run('MODE="return";triCard(raceTri)'),"");
});

test("公開版の3点と6点は別集計し、見送りを的中率から除く",()=>{
  const {run}=screen();
  assert.equal(run("triStats([{list:[{}]}])"),"");
  const html=run(`var sc3={prob:[3,0,0],blend:[3,600,1],market:[3,0,0],selected:[3,600,1],six:[6,600,1]};
    triStats([{list:[[0,0,0],[3,600,1]].map(auto=>({tri_v1:{scores:{...sc3,auto},risk:"low",regular:true}}))}])`);
  assert.match(html,/見送り 1R/);
  assert.match(html,/自動（検証中）.*?100.0%.*?200.0%/);
  assert.doesNotMatch(html,/NaN|undefined|Infinity/);
});

test("朝予想は波乱の兆候だけを表示し、オッズのない時は点数を出さない",()=>{
  const {run}=screen();
  const html=run('MODE="hit";triCard({live:false,pred_pre:{tri_risk:{risk:"high",mass:.29,flags:["wide"]}}})');
  assert.match(html,/波乱リスク　高/);
  assert.match(html,/29.0%/);
  assert.doesNotMatch(html,/見送り|検証中/);
});

test("6点を選抜分と追加分に分け、抑制案と現行の差を表示",()=>{
  const {run}=screen();
  const detail=run(`var sixT=["1-2-3","1-2-4","1-2-5","1-3-2","1-3-4","1-3-5"];
    expansionDetail({action:6,method:"prob",options:{prob:sixT.slice(0,3)},six:sixT,
      expansion:{days:5,n:60,yen:9000,limited:true},reduced:3},"1-3-4")`);
  assert.match(detail,/追加分で的中/);
  assert.match(detail,/50.0%/);
  assert.match(detail,/比較用の抑制案は3点/);
  const html=run(`var testScores={prob:[3,0,0],blend:[3,0,0],market:[3,0,0],selected:[3,0,0],six:[6,800,1],auto:[6,800,1]};
    triStats([{list:[{tri_v1:{scores:testScores}},
      {tri_v1:{scores:{...testScores,reduced:[3,0,0],extra:[3,800,1]}}}]}])`);
  assert.match(html,/比較開始後の1R中、判定の違いは1R/);
  assert.match(html,/収支差 -500円/);
  assert.doesNotMatch(html,/NaN|undefined|Infinity/);
});

test("変更後の締切と番組表の元時刻を区別して表示する",()=>{
  const {run}=screen();
  assert.equal(run('deadlineChange({deadline:"09:22"})'),"");
  const html=run('deadlineChange({deadline:"09:22",program_deadline:"08:47",deadline_updated:"2026-12-22T08:29:00+09:00"})');
  assert.match(html,/締切変更.*08:47.*09:22/);
});

test("1号艇以外が勝つ確率は6艇の時に通常予想から計算し、専用モデルの採点を区別する",()=>{
  const {run}=screen();
  const html=run('var oneRace={live:true,pred_pre:{p:[.6,.2,.05,.05,.05,.05]},pred_live:{p:[.5,.2,.1,.1,.05,.05]}};insideCard(oneRace)');
  assert.match(html,/1着を逃す確率.*50.0%/);
  assert.match(html,/朝の40.0%/);
  assert.match(html,/waku w2/);
  assert.equal(run("insideCard({...oneRace, hold:true})"),"");
  assert.equal(run('insideCard({pred_pre:{p:[0,.2,.2,.2,.2,.2]}})'),"");
  assert.equal(run("insideStats([{}])"),"");
  const stats=run("insideStats([{inside_check:{live:{n:2,base:{error:.5,correct:1},candidate:{error:.6,correct:1}}}}])");
  assert.match(stats,/直前・通常.*0.25000.*直前・専用.*0.30000/);
});

test("直前予想の公開率は速報と確定を分け、未記録の過去日を除いてレース数で集計する",()=>{
  const {run}=screen();
  const html=run(`liveCoverage([{}, {delivery:{coverage:{published:1,unconfirmed:0,missing:0,held:0}}},
    {delivery:{coverage:{published:1,unconfirmed:2,missing:1,held:0}}}],
    {date:"2026-12-22",coverage:{published:2,unconfirmed:0,missing:0,held:1}})`);
  assert.match(html,/速報.*66.7%（2\/3R）/);
  assert.match(html,/確定 2日間.*40.0%（2\/5R）/);
  assert.match(html,/公開未確認 2R .*直前予想なし 1R .*保留 0R/);
  assert.equal(run("liveCoverage([{}],null)"),"");
});

test("1着合成は取得済みの6艇だけを表示し、古い予想や交代時には表示しない",()=>{
  const {run}=screen();
  run(`const race48 = {live:true, boats:[{}], pred_pre:{p:[.6,.2,.05,.05,.05,.05]},
    pred_live:{p:[.35,.45,.05,.05,.05,.05],picks:{win:[{combo:"2"}]},
      win_blend_v1:[.4125,.3875,.05,.05,.05,.05]}};`);
  const html=run("winBlendCard(race48)");
  assert.match(html,/合成すると.*w1/);
  assert.match(html,/\+25.0/);
  for (const override of ["live:false","hold:true","live_update_failed:true","boats:[{sub:{}}]","boats:[{scratched:true}]","pred_live:{}"]) {
    assert.equal(run(`winBlendCard({...race48,${override}})`),"");
  }
});

test("1着合成の集計は古い日を除き、レース数で重み付けする",()=>{
  const {run}=screen();
  assert.equal(run("winBlendStats([{}, {win_blend_v1:{}}])"),"");
  const html=run(`winBlendStats([{}, ...[1,3].map(n=>{
    const result={hits:1,loss:2,yen:180};
    return {win_blend_v1:{n, pre:result,live:result,blend:result,changed:1,live_only:0,blend_only:0}};
  })])`);
  assert.match(html,/検証　4R/);
  assert.match(html,/変わったのは2R/);
  assert.match(html,/50.0%/);
  assert.match(html,/90.0%/);
  assert.match(html,/1.0000/);
});

test("前倒し後に古いJSONが届いても締切済みから未締切に戻さない", async()=>{
  const date = "2026-12-23", at=t=>date+"T"+t+":00+09:00";
  const item=(when,deadline)=>({date,attempted_at:at(when),fetched_at:at("10:00"),
    venues:[{jcd:1,name:"桐生",races:[{rno:1,deadline,boats:[],picks:noPicks}]}]});
  const queue=[item("10:10","10:12"),item("10:00","10:15"), item("10:14","10:20")];
  const {run,app,updated}=screen(async()=>json(queue.shift()));
  run('location.hash="#/";Date.now=()=>deadlineDate("2026-12-23","10:13")');
  await run("load()");
  await run("load()");
  assert.match(updated.textContent,/古い更新/);
  assert.match(app.innerHTML,/10:12/);
  assert.doesNotMatch(app.innerHTML,/まもなく締切/);
  await run("load()");
  assert.match(app.innerHTML,/まもなく締切/);
  assert.match(app.innerHTML,/10:20/);
  assert.doesNotMatch(updated.textContent,/古い更新/);
});

test("成績の更新は版が変わった月だけを取り直し、失敗・古い版では表示を維持する",async()=>{
  const paths=[];
  const bodies={"2026-11":'{"month":"2026-11","days":{}}',"2026-12":'{"month":"2026-12","days":{}}'};
  const idx={months:["2026-11","2026-12"],updated_at:"2026-12-23T10:00:00+09:00",
    month_versions:{"2026-11":sha256(bodies["2026-11"]),"2026-12":sha256(bodies["2026-12"])}};
  let fail=false;
  const {run,app,updated}=screen(async path=>{
    paths.push(path);
    if (fail) throw Error("offline");
    if (path.includes("index")) return json(structuredClone(idx));
    return new Response(bodies[path.split("/").pop().slice(0,7)]);
  });
  await run("renderStats()");
  assert.equal(paths.length,3);
  paths.length=0;
  idx.updated_at="2026-12-23T10:15:00+09:00";
  await run("renderStats()");
  assert.deepEqual(paths,["data/history/index.json"]);
  assert.match(updated.textContent,/成績の更新.*10:15/);
  paths.length=0;
  bodies["2026-12"]+="\n";
  idx.month_versions["2026-12"]=sha256(bodies["2026-12"]);
  await run("renderStats()");
  assert.deepEqual(paths,["data/history/index.json","data/history/2026-12.json"]);
  idx.updated_at="2026-12-23T10:04:00+09:00";
  await run("renderStats()");
  assert.match(updated.textContent,/更新失敗.*10:15/);
  fail=true;
  await run("renderStats()");
  assert.match(app.innerHTML,/通算/);
  assert.match(updated.textContent,/前回の成績/);
});

test("月別成績は生バイトで照合し、不一致ならその月を1回だけキャッシュを避けて再取得",async()=>{
  const raw='{"month":"2026-12","days":{},"memo":"更新済み"}\n';
  const idx={months:["2026-12"],month_versions:{"2026-12":sha256(raw)}};
  const modes=[];
  const {run,app,updated}=screen(async (path,opts)=>{
    if (path.includes("index")) return json(idx);
    modes.push(opts.cache);
    return new Response(modes.length===1 ? raw.trim() : raw);
  });
  await run("renderStats()");
  assert.deepEqual(modes,["no-cache","reload"]);
  assert.match(app.innerHTML,/通算/);
  assert.equal(run('statsSnapshot.months.get("2026-12").memo'),"更新済み");
  assert.doesNotMatch(updated.textContent,/一致しません/);
  await run("renderStats()");
  assert.equal(modes.length,2);
});

test("月別の版が揃うまで前回の成績と時刻を維持し、復旧後に警告を消す",async()=>{
  const first='{"month":"2026-12","days":{}}', second=first+"\n";
  const idx={months:["2026-12"],updated_at:"2026-12-23T10:00:00+09:00",month_versions:{"2026-12":sha256(first)}};
  let raw=first, count=0;
  const {run,app,updated}=screen(async path=>{
    if (path.includes("index")) return json(structuredClone(idx));
    count++;
    return new Response(raw);
  });
  await run("renderStats()");
  const previous=app.innerHTML;
  idx.month_versions["2026-12"]=sha256(second);
  idx.updated_at="2026-12-23T10:15:00+09:00";
  await run("renderStats()");
  assert.equal(count,3);
  assert.equal(app.innerHTML,previous);
  assert.match(updated.textContent,/版が一致しません.*前回の成績.*10:00/);
  assert.equal(run('statsSnapshot.versions["2026-12"]'),sha256(first));
  run('location.hash="#/";renderToday();location.hash="#/stats"');
  await run("renderStats()");
  assert.equal(app.innerHTML,previous);
  raw=second;
  await run("renderStats()");
  assert.match(updated.textContent,/成績の更新.*10:15/);
  assert.doesNotMatch(updated.textContent,/前回|一致しません/);
  assert.equal(run('statsSnapshot.versions["2026-12"]'),sha256(second));
});

test("初回の版不一致では再試行を案内し、旧形式や検証できない環境では毎回再読込",async()=>{
  const raw='{"month":"2026-12","days":{}}';
  const idx={months:["2026-12"],month_versions:{"2026-12":sha256(raw+"\n")}};
  let count=0;
  const fetch=async path=>{
    if (path.includes("index")) return json(idx);
    count++;
    return new Response(raw);
  };
  const {run,app,retry}=screen(fetch);
  await run("renderStats()");
  assert.match(app.innerHTML,/版が一致しません.*もう一度/);
  assert.equal(count,2);
  assert.equal(run("statsSnapshot"),null);
  idx.month_versions["2026-12"]=sha256(raw);
  await retry.onclick();
  assert.match(app.innerHTML,/通算/);
  const legacy=screen(fetch,{crypto:undefined});
  await legacy.run("renderStats()");
  await legacy.run("renderStats()");
  assert.equal(count,5);
  assert.match(legacy.updated.textContent,/版を確認できません/);
  delete idx.month_versions;
  await run("renderStats()");
  await run("renderStats()");
  assert.equal(count,7);
  assert.match(app.innerHTML,/通算/);
});

test("一覧は組番を分割せず、結果と予想を別に表示する",()=>{
  const {app,run}=screen();
  run(DAY+`TODAY.venues[0].races[0].result={order:"2-1-3",hits:{}};Date.now=()=>deadlineDate(TODAY.date,"20:10");renderToday()`);
  assert.match(app.innerHTML,/class="race-pick">最有力 /);
  assert.match(app.innerHTML,/class="race-order">結果 /);
  run('setMode("value")');
  assert.match(app.innerHTML,/class="race-pick">2連単 /);
});

test("サービスワーカーは自身の旧版だけを消し、オフライン用データの時刻も巻き戻さない",async()=>{
  const scope="https://example.org/boat/", prefix="boatrace:"+scope+":";
  const handlers={},deleted=[],storage=new Map();
  const caches={
    keys:async()=>["other-app","data","shell-v1",prefix+"shell-v1",prefix+"data"],
    delete:async key=>deleted.push(key),
    open:async name=>({
      match:async req=>storage.get(name+(req.url||req))?.clone(),
      put:async(req,res)=>storage.set(name+req.url,res)
    })
  };
  const self={registration:{scope},clients:{claim(){}},addEventListener:(k,f)=>handlers[k]=f};
  let response;
  vm.runInNewContext(fs.readFileSync("site/sw.js","utf8"),{URL,Response,self,caches,crypto:webcrypto,fetch:async()=>{
    if (!response) throw Error("offline");
    return response;
  }});
  let done;
  handlers.activate({waitUntil:p=>done=p});
  await done;
  assert.deepEqual(deleted,[prefix+"shell-v1"]);
  async function request(at,path="today.json") {
    response=at instanceof Response ? at : at ? Response.json({attempted_at:at}) : null;
    let result;
    handlers.fetch({request:{method:"GET",url:scope+"data/"+path},
      waitUntil:p=>done=p,respondWith:p=>result=p});
    await done;
    return result;
  }
  const latest="2026-12-23T10:10:00+09:00";
  await request(latest);
  const older=await request("2026-12-23T10:00:00+09:00");
  assert.equal(older.headers.get("X-Older-Response"),"1");
  assert.equal((await older.json()).attempted_at,latest);
  const offline=await request(null);
  assert.equal(offline.headers.get("X-Offline"),"1");
  assert.equal((await offline.json()).attempted_at,latest);
  const month='{"month":"2026-12","days":{}}\n';
  const path="history/2026-12.json";
  await request(Response.json({month_versions:{"2026-12":sha256(month)}}),"history/index.json");
  await request(new Response(month),path);
  await request(new Response(month.trim()),path);
  assert.equal(await (await request(null,path)).text(),month);
});

test("結果は公開版の組番・判定・公開時刻を一緒に表示し、元データを保持",()=>{
  const saved = {state:"snapshot",at:"2026-12-23T15:38:41+09:00",live:true,
    odds_at:"2026-12-23T15:36:00+09:00",
    hit:{win:["1"],place:["1"],exacta:["1-4"],quinella:["1-4"],trifecta:["1-4-3"]},
    return_picks:{exacta:[{combo:"1-4",odds:8,adjusted_odds:7,p:0.18,ev:1.26}]},
    scores:{hits:{win:true,place:true,exacta:true,quinella:true,trifecta:true},hits_return:{exacta:true}}};
  const race = {boats:[],rno:2,deadline:"15:42",result:{published:saved,order:"1-4-3",hits_return:{exacta:false}},
    return_picks:{exacta:[{combo:"1-5"}]}};
  const {run}=screen(null,{race});
  const html=run('MODE="return";const shown=resultView(race);archivedResult({name:"下関"},shown)');
  assert.match(html,/15:38:41/);
  assert.match(html,/2連単.*的中/);
  assert.match(html,/w4">4/);
  assert.doesNotMatch(html,/w5">5|NaN|undefined/);
  assert.match(run("hitMark(shown)"),/2連単○/);
  assert.match(run('MODE="hit";archivedResult({name:"下関"},shown)'),/3連単　的中/);
  assert.equal(race.return_picks.exacta[0].combo,"1-5");
  assert.equal(race.result.hits_return.exacta,false);
  for (const state of ["missing","held"]) {
    saved.state=state;
    const hidden=run('archivedResult({name:"下関"},resultView(race))');
    assert.match(hidden,/的中判定はありません/);
    assert.doesNotMatch(run("hitMark(resultView(race))"),/○|×/);
  }
});

test("照合待ちは対象場・時刻・反映済みの日付を出し、中止は予想を表示しない",()=>{
  const {run}=screen();
  assert.equal(run("pendingCard([])"),"");
  const html=run(`pendingCard([{date:"2026-12-18",applied_through:"2026-12-17",
    retry_at:"2026-12-19T16:33:00+09:00",reason:"不足",races:[{jcd:21,rno:10,reason:"<払戻>"}]}])`);
  assert.match(html,/芦屋 10R　&lt;払戻&gt;/);
  assert.match(html,/16:33/);
  assert.match(html,/2026-12-17まで反映/);
  assert.match(run('archivedResult({name:"福岡"},{cancelled:true,rno:12})'),/レース中止/);
});

test("公開版と取得版が異なる場合、公開時の予想段階とランクだけを表示",()=>{
  const {run,app}=screen();
  run(DAY + `const r=TODAY.venues[0].races[0];
    r.pred_live={confidence:'S'};r.pred_pre={confidence:'A'};
    const saved={state:'snapshot',live:false,confidence:'C',hit:{win:['1'],place:[],exacta:[],quinella:[],trifecta:[]}};
    r.result={published:saved,order:'1-2-3',hits:{win:true}};
    TODAY.reliability={published:{pre:{C:{n:5,win:[.6,0,1],tri:[.4,0,1]}}}};
    renderRace(7,1);`);
  assert.match(app.innerHTML,/単勝 C.*朝予想・単勝C.*最終公開版　5R/s);
  assert.doesNotMatch(app.innerHTML,/単勝 [AS]/);
  run('saved.live=true;saved.confidence="B";renderRace(7,1)');
  assert.match(app.innerHTML,/単勝 B.*直前予想・単勝B/s);
  run('saved.live=false;delete saved.confidence;renderRace(7,1)');
  assert.doesNotMatch(app.innerHTML,/単勝 [SABC]|過去成績/);
  assert.equal(run("r.pred_pre.confidence"),"A");
});

test("番組表の枠不足は選手交代と区別し、結果が出ても空の買い目や的中判定を表示しない",()=>{
  const {run,app}=screen();
  run(DAY + `const r=TODAY.venues[0].races[2];
    Object.assign(r,{program_missing:true,boats:[],hold:{reason:"番組表の<枠>が不足"},
      picks:${JSON.stringify(noPicks)},pred_pre:null,pred_live:null});renderToday();`);
  assert.match(app.innerHTML,/予想保留.*番組表の&lt;枠&gt;が不足/);
  assert.doesNotMatch(app.innerHTML,/選手交代/);
  run('renderRace(7,3)');
  assert.match(app.innerHTML,/予想保留.*番組表の&lt;枠&gt;が不足/s);
  assert.doesNotMatch(app.innerHTML,/選手交代|class="boats"|class="picks"|朝の予想|NaN|undefined/);
  run('delete r.program_missing;r.hold=null;r.result={order:"1-2-3",published:{state:"held",program_missing:true}};renderRace(7,3)');
  assert.match(app.innerHTML,/予想保留.*枠不足・重複.*結果.*的中判定はありません/s);
  assert.doesNotMatch(app.innerHTML,/選手交代|class="boats"|class="picks"|朝の予想/);
  assert.match(run('publicationWindows([],{issues:[{venue:"桐生",rno:6,code:"program"}]})'),/番組表の枠不足・重複.*桐生6R/);
});

test("同じ予算の3方式比較で点数差を補正し、保留と見送りを除く",()=>{
  const bets={hit:{win:[1,200,1]},value:{exacta:[2,200,1]},return:{win:[1,0,0]}};
  const skipped={...bets,return:{win:[0,0,0]}};
  const days=[{list:[{published:bets},{published:skipped},{published:{...bets,hold:true}},{}]}];
  const {run}=screen(null,{days});
  let html=run("modeBudget(days)");
  assert.match(html,/収支比較　1R/);
  assert.match(html,/200\.0%.*100\.0%.*0\.0%/s);
  assert.doesNotMatch(html,/NaN|Infinity|〜\d/);
  days.push({list:[{published:{...bets,hit:{win:[1,0,0]}}}]});
  html=run("modeBudget(days)");
  assert.match(html,/収支比較　2R/);
  assert.match(html,/0\.0%〜200\.0%/);
});

test("締切時点別の公開数、未到達理由、比較からの除外件数を区別",()=>{
  const windows={n:2,5:{live:0,odds:0},3:{live:1,odds:0},1:{live:1,odds:1},0:{live:2,odds:1}};
  const {run}=screen(null,{windows});
  const html=run(`publicationWindows([{delivery:{windows}},{}, {delivery:{windows}}],
    {windows,date:"2026-12-23",issues:[{venue:"桐生",rno:4,code:"budget"}]})`);
  assert.match(html,/速報・結果あり 2R/);
  assert.match(html,/確定 2日間・結果あり 4R/);
  assert.match(html,/50\.0%（2R）/);
  assert.match(html,/公開を優先して延期.*桐生4R/);
  const legacy=run('accuracyPeriod({orders:{},scores:{},orders_skipped:2,legacy_orders:{current:[0,0,0,1,6,500]}})');
  assert.match(legacy,/オッズ取得時/);
  assert.match(legacy,/2Rは着順比較から除外/);
});

// ワーカーを作り直し、メモリが消えた後に Cache Storage だけで復元できるかを確認する。
function offlineWorker(storage) {
  const scope="https://example.org/boat/", handlers={};
  const url=req=>req.url||req;
  const cache={
    match:async req=>storage.get(url(req))?.clone(),
    put:async(req,res)=>storage.set(url(req),res),
    keys:async()=>[...storage.keys()].map(url=>new Request(url)),
    delete:async req=>storage.delete(url(req))
  };
  const self={registration:{scope},addEventListener:(k,f)=>handlers[k]=f};
  let network;
  vm.runInNewContext(fs.readFileSync("site/sw.js","utf8"),{
    URL,Response,Request,ArrayBuffer,self,crypto:webcrypto,caches:{open:async()=>cache},
    fetch:async()=>{if (!network) throw Error("offline");return network;}
  });
  return {
    async request(path,body) {
      network=body===undefined ? null : new Response(body);
      let done,result;
      handlers.fetch({request:new Request(scope+path),waitUntil:p=>done=p,respondWith:p=>result=p});
      await done;
      return result;
    },
    async message(data,source=scope) {
      let done;
      handlers.message({source:{url:source},data,waitUntil:p=>done=p});
      await done;
    }
  };
}

test("初回の表示はSWの起動を待たず、取得済みデータを一度だけ保存してオフラインで復元",async()=>{
  const storage=new Map(), sw=offlineWorker(storage), posts=[];
  const path="data/today.json";
  const today={date:"2026-12-26",attempted_at:"2026-12-26T09:00:00+09:00",venues:[]};
  let activate,fetches=0;
  const worker={register:async()=>{},ready:new Promise(resolve=>{activate=resolve;})};
  const context=vm.createContext({navigator:{serviceWorker:worker},document:{getElementById(){}},
    AbortController,TextDecoder,setTimeout,clearTimeout,fetch:async()=>{fetches++;return Response.json(today);}});
  const js=fs.readFileSync("site/app.js","utf8");
  vm.runInContext(js.slice(0,js.indexOf("function deadlineDate")),context);
  const read=()=>vm.runInContext('getJSON("data/today.json",{})',context);
  assert.equal((await read()).date,today.date);
  assert.equal(storage.size,0);
  activate({active:{postMessage:(msg,transfer)=>posts.push(sw.message(structuredClone(msg,{transfer})))}});
  await new Promise(resolve=>setImmediate(resolve));
  await Promise.all(posts);
  assert.equal(fetches,1);
  assert.equal(posts.length,1);
  const offline=await offlineWorker(storage).request(path);
  assert.equal(offline.headers.get("X-Offline"),"1");
  assert.deepEqual(await offline.json(),today);
  worker.controller={};
  await read();
  assert.equal(posts.length,1);
});

test("全月の版が揃うまで前回の一式を維持し、再起動後も更新を再開できる",async()=>{
  const storage=new Map(), index="data/history/index.json";
  const months=["2026-11","2026-12"], path=m=>"data/history/"+m+".json";
  const body=(month,n)=>JSON.stringify({month,days:{},n});
  const meta=n=>JSON.stringify({months,updated_at:"2026-12-26T0"+n+":00:00+09:00",
    month_versions:Object.fromEntries(months.map(m=>[m,sha256(body(m,n))]))});
  const check=async n=>{
    const {request}=offlineWorker(storage);
    assert.equal(await (await request(index)).text(),meta(n));
    for (const m of months) assert.equal(await (await request(path(m))).text(),body(m,n));
  };
  const {request}=offlineWorker(storage);
  await request(index,meta(1));
  for (const m of months) await request(path(m),body(m,1));
  await check(1);
  await request(index,meta(2));
  await request(path(months[0]),body(months[0],2));
  await request(path(months[1]),body(months[1],1));
  await check(1);
  await offlineWorker(storage).request(path(months[1]),body(months[1],2));
  await check(2);
  assert.equal(storage.size,3);
  await request(index,JSON.stringify({months,updated_at:"2026-12-26T02:10:00+09:00",month_versions:{}}));
  await check(2);
  // 同一内容の月を再取得せず、目録の更新だけで切り替えられる。
  const newer=meta(2).replace("02:00:00","03:00:00");
  await request(index,newer);
  await request(index,meta(1));
  assert.equal(await (await request(index)).text(),newer);
});

test("旧SWの保存済み成績は新版の月別データの照合が終わるまで利用できる",async()=>{
  const root="https://example.org/boat/", index="data/history/index.json", path="data/history/2026-12.json";
  const month='{"month":"2026-12","days":{}}';
  const meta=body=>JSON.stringify({months:["2026-12"],month_versions:{"2026-12":sha256(body)}});
  const storage=new Map([[root+index,new Response(meta(month))],[root+path,new Response(month)]]);
  const {request}=offlineWorker(storage);
  await request(index,meta(month+"\n"));
  assert.equal(await (await request(index)).text(),meta(month));
  assert.equal(await (await request(path)).text(),month);
  await request(path,month+"\n");
  assert.equal(await (await request(index)).text(),meta(month+"\n"));
  assert.equal(await (await request(path)).text(),month+"\n");
  assert.equal(storage.size,2);
});

test("オッズ比較は方式別の対象・判定・払戻差を表示し、旧版の払戻を補完しない",()=>{
  const {run}=screen();
  const days = {"2026-12-26":{list:[
    {j:18,r:1,o:"2-1-3",hit_diff_v1:{first:230,tri:1980,conditional:1980}},
    {j:5,r:3,o:"1-4-5",hit_diff_v1:{conditional:-2020}}]}};
  const entry = {first_hits:.6,tri_hits:.45,first_loss:1.11,tri_loss:3.23};
  const report = {min_days:14,min_races:1000,days:14,races:1400,paid_races:1250,eligible:true,
    current:entry,blend:{...entry,tri_roi:.825},market:entry,
    conditional:{races:600,days:6,changed:2,days_won:1,days_lost:1,current_hits:251,trial_hits:251,
      current_yen:300000,trial_yen:299960}};
  const html = run(`challengerCard(${JSON.stringify(days)},${JSON.stringify(report)})`);
  assert.match(html,/採用候補（未反映）/);
  assert.match(html,/あと8日・400R/);
  assert.match(html,/新案だけ 1R ／ 現行だけ 1R/);
  assert.match(html,/徳山 1R/);
  assert.match(html,/\+1,980円/);
  assert.match(html,/-2,020円/);
  assert.match(html,/払戻記録がそろう1250R/);
  assert.match(html,/82.5%/);
  assert.match(html,/83.3%/);
  assert.doesNotMatch(html,/NaN|undefined|Infinity/);
  assert.equal(run("challengerCard({})"),"");
  const waiting=run("challengerCard({}, {min_days:14,min_races:1000,days:0,races:0,conditional:{days:0,races:0}})");
  assert.match(waiting,/確定結果を待っています/);
  assert.doesNotMatch(waiting,/NaN|undefined|Infinity/);
});

test("単勝の過去の再計算は固定期間の公開版と区別し、欠けた日の実績を推測しない",()=>{
  const {run}=screen();
  const days = {};
  for (let d of [23,24,25]) days["2026-12-"+d]={win_blend_v1:{n:110,live:{hits:60},blend:{hits:61}}};
  const html = run(`replayComparison(${JSON.stringify(days)})`);
  assert.match(html,/再計算.*411.*250.*254/);
  assert.match(html,/当時の公開版.*330.*180.*183/);
  delete days["2026-12-25"];
  assert.equal(run(`replayComparison(${JSON.stringify(days)})`),"");
});

test("速報の判定を保留した理由を一覧と詳細に表示する",()=>{
  const {app,run}=screen();
  run(DAY+`TODAY.venues[0].races[0].result_pending="multiple";Date.now=()=>deadlineDate(TODAY.date,"20:10");tick()`);
  assert.match(app.innerHTML,/複数の的中組を確認中/);
  run('location.hash="#/race/7/1";tick()');
  assert.match(app.innerHTML,/速報の的中判定は保留/);
  assert.doesNotMatch(app.innerHTML,/不的中/);
  assert.equal(run('pendingResult({result:{},result_pending:"invalid"})'),"");
});
