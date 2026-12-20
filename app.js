const $ = (selector) => document.querySelector(selector);
const all = (selector) => [...document.querySelectorAll(selector)];
const zh = document.documentElement.lang === "zh-CN";
const t = (en, cn) => zh ? cn : en;

// Both translations are complete documents. Keep the active section on a language change.
const language = $(".language");
const target = new URL(language.href);
if (location.protocol !== "file:") target.pathname = target.pathname.replace(/index\.html$/, "");
const headings = all("article section, article h3, article dt, article details");
for (const [i, element] of headings.entries()) {
  if (!element.id) element.id = element.closest("section").id + "-" + i;
}
const links = all("aside a[href^='#']");
const sections = all("article section");
const menu = $("#menu"), chapters = $("#chapters");
const github = document.createElement("a");
github.href = $(".github").href;
github.textContent = "GitHub ↗";
chapters.append(github);
function toggleMenu(open) {
  chapters.hidden = !open;
  menu.setAttribute("aria-expanded", open);
}
menu.addEventListener("click", () => toggleMenu(chapters.hidden));
document.addEventListener("click", event => {
  if (!menu.contains(event.target)) toggleMenu(false);
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !chapters.hidden) {
    toggleMenu(false);
    menu.focus();
  }
});
const bar = $("#progress");
let active;
function updateScroll() {
  const root = document.documentElement;
  const end = root.scrollHeight - innerHeight;
  const atBottom = scrollY >= end - 4;
  bar.style.width = Math.min(100, 100 * scrollY / Math.max(end, 1)) + "%";
  const section = atBottom ? sections.at(-1) :
    sections.filter(el => el.getBoundingClientRect().top < 160).at(-1);
  if (active !== section) {
    active = section;
    links.forEach(link => {
      const selected = link.hash === "#" + section?.id;
      link.classList.toggle("active", selected);
      if (selected) link.setAttribute("aria-current", "location");
      else link.removeAttribute("aria-current");
    });
  }
  const exact = document.getElementById(location.hash.slice(1));
  const keep = exact && exact.getBoundingClientRect().top >= 55 &&
    exact.getBoundingClientRect().top < innerHeight;
  target.hash = keep ? location.hash : (section?.id || "");
  language.href = target.href;
}
window.addEventListener("scroll", updateScroll, {passive: true});
window.addEventListener("resize", updateScroll);
window.addEventListener("load", updateScroll);
window.addEventListener("hashchange", updateScroll);
updateScroll();

// One set of sample data drives the map, scrubber and corresponding query.
const observations = t(
  ["Keys by the front door", "Keys in the hallway", "Keys on the coffee table"],
  ["钥匙在玄关", "钥匙在过道", "钥匙在客厅茶几上"]
);
const times = [20, 40, 50];
const play = $("#play");
const picks = all("[data-index]");
let timer = null;
let current = 2;
function select(index) {
  current = index;
  picks.forEach(button => button.setAttribute("aria-pressed", Number(button.dataset.index) === index));
  const flag = index === 2 ? t("Current","当前") : t("History","历史");
  $("#returned").textContent = observations[index];
  $("#flag").textContent = flag;
  $(".demo output").textContent = flag + " · " + observations[index];
  const time = times[index];
  $("#statement").textContent = 'db.search(fact="keys.location", since=' + time +
    ', until=' + time + ', history=True, reinforce=False)';
}
function stop() {
  clearInterval(timer);
  timer = null;
  play.setAttribute("aria-label", t("Play replay", "播放回放"));
  play.querySelector("path").setAttribute("d","M4 2 14 8 4 14Z");
}
play.addEventListener("click",()=>{
  if (timer) return stop();
  if (current === 2) select(0);
  play.setAttribute("aria-label", t("Pause replay", "暂停回放"));
  play.querySelector("path").setAttribute("d","M3 2H7V14H3ZM9 2H13V14H9Z");
  timer = setInterval(()=>{
    select(current + 1);
    if (current === 2) stop();
  },1450);
});
picks.forEach(button => button.addEventListener("click",()=>{
  stop();
  select(Number(button.dataset.index));
}));
select(2);

// Mirrors Policy.strength with confidence=1 and zero hits.
function renderDecay() {
  const age = Number($("#age").value);
  const importance = Number($("#importance").value);
  const base = 0.10 + .55 * importance + .20;
  const strength = d => base * Math.pow(2, -d / 30);
  const expires = 30 * Math.log2(base / .02);
  const x = d => 5 + 510 * d / 180;
  const y = d => 106 - strength(d) * 100;
  const line = Array.from({length:181}, (_,d) => (d ? "L" : "M") + x(d) + " " + y(d)).join(" ");
  $("#curve").setAttribute("d", line);
  $("#area").setAttribute("d", line + "L515 106H5Z");
  $("#guide").setAttribute("d", "M" + x(age) + " 6V106");
  $("#sample").setAttribute("cx",x(age));
  $("#sample").setAttribute("cy",y(age));
  $("#days").value = age;
  $("#imp").value = importance.toFixed(2);
  $("#strength").value = strength(age).toFixed(3);
  const days = expires.toFixed(1);
  $("#expiry").textContent = age >= expires ?
    t("Hidden since day " + days + ".", "已于第 " + days + " 天到期，查询不再返回。") :
    t("Visible now. Expires after " + days + " days without another hit.",
      "当前可查。若不再命中，将在第 " + days + " 天到期。");
}
all(".decay input").forEach(input => input.addEventListener("input",renderDecay));
renderDecay();
function highlight(code, source) {
  const parts = /("[^"\n]*")|(#[^\n]*)|(\b(?:def|with|from|import|as|except|try|return|if|else|for|True|False|None|in)\b)|(\b\d+(?:\.\d+)?\b)/g;
  let pos = 0;
  code.replaceChildren();
  for (const m of source.matchAll(parts)) {
    const span = document.createElement("span");
    span.className = m[1] ? "str" : m[2] ? "comment" : m[3] ? "kw" : "num";
    span.textContent = m[0];
    code.append(source.slice(pos, m.index), span);
    pos = m.index + m[0].length;
  }
  code.append(source.slice(pos));
}

all("pre").forEach(pre => {
  const source = pre.textContent;
  const box = document.createElement("div");
  const head = document.createElement("div");
  const copy = document.createElement("button");
  const python = pre.querySelector(".python");
  box.className = "snippet";
  head.className = "bar";
  head.textContent = python ? "Python" : t("Terminal","终端");
  copy.textContent = t("Copy","复制代码");
  copy.addEventListener("click",async () => {
    try {
      await navigator.clipboard.writeText(source);
      copy.textContent = t("Copied","已复制");
    } catch {
      window.getSelection().selectAllChildren(pre);
      copy.textContent = t("Selected · copy manually","已选中，请手动复制");
    }
    setTimeout(() => copy.textContent = t("Copy","复制代码"),2000);
  });
  head.append(copy);
  pre.before(box);
  box.append(head,pre);
  if (python) highlight(python,source);
});

// Build the search index from the selected language. Nothing leaves the browser.
const finder = $("#finder"), input = $("#query"), results = $("#results");
const entries = headings.map(el => {
  const section = el.closest("section");
  const name = section.querySelector("h2").textContent;
  let title = name, body = "";
  if (el.matches("details")) {
    title = el.querySelector("summary").textContent;
    body = el.querySelector("p").textContent;
  } else if (el.matches("dt")) {
    title = el.textContent;
    body = el.nextElementSibling.textContent;
  } else {
    const start = el.matches("section") ? el.querySelector("h2") : el;
    title = start.textContent;
    for(let node=start.nextElementSibling; node && !node.matches("h3,dt,dl,details"); node=node.nextElementSibling) {
      body += node.textContent + " ";
    }
  }
  return {id:el.id, title, name, body:body.replace(/\s+/g, " ").trim()};
});
function filter() {
  const q = input.value.trim().toLowerCase();
  const ranked = entries.map(e=>({...e,rank:e.title.toLowerCase().includes(q)?2:
    e.body.toLowerCase().includes(q)?1:0})).filter(e=>e.rank).sort((a,b)=>b.rank-a.rank);
  results.replaceChildren();
  for (const {id,title,name,body} of ranked) {
    const a=document.createElement("a");
    const note=document.createElement("small");
    const pos=Math.max(0,body.toLowerCase().indexOf(q)-22);
    note.textContent = name===title ? body.slice(0,80) :
      name + "  /  " + (pos ? "…" : "") + body.slice(pos,pos+65);
    a.textContent=title;
    a.append(note);
    a.href="#"+id;
    a.addEventListener("click",()=>{
      finder.close();
      const el=document.getElementById(id);
      if(el.matches("details")) el.open=true;
    });
    results.append(a);
  }
  if(!ranked.length) results.textContent=t("No results. Try “vector” or “policy”.","没有结果，试试“向量”或“策略”。");
}
function openSearch(){
  input.value="";
  filter();
  finder.showModal();
  input.focus();
  results.scrollTop=0;
}
if (!/Mac|iPhone|iPad/.test(navigator.platform)) $("kbd").textContent="Ctrl K";
$("#search").addEventListener("click",openSearch);
input.addEventListener("input",filter);
finder.addEventListener("click",e=>{
  const rect=finder.getBoundingClientRect();
  if (e.clientX<rect.left || e.clientX>rect.right || e.clientY<rect.top || e.clientY>rect.bottom) finder.close();
});
document.addEventListener("keydown",e=>{
  if (e.isComposing) return;
  if ((e.metaKey||e.ctrlKey) && e.key.toLowerCase()==="k") {
    e.preventDefault();
    if(finder.open) finder.close(); else openSearch();
  } else if(finder.open && e.key==="Enter" && document.activeElement===input){
    e.preventDefault();
    results.querySelector("a")?.click();
  } else if(finder.open && ["ArrowDown","ArrowUp"].includes(e.key)){
    e.preventDefault();
    const options=[input,...results.querySelectorAll("a")];
    const i=options.indexOf(document.activeElement);
    options[(i+(e.key==="ArrowDown"?1:-1)+options.length)%options.length].focus();
  }
});

// Same-time, independent observations. The public SDK example starts at these weights.
function renderVerdict() {
  const scores = ["cam", "mic"].map((id, i) => {
    const trust = Number($("#"+id+"Trust").value) / 100;
    const score = [0.90, 0.85][i] * trust;
    $("#"+id+"Weight").value = trust.toFixed(2);
    $("#"+id+"Score").value = score.toFixed(3);
    $("#"+id+"Bar").style.width = (score * 100) + "%";
    return score;
  });
  const [camera, voice] = scores;
  const top = Math.max(camera, voice);
  const state = top < 0.6 ? "unknown" :
    top <= Math.min(camera, voice) + 0.1 ? "conflict" : "probable";
  $("#decision").textContent = state;
  $("#decision").dataset.state = state;
  $("#chosen").textContent = state === "unknown" ? t("Insufficient evidence", "证据不足，位置未知") :
    state === "conflict" ? t("Ask for another observation", "结论冲突，需要更多证据") :
    camera > voice ? t("Probably on the table", "最可能在茶几") : t("Probably in the drawer", "最可能在抽屉");
}
all(".verdict input").forEach(slider => slider.addEventListener("input", renderVerdict));
renderVerdict();

// Read only numeric fields and fixed status values. Never insert report HTML.
$("#reportData").addEventListener("input", event => {
  const raw = event.target.value.trim();
  const state = $("#reportStatus");
  const fields = [$("#writeMs"), $("#queryMs"), $("#sampleCount")];
  fields.forEach(field => { field.textContent = "—"; });
  state.dataset.ok = "";
  state.textContent = t("Awaiting report", "等待报告");
  if (!raw) return;
  try {
    const report = JSON.parse(raw);
    if (report.ok === false && typeof report.error === "string") {
      state.dataset.ok = "no";
      state.textContent = t("Run failed. Check the CLI error.", "运行失败，请检查命令行错误。");
      return;
    }
    const numbers = [report.write_p95_ms, report.search_p95_ms, report.observations];
    if (typeof report.ok !== "boolean" || !Array.isArray(report.over_budget) ||
        report.ok !== (report.over_budget.length === 0) ||
        !numbers.every(n => Number.isFinite(n) && n >= 0) ||
        !Number.isSafeInteger(report.observations) || !report.observations ||
        !["rust", "python"].includes(report.backend)) throw new Error();
    fields.forEach((field, i) => {
      field.textContent = i === 2 ? numbers[i].toLocaleString() : numbers[i].toFixed(3) + " ms";
    });
    state.dataset.ok = report.ok ? "yes" : "no";
    const verdict = report.ok ? t("Checks passed", "检查通过") : t("Budget exceeded", "超出预算");
    state.textContent = verdict + " · " + (report.backend === "rust" ? "Rust" : "Python");
  } catch {
    state.dataset.ok = "no";
    state.textContent = t("Paste one complete acceptance report.", "请粘贴一份完整的验收报告。");
  }
});

// The same two-source rule as the episode example, without a database or network.
const episodeChoices = all(".episode-options button");
const episodeAnswer = $("#episode-answer");
const episodeLabels = [
  t("Table · Both sources agree", "桌上 · 两个来源一致"),
  t("Unknown · Conflicting reports withdraw the summary", "未知 · 线索冲突，撤回旧归纳"),
  t("Unknown · One more source needed", "未知 · 还需要一个独立来源"),
];
episodeChoices.forEach((button, index) => {
  button.addEventListener("click", () => {
    episodeChoices.forEach(choice => choice.setAttribute("aria-pressed", String(choice === button)));
    episodeAnswer.dataset.unknown = String(index !== 0);
    episodeAnswer.textContent = episodeLabels[index];
  });
});
