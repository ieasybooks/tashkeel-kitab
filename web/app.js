// UI controls only — zero diacritization logic in JavaScript.
const DIAC_RE = /[\u064B-\u0652\u0670]/g;
const countMarks = (s) => (s.match(DIAC_RE) || []).length;

// Hero specimen
const heroProof = document.getElementById("hero-proof");
const heroDomBadge = document.getElementById("hero-dom-badge");
const syncHeroBadge = () => {
  const n = countMarks(heroProof.value);
  heroDomBadge.textContent = `${n} marks in DOM`;
};
heroProof.addEventListener("input", syncHeroBadge);
syncHeroBadge();

document.querySelectorAll("[data-hero-font]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("[data-hero-font]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    heroProof.classList.toggle("plain", btn.dataset.heroFont === "plain");
  });
});

document.querySelectorAll("[data-hero-pal]").forEach((dot) => {
  dot.addEventListener("click", () => {
    document.querySelectorAll("[data-hero-pal]").forEach((d) => d.classList.remove("active"));
    dot.classList.add("active");
    heroProof.classList.remove("pal-blue", "pal-ink", "pal-amber", "pal-emerald");
    heroProof.classList.add(dot.dataset.heroPal);
  });
});

// Context-flip specimens
document.querySelectorAll("[data-flip-target]").forEach((group) => {
  const target = document.getElementById(group.dataset.flipTarget);
  group.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      group.querySelectorAll(".chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      target.textContent = chip.dataset.val;
      if (chip.dataset.ss01 !== undefined) {
        target.classList.toggle("nocase", chip.dataset.ss01 === "1");
      }
    });
  });
});

// Playground & scenes
const playground = document.getElementById("playground");
const pgText = document.getElementById("pg-textarea");
const cmpAuto = document.getElementById("cmp-auto");
const cmpPlain = document.getElementById("cmp-plain");
const bookBody = document.getElementById("book-body");
const chatB1 = document.getElementById("chat-b1");
const chatB2 = document.getElementById("chat-b2");
const socialBody = document.getElementById("social-body");

const setBubble = (el, text, timeStr) => {
  el.textContent = "";
  el.appendChild(document.createTextNode(text));
  const t = document.createElement("span");
  t.className = "time";
  t.textContent = timeStr;
  el.appendChild(t);
};

const syncPlayground = (val) => {
  if (pgText.value !== val) pgText.value = val;
  if (cmpAuto.value !== val) cmpAuto.value = val;
  if (cmpPlain.value !== val) cmpPlain.value = val;
  bookBody.textContent = val;
  socialBody.textContent = val;
  const lines = val.split("\n").map((l) => l.trim()).filter(Boolean);
  setBubble(chatB1, lines[0] || "السلام عليكم ورحمة الله", "14:21");
  setBubble(chatB2, lines.slice(1).join("\n") || "الحمد لله رب العالمين", "14:22");
};

[pgText, cmpAuto, cmpPlain].forEach((el) => {
  el.addEventListener("input", () => syncPlayground(el.value));
});
syncPlayground(pgText.value);

// Synchronized diff-style scrolling between side-by-side comparison panes
let scrollDriver = null;
let scrollResetRaf = 0;
function syncCompareScroll(from, to) {
  if (scrollDriver && scrollDriver !== from) return;
  scrollDriver = from;
  const maxFrom = from.scrollHeight - from.clientHeight;
  const maxTo = to.scrollHeight - to.clientHeight;
  to.scrollTop = maxFrom > 0 && maxTo > 0 ? (from.scrollTop / maxFrom) * maxTo : from.scrollTop;
  cancelAnimationFrame(scrollResetRaf);
  scrollResetRaf = requestAnimationFrame(() => {
    scrollResetRaf = requestAnimationFrame(() => {
      scrollDriver = null;
    });
  });
}
for (const [from, to] of [[cmpAuto, cmpPlain], [cmpPlain, cmpAuto]]) {
  from.addEventListener("wheel", () => { scrollDriver = from; }, { passive: true });
  from.addEventListener("touchstart", () => { scrollDriver = from; }, { passive: true });
  from.addEventListener("pointerdown", () => { scrollDriver = from; }, { passive: true });
  from.addEventListener("scroll", () => syncCompareScroll(from, to), { passive: true });
}

const scenes = ["editor", "compare", "book", "chat", "social"];
document.querySelectorAll("[data-scene]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("[data-scene]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    scenes.forEach((s) => {
      document.getElementById("scene-" + s).classList.toggle("hidden", s !== btn.dataset.scene);
    });
  });
});

const tkNodes = document.querySelectorAll("#playground .tk-font");
const surfaceNodes = document.querySelectorAll("#playground .scene-wrap");

document.querySelectorAll("[data-mode]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("[data-mode]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    tkNodes.forEach((n) => {
      n.classList.remove("mode-full", "mode-nocase", "mode-raw");
      n.classList.add(btn.dataset.mode);
    });
  });
});

document.querySelectorAll("[data-pal]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("[data-pal]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const isDark = btn.dataset.pal === "pal-dark";
    tkNodes.forEach((n) => {
      n.classList.remove("pal-blue", "pal-ink", "pal-dark", "pal-amber", "pal-emerald");
      n.classList.add(btn.dataset.pal);
    });
    surfaceNodes.forEach((s) => s.classList.toggle("dark-surface", isDark));
  });
});

document.getElementById("pg-size").addEventListener("input", (e) => {
  playground.dataset.sz = e.target.value;
});

document.querySelectorAll("[data-sample]").forEach((btn) => {
  btn.addEventListener("click", () => syncPlayground(btn.dataset.sample));
});

// Copy & paste proof
const cpSource = document.getElementById("cp-source");
const cpBtn = document.getElementById("cp-btn");
const cpBtnLabel = cpBtn.querySelector("span");
const pasteTarget = document.getElementById("paste-target");
const pasteReport = document.getElementById("paste-report");
const pasteBadge = document.getElementById("paste-badge");

cpBtn.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(cpSource.textContent.trim());
    cpBtnLabel.textContent = "تم النسخ";
    setTimeout(() => { cpBtnLabel.textContent = "نسخ"; }, 1600);
  } catch {
    const range = document.createRange();
    range.selectNodeContents(cpSource);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }
});

pasteTarget.addEventListener("input", () => {
  const txt = pasteTarget.value;
  if (!txt) {
    pasteReport.textContent = "بانتظار اللصق";
    pasteBadge.textContent = "";
    return;
  }
  const m = countMarks(txt);
  pasteBadge.textContent = `${m} marks / ${txt.length} chars`;
  pasteReport.textContent = m === 0
    ? "صفر حركات في النص الملصوق — التشكيل في طبقة الخط فقط"
    : `يحتوي النص على ${m} حركة مكتوبة يدويًا`;
});

// Copy CSS
const copyCssBtn = document.getElementById("copy-css");
const copyCssLabel = copyCssBtn.querySelector("span");
copyCssBtn.addEventListener("click", async () => {
  await navigator.clipboard.writeText(document.getElementById("css-snippet").textContent);
  copyCssLabel.textContent = "تم النسخ";
  setTimeout(() => { copyCssLabel.textContent = "نسخ"; }, 1600);
});
