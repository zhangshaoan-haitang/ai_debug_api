// 处理邀请登录、会话切换和提问，按仿真结果绘制 SVG 与波特图，滑杆只请求重算接口并单独展示调用轨迹。
"use strict";

const $ = id => document.getElementById(id);
const presets = {
  rc_lowpass: {r: 1000, c: 100e-9}, rc_highpass: {r: 1000, c: 100e-9},
  rlc_series: {r: 10, l: .01, c: 1e-6},
  voltage_divider: {vin: 12, r1: 10000, r2: 20000, load: 1000},
  inverting_amp: {vin: .2, rin: 1000, rf: 10000},
  non_inverting_amp: {vin: .2, rg: 1000, rf: 10000},
};
const fields = {
  fc_hz:"截止频率", f0_hz:"谐振频率", gain_db:"特征点增益", phase_deg:"相位",
  bandwidth_hz:"半功率带宽", q:"品质因数 Q", vout:"输出电压", vin:"输入电压",
  gain:"电压增益", deviation_pct:"偏差", target_hz:"目标频率",
};
const symbols = {R:"Ω", C:"F", L:"H"};
let active, initial, draft, axis = "gain_db", cursor = 0, marker;
let pending = 0, debounce, currentRequest, sid = "", busy = false, historyVersion = 0;
const clone = value => JSON.parse(JSON.stringify(value));

function element(tag, text, css, parent) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (css) node.className = css;
  if (parent) parent.append(node);
  return node;
}

function engineering(value, unit) {
  const scales = [[1e9,"G"],[1e6,"M"],[1e3,"k"],[1,""],[1e-3,"m"],[1e-6,"µ"],[1e-9,"n"],[1e-12,"p"]];
  const [scale, prefix] = scales.find(([scale]) => Math.abs(value)>=scale) || [1,""];
  return Number((value / scale).toFixed(3)) + " " + prefix + unit;
}

function svg(parent, tag, attrs, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  parent.append(node);
  return node;
}

// 电路形状全部来自模板。网络响应只提供参数，不解释 HTML 或可执行代码。
function drawCircuit({spec, result}) {
  const root = $("schema"), name = spec.template, d = result.display;
  root.replaceChildren();
  const path = (line, css = "wire") => svg(root, "path", {d:line, class:css});
  const dot = (x,y) => svg(root,"circle",{cx:x,cy:y,r:4,fill:"var(--ink)"});
  const label = (x,y,s,a="middle",css="") => svg(root,"text",{x,y,"text-anchor":a,class:css},s);
  if (!name) {
    label(220, 125, "自定义拓扑暂无原理图");
    return;
  }
  const ground = (x,y) => path("M"+x+" "+y+"v8m-13 0h26m-21 5h16m-11 5h6");
  function component(id,x,y,vertical=false) {
    const group = svg(root,"g",{transform:"translate("+x+" "+y+") rotate("+(vertical?90:0)+")"});
    const body = {
      R:"M-36 0h9l4-9 8 18 8-18 8 18 8-18 8 18 8-18 4 9h7",
      C:"M-36 0h30m0-16v32m12-32v32m0-16h30",
      L:"M-36 0h4a8 9 0 0 1 16 0a8 9 0 0 1 16 0a8 9 0 0 1 16 0a8 9 0 0 1 16 0h4"
    }[id[0]];
    svg(group,"path",{class:"element",d:body});
    const xx=vertical ? x+19 : x, yy=vertical ? y-4 : y-27;
    label(xx,yy,id,vertical?"start":"middle");
    label(xx,yy+15,d[id],vertical?"start":"middle","hot");
  }
  function source(x,y) {
    const input = spec.components.find(c=>c.id==="V1").value;
    const amplitude = typeof input==="number"?input:input.ac_mag;
    svg(root,"circle",{cx:x,cy:y,r:20,class:"element"});
    if(spec.analysis.type==="ac") path("M"+(x-12)+" "+y+"q6-16 12 0t12 0");
    else label(x,y+4,"±");
    label(x,y-29,"V1");
    label(x,y+39,engineering(amplitude,"V"),"middle","hot");
  }
  if(name.endsWith("_amp")) {
    const inv=name==="inverting_amp", inputY=inv?105:153;
    path("M240 82 L240 176 L323 129 Z","element");
    label(253,110,"−"); label(253,157,"+"); label(275,133,"U1");
    path("M323 129H395M354 129V43H311M239 43H194V105H240");
    component("Rf",275,43); dot(354,129);dot(194,105);
    label(398,117,"OUT","middle","hot");label(48,inputY-14,"IN");
    if(inv) {
      path("M31 105H78M150 105H194M240 153H212V183");
      component("Rin",114,105);ground(212,183);
    } else {
      path("M31 153H240M194 105H151M79 105H59V115");
      component("Rg",115,105);ground(59,115);
    }
    label(50,inputY+23,d.vin,"middle","hot");
    dot(31,inputY);dot(395,129);
    return;
  }
  const rlc=name==="rlc_series", divider=name==="voltage_divider";
  const x = rlc ? 320 : 250, loaded = Boolean(d.RL);
  const top = name==="rc_highpass" ? "C1":"R1";
  const bottom = divider?"R2":name==="rc_lowpass"?"C1":"R1";
  path("M62 104V65H105M62 144V186H"+(loaded?354:x));
  source(62,124);
  if(rlc) {
    component("L1",141,65); component("C1",247,65);
    path("M177 65H211M283 65H391");
  } else {
    component(top,141,65);
    path("M177 65H391");
  }
  path("M"+x+" 65V89M"+x+" 161V186");
  component(bottom,x,125,true); dot(x,65);
  if(loaded) {
    path("M354 65V89M354 161V186");
    component("RL",354,125,true);dot(354,65);dot(x,186);
  }
  dot(391,65);label(390,48,"OUT","middle","hot");
  ground(x,186);
}

function renderMetrics(result) {
  const tbl=$("metrics"), d=result.display;
  tbl.replaceChildren();
  const tr=tbl.insertRow();
  let keys = result.curve.length ? ("q" in d ? ["f0_hz","q","bandwidth_hz","gain_db"] :
    ["fc_hz","gain_db","phase_deg","deviation_pct"]) : ["vout","vin","gain"];
  for(const key of keys.filter(k=>k in d)) {
    const cell=tr.insertCell();
    element("small",fields[key],"",cell);
    const [v,unit]=d[key].split(" ");
    element("b",v,"",cell);
    if(unit && key!=="q") element("i",unit,"",cell);
  }
  $("warnings").textContent=result.warnings.join(" ");
  $("frequency").hidden=!result.curve.length;
  $("dc-note").hidden=Boolean(result.curve.length);
  $("dc-note").textContent=active.spec.template==="voltage_divider" ?
    "直流工作点 · R1 为上臂，R2 为下臂。负载 RL 与下臂并联，调小负载电阻会拉低输出电压。" :
    "直流工作点 · 假定理想运放在线性负反馈区，未模拟电源限幅和饱和。";
}

function drawPlot() {
  if(!active || !active.result.curve.length || !$("bode").clientWidth) return;
  const chart=$("bode"), data=active.result.curve;
  const w=chart.clientWidth, h=chart.clientHeight, x0=45,x1=w-22,y0=25,y1=h-30;
  chart.setAttribute("viewBox","0 0 "+w+" "+h);
  chart.replaceChildren();
  const freq = i => data[i].freq_hz, log=Math.log10;
  // 刻度对齐 10 的整数次幂。仅扩展坐标范围，不外推实测曲线。
  const minLog=log(freq(0)),maxLog=log(freq(data.length-1));
  const first=Math.round(minLog),last=Math.round(maxLog);
  const left=Math.min(minLog,first),right=Math.max(maxLog,last);
  const x=f=>x0+(log(f)-left)/(right-left)*(x1-x0);
  const numbers=data.map(p=>p[axis]), lo=Math.min(...numbers),hi=Math.max(...numbers);
  const delta=Math.max((hi-lo)/4,.1);
  const decade=10**Math.floor(log(delta));
  const tick=([1,2,2.5,5,10].find(f=>f*decade>=delta)||10)*decade;
  const bottom=Math.floor(lo/tick)*tick,top=Math.max(bottom+tick, Math.ceil(hi/tick)*tick);
  const y=v=>y1-(v-bottom)/(top-bottom)*(y1-y0);
  const color=axis==="gain_db"?"var(--warm)":"var(--teal)";
  const label=(xx,yy,t,anchor="middle",css="")=>svg(chart,"text",{x:xx,y:yy,"text-anchor":anchor,class:css},t);
  const line=(xa,ya,xb,yb,props={})=>svg(chart,"line",{x1:xa,y1:ya,x2:xb,y2:yb,stroke:"var(--line)",...props});
  for(let i=0;i<=Math.round((top-bottom)/tick);i++) {
    const val=bottom+tick*i;
    line(x0,y(val),x1,y(val));
    label(x0-9,y(val)+4,Number(val.toFixed(3)),"end");
  }
  label(x0-9,13,axis==="gain_db"?"dB":"°","end");
  const stride=Math.max(1,Math.ceil((last-first)*54/(x1-x0)));
  for(let exponent=first;exponent<=last;exponent+=stride){
    const f=10**exponent,xx=x(f);
    line(xx,y0,xx,y1);
    const text=engineering(f,"Hz").replace(" ","");
    label(xx,y1+20,text,xx>x1-15?"end":xx<x0+15?"start":"middle");
  }
  const grad=svg(svg(chart,"defs",{}),"linearGradient",{id:"fade",x1:0,y1:0,x2:0,y2:1});
  svg(grad,"stop",{offset:"0%","stop-color":color,"stop-opacity":.17});
  svg(grad,"stop",{offset:"100%","stop-color":color,"stop-opacity":0});
  const pts=data.map(p=>x(p.freq_hz)+","+y(p[axis])).join(" ");
  svg(chart,"polygon",{points:x(freq(0))+","+y1+" "+pts+" "+x(freq(data.length-1))+","+y1,fill:"url(#fade)"});
  svg(chart,"polyline",{points:pts,fill:"none",stroke:color,"stroke-width":2.5,"stroke-linejoin":"round"});
  const d=active.result.metrics, center=d.fc_hz||d.f0_hz;
  if(center>=freq(0) && center<=freq(data.length-1)){
    const xx=x(center);
    line(xx,y0,xx,y1,{stroke:"var(--accent)","stroke-dasharray":"4 4"});
    label(Math.max(x0+46,Math.min(x1-40,xx)),14,(d.fc_hz?"fc ":"f₀ ")+engineering(center,"Hz"),"middle","marker");
  }
  const guide=line(x0,y0,x0,y1,{stroke:"var(--muted)","stroke-dasharray":"2 4"});
  const point=svg(chart,"circle",{r:5,fill:color,stroke:"var(--paper)","stroke-width":2});
  marker=i=>{
    cursor=Math.min(data.length-1,Math.max(0,i));
    const p=data[cursor], xx=x(p.freq_hz);
    guide.setAttribute("x1",xx);guide.setAttribute("x2",xx);
    point.setAttribute("cx",xx);point.setAttribute("cy",y(p[axis]));
    $("readout").textContent=engineering(p.freq_hz,"Hz")+"  ·  "+p.gain_db.toFixed(2)+" dB  ·  "+p.phase_deg.toFixed(2)+"°";
  };
  const nearest=value=>data.reduce((i,p,j)=>Math.abs(x(p.freq_hz)-value)<Math.abs(x(freq(i))-value)?j:i,0);
  marker(center?nearest(x(center)):0);
  chart.onpointermove=e=>marker(nearest(e.clientX-chart.getBoundingClientRect().left));
  chart.onpointerdown=chart.onpointermove;
  chart.onkeydown=e=>{
    if(["ArrowLeft","ArrowRight"].includes(e.key)) {
      e.preventDefault();
      marker(cursor+(e.key==="ArrowLeft"?-1:1));
    }
  };
}


async function request(url, body, signal) {
  const r = await fetch(url, {method:body?"POST":"GET",credentials:"same-origin",signal,
    ...(body?{headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}:{})});
  if(r.status===401) {
    if(!$("gate").open) $("gate").showModal();
    throw Error("请重新登录");
  }
  if(r.status===429) throw Error("操作较频繁，请在 "+(r.headers.get("Retry-After")||60)+" 秒后再试。");
  const payload=await r.json();
  if(!r.ok) throw Error(typeof payload.detail==="string"?payload.detail:"请检查参数和单位");
  return payload;
}

function invalidate() {
  clearTimeout(debounce);
  if(currentRequest) currentRequest.abort();
  pending++;
}
function sliders(spec) {
  const target=$("sliders");
  target.replaceChildren();
  for(const c of spec.components.filter(c=>symbols[c.type])) {
    const label=element("label",undefined,"slider",target);
    const row=element("span",c.id,"",label);
    const output=element("output",engineering(c.value,symbols[c.type]),"",row);
    const input=element("input",undefined,"",label);
    Object.assign(input,{type:"range",min:-100,max:100,value:0,step:1});
    input.setAttribute("aria-label","调节 "+c.id);
    input.setAttribute("aria-valuetext",output.textContent);
    input.oninput=()=>{
      invalidate();
      const v=Number((c.value*10**(Number(input.value)/100)).toPrecision(5));
      draft.components.find(part=>part.id===c.id).value=v;
      output.textContent=engineering(v,symbols[c.type]);
      input.setAttribute("aria-valuetext",output.textContent);
      $("live").textContent="参数已变化，正在重算…";
      $("status").textContent="待更新";
      debounce=setTimeout(()=>recalculate({spec:draft},false),320);
    };
  }
}
function render(data, reset) {
  active=data;
  draft=clone(active.spec);
  if(reset){
    initial=clone(data.spec);
    sliders(initial);
  }
  $("template").value=active.spec.template;
  $("mode").textContent=active.spec.analysis.type.toUpperCase();
  $("notice").textContent="";
  $("experiment").setAttribute("aria-busy","false");
  $("live").textContent="拖动滑杆，自动重新仿真";
  $("status").textContent=active.result.curve.length?active.result.curve.length+" 个频点 · 对数扫频":"直流工作点";
  drawCircuit(active);
  renderMetrics(active.result);
  drawPlot();
}
async function recalculate(payload,reset=true) {
  invalidate();
  const current=pending;
  currentRequest=new AbortController();
  $("experiment").setAttribute("aria-busy","true");
  $("status").textContent="计算中…";
  try{
    const data=await request("/circuit/simulate",payload,currentRequest.signal);
    if(current===pending) render(data,reset);
  }catch(e){
    if(current!==pending)return;
    $("notice").textContent="仿真未更新。"+e.message;
    $("experiment").setAttribute("aria-busy","false");
    $("status").textContent="未更新";
    $("live").textContent="请稍后重试";
    if(active) {
      $("template").value=active.spec.template;
      draft=clone(active.spec);
      sliders(draft);
    }
  }
}
function chooseTemplate() {
  const template=$("template").value;
  return recalculate({template,params:presets[template]});
}
$("reset").onclick=()=>initial ? recalculate({spec:initial}) : chooseTemplate();
$("template").onchange=chooseTemplate;
for(const button of document.querySelectorAll("[data-axis]")) {
  button.onclick=()=>{
    axis=button.dataset.axis;
    for(const b of document.querySelectorAll("[data-axis]")) b.setAttribute("aria-pressed",b===button);
    drawPlot();
  };
}
function showPage(page) {
  $("workspace").dataset.page=page;
  for(const b of document.querySelectorAll("button[data-page]")) b.setAttribute("aria-pressed",b.dataset.page===page);
  if(page==="lab") drawPlot();
}
for(const b of document.querySelectorAll("button[data-page]")) b.onclick=()=>showPage(b.dataset.page);
new ResizeObserver(drawPlot).observe($("plot"));

function addMessage(role,text){
  $("intro").hidden=true;
  const msg=element("div",text,"msg "+role,$("chat"));
  $("chat").scrollTop=$("chat").scrollHeight;
  return msg;
}
function trace(reply){
  const panel=element("details",undefined,"",$("chat"));
  const local=reply.trace.some(step=>step.source==="local_plan");
  const attempts=reply.model_trace || [];
  const model=attempts.length>0 || reply.trace.some(step=>step.source==="llm");
  const models=[...new Set(attempts.filter(a=>a.ok).map(a=>a.model))];
  const fallback=attempts.some(a=>a.provider==="DeepSeek" && !a.ok);
  const origin=local ? (model?" [模型] + [本地规划]":" [本地规划]") : "";
  const used=models.length?" · "+models.join(" → "):"";
  element("summary","Agent Trace"+origin+used+(fallback?" [降级]":"")+" · "+reply.steps+" 步 · "+reply.total_tokens+" tokens","",panel);
  for(const attempt of attempts){
    const label=attempt.provider+" · "+attempt.model;
    element("p",label+(attempt.ok?" · 成功":" · "+(attempt.provider==="DeepSeek"?"降级原因":"失败原因")+"为"+attempt.reason),"model-event",panel);
  }
  for(const step of reply.trace){
    const item=element("div",step.step+"  "+step.tool,"trace-step"+(step.ok?"":" fail"),panel);
    const source=step.reason==="pending_simulation"?"本地补算":step.source==="local_plan"?"本地规划":step.model||"模型";
    element("small",source,"",item);
    element("span",step.ok?"成功":"失败","",item);
  }
  if(!reply.trace.length) element("p","本次没有调用工具。","",panel);
  element("small","结束原因 · "+reply.stop_reason,"",panel);
}
function addAnswer(reply){
  addMessage("assistant",reply.answer);
  if(reply.example){
    const example=element("button","试试这样问 · "+reply.example,"example-guide",$("chat"));
    example.onclick=()=>{
      $("text").value=reply.example;
      $("text").focus();
    };
  }
  const actions=element("div",undefined,"chat-actions",$("chat"));
  const copy=element("button","复制回答","text-button",actions);
  copy.onclick=async()=>{
    try { await navigator.clipboard.writeText(reply.answer);copy.textContent="已复制"; }
    catch {copy.textContent="请选中文字复制";}
  };
  if(reply.spec && reply.result){
    const open=element("button","在实验台查看 ↗","text-button",actions);
    open.onclick=()=>{invalidate();render(reply,true);showPage("lab");};
    invalidate();
    render(reply,true);
  }else if(!reply.ok && active){
    $("notice").textContent="上次仿真 · 本次问题未产生新的仿真结果。";
  }
  trace(reply);
  $("chat").scrollTop=$("chat").scrollHeight;
}
function resetChat(){
  historyVersion++;
  $("chat").replaceChildren($("intro"));
  $("intro").hidden=false;
  $("chat").scrollTop=0;
  showPage("chat");
}
async function refreshSessions(){
  const data=await request("/sessions");
  const options=$("sessions");
  options.replaceChildren(new Option("新会话",""));
  for(const chat of data.sessions) options.add(new Option(chat.title,chat.session_id));
  options.value=sid;
}
$("sessions").onchange=async e=>{
  sid=e.target.value;
  resetChat();
  if(!sid) return;
  const version=historyVersion;
  try{
    const data=await request("/sessions/"+encodeURIComponent(sid)+"/messages");
    if(version!==historyVersion)return;
    for(const row of data.messages) addMessage(row.role==="user"?"user":"assistant",row.content);
  }catch(e){if(version===historyVersion)addMessage("error",e.message);}
};
$("new-chat").onclick=()=>{
  sid="";$("sessions").value="";resetChat();$("text").focus();
};
async function ask(text){
  if(busy || !text.trim())return;
  busy=true;
  historyVersion++;
  ["send","sessions","new-chat"].forEach(id=>$(id).disabled=true);
  addMessage("user",text);
  const wait=addMessage("note","正在分析电路条件…");
  try{
    if(!sid){
      const created=await request("/sessions",{title:text.slice(0,32)});
      sid=created.session_id;
      await refreshSessions();
    }
    const data=await request("/circuit/ask",{question:text,session_id:sid});
    wait.remove();
    addAnswer(data);
  }catch(e){
    wait.remove();addMessage("error",e.message||"请求失败，请稍后重试");
    if(!$("text").value) $("text").value=text;
  }finally{
    busy=false;
    ["send","sessions","new-chat"].forEach(id=>$(id).disabled=false);
  }
}
$("composer").onsubmit=e=>{
  e.preventDefault();
  if(busy)return;
  const text=$("text").value.trim();
  $("text").value="";
  ask(text);
};
$("text").onkeydown=e=>{
  if(e.key==="Enter" && !e.shiftKey && !e.isComposing){e.preventDefault();$("composer").requestSubmit();}
};
for(const button of document.querySelectorAll("[data-question]")) button.onclick=()=>ask(button.dataset.question);

async function boot(){
  try{
    const url=new URL(location.href);
    const pw=url.searchParams.get("pw");
    if(pw){
      url.searchParams.delete("pw");
      history.replaceState(null,"",url.pathname+url.search);
      try { await refreshSessions(); }
      catch {
        await request("/auth/key",{pw});
        $("gate").close();
        await refreshSessions();
      }
    }else await refreshSessions();
    await chooseTemplate();
  }catch(e){$("notice").textContent=e.message;}
}
$("gate-form").onsubmit=async e=>{
  e.preventDefault();
  const button=e.target.querySelector("button");
  button.disabled=true;
  try{
    await request("/login",{password:$("pwd").value});
    $("pwd").value="";$("gate").close();sid="";resetChat();
    await boot();
  }catch{$("gate-msg").textContent="验证失败，请确认访问密码。";}
  finally{button.disabled=false;}
};
boot();
