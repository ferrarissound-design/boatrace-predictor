const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

function screen(fetch, extra = {}) {
  const app = {}, retry = {}, updated = {classList:{toggle(){}}};
  const location = {hash:"#/stats"};
  const context = vm.createContext({
    ...extra,
    fetch, AbortController, navigator:{}, location,
    history:{replaceState(_state,_title,hash){location.hash=hash}},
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
  const {app,run}=screen(()=>new Promise(r=>{resolve=r}));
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
  const hrefs = [...app.innerHTML.matchAll(/href="(#\/race[^"]+)"/g)].map((x)=>x[1]);
  assert.deepEqual(hrefs, [2,1,2,3].map(r=>"#/race/2026-12-08/7/"+r));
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

test("古いデータの詳細を直接開いても参考表示になり、リンクには日付が付く",()=>{
  const {app,run}=screen();
  run(DAY + 'TODAY.stale=true;TODAY.status="waiting";renderToday()');
  assert.match(app.innerHTML,/#\/race\/2026-12-08\/7\/1/);
  run('location.hash="#/race/2026-12-08/7/1";renderToday()');
  assert.match(app.innerHTML,/前回取得したデータ.*参考表示/);
  assert.match(app.innerHTML,/蒲郡 1R/);
});

test("旧リンクも日付を固定し、日をまたいで別レースに差し替えない",()=>{
  const {app,run}=screen();
  run(DAY + 'location.hash="#/race/7/1";renderToday()');
  assert.equal(run("location.hash"),"#/race/2026-12-08/7/1");
  run('TODAY.date="2026-12-09";renderToday()');
  assert.match(app.innerHTML,/2026-12-08 のレースは、現在のデータでは表示できません/);
  assert.doesNotMatch(app.innerHTML,/蒲郡 1R/);
});

test("サーバー側のstaleがfalseでも、日付が過ぎた保存データには警告",()=>{
  const {app,run}=screen();
  run(DAY + 'TODAY.stale=false;warning="保存済み";Date.now=()=>deadlineDate("2026-12-09","00:01");location.hash="#/race/2026-12-08/7/1";renderToday()');
  assert.match(app.innerHTML,/前回取得したデータ.*参考表示/);
  assert.match(app.innerHTML,/保存済み/);
});

test("自動更新中に更新を押しても既存の通信完了を待つ",async()=>{
  let resolve, calls=0;
  const {run}=screen(()=>{calls++;return new Promise(r=>{resolve=r})});
  run('location.hash="#/";var B={};var existing=load()');
  const done=run("reloadNow(B)");
  await new Promise(r=>setImmediate(r));
  assert.equal(run("B.disabled"),true);
  assert.equal(calls,1);
  resolve(json({date:"2026-12-09",venues:[]}));
  await done;
  assert.equal(run("B.disabled"),false);
  assert.equal(calls,1);
});

test("一部の月だけ失敗したら部分集計を表示し、再試行で全月に戻る",async()=>{
  let fail=true;
  const {app,retry,run}=screen(async path=>{
    if(path.endsWith("index.json"))return json({months:["2026-11","2026-12"]});
    if(path.endsWith("2026-12.json")&&fail)return {ok:false,status:503};
    return json({month:path.slice(-12,-5),days:{}});
  });
  await run("renderStats()");
  assert.match(app.innerHTML,/未取得: 2026-12/);
  assert.match(app.innerHTML,/部分集計/);
  assert.match(app.innerHTML,/<h3>2026-11<\/h3>/);
  assert.doesNotMatch(app.innerHTML,/通算/);
  fail=false;
  await retry.onclick();
  assert.match(app.innerHTML,/通算/);
  assert.match(app.innerHTML,/<h3>2026-12<\/h3>/);
});

test("Service Workerは回線断と503で保存済みJSONへフォールバックする",async()=>{
  const handlers = {};
  let status=503, saved=true, writes=0;
  const origin="https://example.test";
  vm.runInNewContext(fs.readFileSync("site/sw.js","utf8"),{
    self:{addEventListener:(type,fn)=>{handlers[type]=fn}},location:{origin},
    URL,Response,Headers,
    fetch:async()=>{
      if(status===0)throw new TypeError("offline");
      return new Response('{"network":true}',{status});
    },
    caches:{
      match:async()=>saved?new Response('{"saved":true}',{headers:{"Content-Type":"application/json"}}):undefined,
      open:async()=>({put:async()=>{writes++}})
    }
  });
  async function fetchData(){
    let response;const pending=[];
    handlers.fetch({request:{method:"GET",url:origin+"/data/today.json"},
      respondWith:p=>{response=p},waitUntil:p=>pending.push(p)});
    const res=await response;await Promise.all(pending);return res;
  }
  for(const s of [503,0]){
    status=s;const res=await fetchData();assert.equal(res.headers.get("X-Offline"),"1");
    assert.deepEqual(await res.json(),{saved:true});
  }
  status=404;assert.equal((await fetchData()).status,404);
  status=503;saved=false;assert.equal((await fetchData()).status,503);
  status=200;assert.equal((await fetchData()).status,200);assert.equal(writes,1);
});

test("直接開いたレースの取得に失敗したら読み込み中の表示を残さない",async()=>{
  const {app,run}=screen(async()=>{throw new TypeError("offline")});
  await run('location.hash="#/race/2026-12-08/7/1";load()');
  assert.match(app.innerHTML,/レースデータを読み込めませんでした/);
  assert.doesNotMatch(app.innerHTML,/読み込み中/);
});

test("Service Workerの更新で旧画面キャッシュだけを置き換え、データは残す",async()=>{
  const handlers={}, entries=new Set(["shell-v9","data"]);
  let assets, claimed=false, skipped=false;
  vm.runInNewContext(fs.readFileSync("site/sw.js","utf8"),{
    self:{addEventListener:(type,fn)=>{handlers[type]=fn},skipWaiting:()=>{skipped=true},
      clients:{claim:()=>{claimed=true}}},
    caches:{
      open:async key=>{entries.add(key);return {addAll:async paths=>{assets=paths}}},
      keys:async()=>[...entries],delete:async key=>entries.delete(key)
    }
  });
  const event=type=>new Promise(resolve=>handlers[type]({waitUntil:resolve}));
  await event("install");
  assert.ok(skipped);
  assert.ok(assets.includes("app.js"));
  await event("activate");
  assert.deepEqual([...entries],["data","shell-v10"]);
  assert.ok(claimed);
});
