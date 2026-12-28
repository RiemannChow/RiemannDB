"use strict";
const $ = id => document.getElementById(id);
const canvas = document.querySelector("canvas");
const form = document.querySelector("form");
const filters = ["q","episode","modality","frame","fact"];
let rows = [], selected, points = [], offset = 0, generation = 0, revision = 0, timer;
function element(tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}
const stamp = seconds => new Date(seconds * 1000).toLocaleString();
const url = (route, args) => route + "?" + new URLSearchParams({robot:$("robot").value || 0,...args});
async function json(route, args) {
  const response = await fetch(url(route,args));
  if (!response.ok) throw Error("Selection unavailable");
  return response.json();
}
function stop() {
  clearInterval(timer);
  timer = null;
  $("play").textContent = "▶ Replay page";
}
async function load(start = 0) {
  stop();
  const current = ++generation;
  ++revision;
  offset = start;
  rows = [];
  selected = null;
  draw();
  for (const id of ["detail","preview","list","stats","range","number"]) $(id).replaceChildren();
  $("prev").disabled = $("next").disabled = $("play").disabled = true;
  $("status").textContent = "Reading…";
  try {
    const data = await json("timeline",{offset,...Object.fromEntries(filters.map(k=>[k,$(k).value]))});
    if (current !== generation) return;
    if (!$("robot").length) data.robots.forEach((name,i)=>$("robot").add(new Option(name,i)));
    rows = data.items;
    const s = data.stats;
    $("stats").textContent = s.records+" resident · "+s.cold+" cold · "+
      (s.used_bytes/1048576).toFixed(2)+" / "+(s.budget_bytes/1048576).toFixed(2)+" MiB logical";
    $("range").textContent = rows.length ? (start+1)+"–"+(start+rows.length) : "0";
    $("prev").disabled = !start;
    $("next").disabled = !data.more;
    $("play").disabled = !rows.length;
    $("status").textContent = "";
    rows.forEach(r=>{
      const b = element("button",r.text.slice(0,140));
      b.dataset.id = r.id;
      b.prepend(element("time",stamp(r.observed_at)+" · "+r.modality+" · #"+r.id));
      b.onclick = ()=>{stop();inspect(r.id)};
      $("list").append(b);
    });
    if(rows.length) inspect(rows[0].id);
    else $("list").append(element("article","No matching observations."));
  } catch {
    if(current===generation) $("status").textContent="Could not load observations. Check the database and filters.";
  }
}
async function inspect(id) {
  const current = ++revision;
  const panel = $("detail");
  panel.replaceChildren();
  $("preview").replaceChildren();
  $("number").textContent = "#"+id;
  for (const b of $("list").children) b.classList.toggle("active",Number(b.dataset.id)===id);
  try {
    const {memory:m,trace} = await json("detail",{id});
    if(current!==revision) return;
    selected = m;
    draw();
    function field(label,value){
      panel.append(element("h3",label),element("div",value ?? "—"));
    }
    field("Observation",m.text);
    field("Observed",stamp(m.observed_at));
    field("Source",m.source);
    field("Position",m.position && m.frame+" · "+m.position.join(", "));
    field("Retention",m.tier+" · "+(m.pinned?"pinned":"unpinned")+" · "+m.hits+" hits");
    field("Strength",m.strength.toFixed(3));
    const bar = document.createElement("progress");
    bar.value = m.strength;
    panel.append(bar);
    field("Fact status",m.current?"Current":"Historical");
    for(const k of ["episode","fact"]) if(m[k]){
      const b = element("button","Show "+k+" · "+m[k]);
      b.onclick=()=>{filters.forEach(k=>$(k).value="");$(k).value=m[k];load()};
      panel.append(b);
    }
    field("Evidence",trace.length+" node(s)");
    for(const e of trace){
      const b = element("button","#"+e.id+" · "+(e.source||"unknown")+" · "+
        Math.round(e.confidence*100)+"%"+(e.parents.length?" ← "+e.parents.join(", "):""));
      b.onclick=()=>{stop();inspect(e.id)};
      panel.append(b);
    }
    panel.append(element("h3","Metadata"),element("pre",JSON.stringify(m.metadata,null,2)));
    const kind = {image:"img",video:"video",audio:"audio"}[m.modality];
    const preview = $("preview");
    if (["img","audio","video"].includes(kind)) {
      const media = document.createElement(kind);
      media.controls = true;
      media.alt = m.text;
      media.onerror=()=>{if(current===revision) preview.textContent="No supported media within 32 MiB."};
      media.src=url("media",{id});
      preview.append(media);
    } else preview.textContent=m.text;
  } catch {
    if(current===revision) panel.textContent="Observation or evidence unavailable. Refresh the timeline.";
  }
}
function draw(){
  const ctx=canvas.getContext("2d");
  ctx.clearRect(0,0,880,540);
  points=[];
  const frame=selected?.frame;
  const located=rows.filter(r=>r.position && r.frame===frame);
  $("space").textContent=(frame||"")+" · "+located.length+" points";
  ctx.font="22px system-ui";
  ctx.fillStyle="#bcd5de";
  if(!located.length){ctx.fillText("No positions in this frame",42,70);return}
  const axis=[0,1,2].map(i=>located.map(r=>r.position[i]));
  const center=axis.map(a=>(Math.min(...a)+Math.max(...a))/2);
  const scale=270/Math.max(.1,...axis.map(a=>Math.max(...a)-Math.min(...a)));
  const yaw=$("angle").value*Math.PI/180, tilt=$("tilt").value*Math.PI/180;
  function project(x,y,z){
    const d=x*Math.sin(yaw)+y*Math.cos(yaw);
    return [440+x*Math.cos(yaw)-y*Math.sin(yaw),270+d*Math.sin(tilt)-z*Math.cos(tilt)];
  }
  ctx.strokeStyle="#345461";
  for(let i=-240;i<=240;i+=40){
    ctx.beginPath();
    ctx.moveTo(...project(i,-240,0));ctx.lineTo(...project(i,240,0));
    ctx.moveTo(...project(-240,i,0));ctx.lineTo(...project(240,i,0));ctx.stroke();
  }
  for(const r of located){
    const [x,y]=project(...r.position.map((v,i)=>(v-center[i])*scale));
    const active=r.id===selected.id;
    ctx.fillStyle=active?"#ffbe73":"#6cdec6";
    ctx.beginPath();ctx.arc(x,y,active?12:7,0,2*Math.PI);ctx.fill();
    if(active)ctx.fillText("#"+r.id,x+18,y-12);
    points.push({x,y,id:r.id});
  }
}
canvas.onclick=e=>{
  const x=e.offsetX*880/canvas.clientWidth,y=e.offsetY*540/canvas.clientHeight;
  const p=points.find(p=>Math.hypot(p.x-x,p.y-y)<18);
  if(p){stop();inspect(p.id)}
};
$("angle").oninput=$("tilt").oninput=draw;
$("robot").onchange=()=>{filters.forEach(k=>$(k).value="");load()};
$("prev").onclick=()=>load(Math.max(0,offset-100));
$("next").onclick=()=>load(offset+100);
$("play").onclick=()=>{
  if(timer)return stop();
  let i=rows.length;
  $("play").textContent="■ Stop";
  function step(){inspect(rows[--i].id);if(!i)stop()}
  timer=setInterval(step,2000);
  step();
};
form.onsubmit=e=>{e.preventDefault();load()};
form.onreset=()=>queueMicrotask(()=>load());
load();

$("probe").onsubmit = async event => {
  event.preventDefault();
  const robot = $("robot").value || 0;
  const output = $("matches");
  output.textContent = "Scanning…";
  try {
    const response = await fetch("vector", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({robot,space:$("space").value,vector:JSON.parse($("vector").value)})});
    if (!response.ok) throw Error();
    const data = await response.json();
    if (robot === $("robot").value) output.textContent = data.ms.toFixed(2)+" ms · IDs "+(data.ids.join(", ") || "none");
  } catch { output.textContent = "Check the space and JSON vector."; }
};
$("robot").addEventListener("change", () => $("matches").replaceChildren());
