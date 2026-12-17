// These three observations mirror the demonstration in examples/home_robot.py.
const events = [
  [111, 158, "钥匙在玄关"],
  [206, 210, "钥匙在过道"],
  [323, 184, "钥匙在客厅茶几上"],
];
const times = document.querySelectorAll(".timeline button");
const marker = document.querySelector(".marker");
times.forEach((button, i) => {
  button.addEventListener("click", () => {
    const [x, y, text] = events[i];
    marker.style.left = (100 * x) / 560 + "%";
    marker.style.top = (100 * y) / 326 + "%";
    times.forEach((el) => el.setAttribute("aria-pressed", el === button));
    document.querySelector("#state").textContent = i === 2 ? "当前" : "历史";
    document.querySelector("#observation").textContent = text;
  });
});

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

document.querySelectorAll("pre").forEach((pre) => {
  const source = pre.textContent;
  const box = document.createElement("div");
  box.className = "snippet";
  const copy = document.createElement("button");
  copy.textContent = "复制代码";
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(source);
      copy.textContent = "已复制";
    } catch {
      window.getSelection().selectAllChildren(pre);
      copy.textContent = "已选中，请手动复制";
    }
    setTimeout(() => (copy.textContent = "复制代码"), 2000);
  });
  pre.before(box);
  box.append(pre, copy);
  const python = pre.querySelector(".python");
  if (python) highlight(python, source);
});

const links = [...document.querySelectorAll("aside a")];
function updateNav() {
  const active = links.filter((a) => document.querySelector(a.hash).getBoundingClientRect().top <= 150).pop();
  links.forEach((a) => a.classList.toggle("active", a === (active || links[0])));
}
window.addEventListener("scroll", updateNav, {passive: true});
updateNav();
