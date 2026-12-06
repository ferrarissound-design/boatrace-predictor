const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

function screen(fetch) {
  const app = {}, retry = {}, updated = {classList:{toggle(){}}};
  const context = vm.createContext({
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
