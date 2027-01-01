"use strict";
/* ---------- 界面文字：全部在语言资源里（winclean/i18n/*.json），启动时由后台写进 lang.js ---------- */
const LANG = window.LANG || "zh", I18N = window.I18N || {}, LOCALE = LANG === "zh" ? "zh-CN" : "en-US";
function T(k, ...a) {
  const s = I18N[k] ?? k;
  return a.length ? s.replace(/\{\{|\}\}|\{(\d+)\}/g, (m, i) => m === "{{" ? "{" : m === "}}" ? "}" : String(a[+i] ?? "")) : s;
}
document.documentElement.lang = LOCALE;
document.querySelectorAll("[data-t]").forEach(e => { e.textContent = T(e.dataset.t); });
document.title = T("html.title");
document.documentElement.style.setProperty("--t-keep", JSON.stringify(T("css.keep")));
document.documentElement.style.setProperty("--t-del", JSON.stringify(T("css.del")));
/* ---------- 与 Python 通信 ---------- */
async function api(name, ...args) {
  if (window.pywebview && window.pywebview.api) return window.pywebview.api[name](...args);
  const r = await fetch("/api/" + name, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(args)});
  const j = await r.json();
  if (j && j.__error) throw new Error(j.__error);
  return j;
}
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
function toast(msg, ms = 2800) { const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), ms); }
function confirmBox(title, html, yes = T("web.1"), opts = {}) {
  return new Promise(res => {
    $("#mTitle").textContent = title; $("#mBody").innerHTML = html; $("#mYes").textContent = yes;
    $("#mNo").style.display = opts.noCancel ? "none" : "";
    $("#modal").classList.remove("hidden");
    const done = v => { $("#modal").classList.add("hidden"); res(v); };
    $("#mYes").onclick = () => done(true); $("#mNo").onclick = () => done(false);
  });
}
/* 底部状态条：所有耗时操作都在这里显示进度（百分比、正在做哪一步、正在处理哪一项、已用时间） */
const _mc = document.createElement("canvas").getContext("2d");
function fitMiddle(el, text) {
  /* 太长的路径在中间省略：C:\Users\…\最后的文件名，开头结尾都看得到 */
  const w = el.clientWidth;
  if (!text || !w) { el.textContent = text || ""; return; }
  _mc.font = getComputedStyle(el).font;
  if (_mc.measureText(text).width <= w) { el.textContent = text; return; }
  let lo = 0, hi = text.length;
  while (lo < hi) {
    const k = Math.ceil((lo + hi) / 2), h = Math.ceil(k * 0.4), t = k - h;
    const s = text.slice(0, h) + "…" + text.slice(text.length - t);
    if (_mc.measureText(s).width <= w) lo = k; else hi = k - 1;
  }
  const h = Math.ceil(lo * 0.4);
  el.textContent = text.slice(0, h) + "…" + text.slice(text.length - (lo - h));
}
const fmtSec = s => s < 60 ? T("web.2", s) : T("web.3", Math.floor(s / 60), s % 60);
function statusIdle(msg) {
  $("#status").classList.remove("on");
  $("#stTitle").textContent = T("web.4"); $("#stStep").textContent = ""; $("#stDetail").textContent = msg || "";
  $("#stTime").textContent = ""; $("#stDetail").title = ""; $("#busyStop").style.visibility = "";
}
async function busy(text, fn, opt = {}) {
  /* opt.partial：按停止后照样把（已经找到的）结果交给调用方；否则停止就当没做，不刷新页面 */
  let shown = 0;
  const title = text.replace(/[…\.]+$/, "");
  const pre = T("web.prefix"), what = pre && title.startsWith(pre) ? title.slice(pre.length) : title;
  $("#status").classList.add("on"); $("#busy").classList.remove("hidden");
  $("#stTitle").textContent = title; $("#stTitle").title = title; $("#stStep").textContent = T("web.5"); $("#stDetail").textContent = "";
  $("#stBar").style.width = "0"; $("#stPct").textContent = "0%"; $("#stTime").textContent = T("web.6");
  $("#busyStop").style.visibility = "hidden";
  try { await api("progress_reset", text); } catch (e) {}
  const t0 = Date.now();
  const tick = async () => {
    $("#stTime").textContent = fmtSec(Math.floor((Date.now() - t0) / 1000));
    try {
      const p = await api("progress");
      shown = Math.max(shown, p.pct || 0);
      $("#stBar").style.width = shown + "%"; $("#stPct").textContent = shown + "%";
      if (p.text) { $("#stStep").textContent = p.stopping ? T("web.7") : p.text; $("#stStep").title = p.text; }
      $("#busyStop").style.visibility = p.stoppable ? "visible" : "hidden";
      fitMiddle($("#stDetail"), p.detail || ""); $("#stDetail").title = p.detail || "";
    } catch (e) {}
  };
  const timer = setInterval(tick, 300);
  try {
    const r = await fn();
    clearInterval(timer);
    if (r && r.stopped) {
      statusIdle(T("web.8", what, fmtSec(Math.round((Date.now() - t0) / 1000))));
      if (opt.partial) { toast(T("web.9")); return r; }
      toast(T("web.10")); const e = new Error(T("web.10")); e.stopped = true; throw e;
    }
    $("#stBar").style.width = "100%"; $("#stPct").textContent = "100%";
    await new Promise(ok => setTimeout(ok, 300));
    statusIdle(T("web.11", what, fmtSec(Math.round((Date.now() - t0) / 1000))));
    return r;
  }
  catch (e) { if (e.stopped) throw e; statusIdle(T("web.12", what)); toast(T("web.13") + e.message, 5000); throw e; }
  finally { clearInterval(timer); $("#busy").classList.add("hidden"); }
}
statusIdle("");
$("#busyStop").onclick = () => { $("#stStep").textContent = T("web.7"); api("stop"); };
/* 扫描时页面上盖了一层防误点的遮罩，但滚轮照样能翻页（边扫边出的结果要能往下看） */
$("#busy").addEventListener("wheel", e => { $("#main").scrollTop += e.deltaY; }, { passive: true });
/* 停止后调用方不再往下走：这不是错误，不用在控制台报 */
window.addEventListener("unhandledrejection", e => { if (e.reason && e.reason.stopped) e.preventDefault(); });

/* ---------- 图标（自绘线条） ---------- */
const IC = {
  home: '<path d="M12 3 20 6v6c0 5-3.5 8.5-8 10-4.5-1.5-8-5-8-10V6z"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
  net: '<path d="M2 9a15 15 0 0 1 20 0"/><path d="M5.5 12.5a10 10 0 0 1 13 0"/><path d="M9 16a5 5 0 0 1 6 0"/><circle cx="12" cy="19.5" r="1"/>',
  junk: '<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/><path d="M10 11v6M14 11v6"/>',
  reg: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M8 4v16"/>',
  boot: '<path d="M12 2v10"/><path d="M5.6 6.6a9 9 0 1 0 12.8 0"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.6 3.8 5.6 3.8 9s-1.3 6.4-3.8 9c-2.5-2.6-3.8-5.6-3.8-9S9.5 5.6 12 3z"/>',
  folder: '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h8.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5z"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/><path d="M4 20 20 4"/>',
  disk: '<path d="M21 12a9 9 0 1 1-9-9v9z"/><path d="M15 3.5A9 9 0 0 1 20.5 9H15z"/>',
  menu: '<path d="M4 3l6 16 2.5-6.5L19 10z"/><path d="M14 15h7M14 19h7"/>',
  dup: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
  img: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 17-5-5-9 8"/>',
  shred: '<path d="M6 3h9l4 4v6"/><path d="M5 13h14"/><path d="M7 16v5M10 16v3M13 16v5M16 16v3"/>',
  backup: '<path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 4v5h5"/><path d="M12 8v4l3 2"/>',
  about: '<path d="M12 21s-7-4.5-7-11a7 7 0 0 1 14 0c0 6.5-7 11-7 11z"/><path d="M9.5 10.5 11 12l3.5-3.5"/>',
  fixs: '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.2L3.5 17.3a1.8 1.8 0 0 0 2.6 2.6l5.8-5.8a4 4 0 0 0 5.2-5.4l-2.6 2.6-2.4-.6-.6-2.4z"/>',
  moon: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M9 20h6M12 16v4"/><path d="M14 7.5a3 3 0 1 0 2.5 4.6A3.5 3.5 0 0 1 14 7.5z"/>',
  screens: '<rect x="2.5" y="5" width="12" height="9" rx="1.5"/><rect x="11" y="9" width="10.5" height="8" rx="1.5"/><path d="M6 18h5"/>',
  speaker: '<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z"/><path d="M15.5 9a4 4 0 0 1 0 6M18 6.5a7.5 7.5 0 0 1 0 11"/>',
  cam: '<rect x="3" y="7" width="13" height="10" rx="2"/><path d="m16 11 5-3v8l-5-3"/><circle cx="9.5" cy="12" r="2"/>',
  printer: '<path d="M7 9V3.5h10V9"/><rect x="3.5" y="9" width="17" height="7.5" rx="2"/><path d="M7 14h10v6.5H7z"/>',
  fdoc: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4M9 12h6M9 16h6"/>',
  fvid: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m10 9 5 3-5 3z"/>',
  fmus: '<path d="M9 18V6l11-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="17.5" cy="16" r="2.5"/>',
  fzip: '<path d="M6 3h12v18H6z"/><path d="M12 3v2m0 2v2m0 2v2"/><rect x="10.5" y="13" width="3" height="4" rx=".8"/>',
  fexe: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 8h18M7 12l3 2-3 2M12 16h4"/>',
  fany: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/>',
  wifi: '<path d="M2 8.5a15 15 0 0 1 20 0M5 12a10 10 0 0 1 14 0M8.5 15.5a5 5 0 0 1 7 0"/><circle cx="12" cy="19" r="1.2"/>',
  kbd: '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/>',
  share: '<circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="18" cy="18" r="2.5"/><path d="M8.2 10.8l7.6-3.6M8.2 13.2l7.6 3.6"/>',
  bt: '<path d="M7 7l10 10-5 4V3l5 4L7 17"/>',
  usb: '<rect x="8" y="2" width="8" height="7" rx="1"/><path d="M6 9h12v9a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4z"/><path d="M10 5h.01M14 5h.01"/>',
  lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  chip: '<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
  gauge: '<path d="M12 14l4-4"/><path d="M3.3 19a10 10 0 1 1 17.4 0"/>',
  chat: '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>',
  desk: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  undo: '<path d="M3 7v6h6"/><path d="M3 13a9 9 0 1 0 3-7.7L3 8"/>',
  truck: '<path d="M3 7h11v9H3zM14 10h4l3 3v3h-7"/><circle cx="7" cy="17.5" r="1.8"/><circle cx="17" cy="17.5" r="1.8"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
  aid: '<rect x="3.5" y="6.5" width="17" height="13" rx="2.5"/><path d="M9 6.5V4.8A1.3 1.3 0 0 1 10.3 3.5h3.4A1.3 1.3 0 0 1 15 4.8v1.7M12 10v6M9 13h6"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7"/>',
  trash: '<path d="M4 7h16"/><path d="M9 7V4.5h6V7"/><path d="M6 7l1 13h10l1-13"/><path d="M10 11v5M14 11v5"/>',
  box: '<path d="M3 7.5 12 3l9 4.5v9L12 21l-9-4.5z"/><path d="M3 7.5 12 12l9-4.5M12 12v9"/><path d="m7.5 5.2 9 4.6"/>',
  speed: '<path d="M4.5 18a9 9 0 1 1 15 0"/><path d="m12 13 4-5"/><circle cx="12" cy="13.5" r="1.3"/>',
  slim: '<rect x="3" y="13" width="18" height="7" rx="2"/><circle cx="7" cy="16.5" r="1"/><path d="M12 3v7"/><path d="m8.5 7 3.5 3.5L15.5 7"/>',
  bell: '<path d="M6 16V11a6 6 0 0 1 9.5-4.9"/><path d="M18 10.5V16l1.5 2H4.5L6 16"/><path d="M10 21h4"/><path d="M3 3l18 18"/>',
  wrench: '<path d="M3 21l8.5-8.5"/><path d="M14.5 3.5a4.5 4.5 0 0 0-1.6 6.1l-1.4 1.4 1.5 1.5 1.4-1.4a4.5 4.5 0 0 0 6.1-1.6l-2.7.3-1.7-1.7.3-2.7z"/><path d="M4 4l4 4M4 8l4-4"/>',
  ok: '<path d="M12 3 20 6v6c0 5-3.5 8.5-8 10-4.5-1.5-8-5-8-10V6z"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
};
const svg = (k, cls = "") => `<svg viewBox="0 0 24 24" class="${cls}">${IC[k]}</svg>`;
/* “打开所在文件夹”小按钮：凡是列出文件/文件夹的地方都有。inside=true 时直接打开这个文件夹（垃圾清理的目录）。只看不改。 */
const rv = (path, inside) => path ? `<button type="button" class="rv" data-rv="${esc(path)}" ${inside ? 'data-in="1"' : ""} title="${inside ? T("web.14") : T("web.15")}">${svg("folder")}</button>` : "";
document.addEventListener("click", async e => {
  const b = e.target.closest && e.target.closest("[data-rv]");
  if (!b) return;
  e.preventDefault(); e.stopPropagation();  // 不触发所在行的勾选、展开、切换删除
  try { const r = await api("reveal", b.dataset.rv, !!b.dataset.in); if (!r.ok) toast(r.msg, 9000); }
  catch (err) { toast(T("web.16") + err.message); }
}, true);
/* 功能按大类放：左边只列大类，点进去是这一类的工具卡片。同一个工具在“遇到问题”里也能按症状找到。 */
const VIEWS_CAT = {};
const TOOLS = {
  pcfix: [T("web.17"), T("web.18"), "aid", "#f97316,#dc2626"],
  kbfix: [T("web.19"), T("web.20"), "kbd", "#8b5cf6,#6366f1"],
  lanfix: [T("web.21"), T("web.22"), "share", "#0ea5e9,#0d9488"],
  btfix: [T("web.23"), T("web.24"), "bt", "#3b82f6,#1d4ed8"],
  usbfix: [T("web.25"), T("web.26"), "usb", "#64748b,#334155"],
  datasafe: [T("web.27"), T("web.28"), "lock", "#0284c7,#4338ca"],
  undelete: [T("web.29"), T("web.30"), "undo", "#10b981,#047857"],
  sysset: [T("web.31"), T("web.32"), "gear", "#475569,#0f172a"],
  pcinfo: [T("web.33"), T("web.34"), "chip", "#0891b2,#155e75"],
  slowpc: [T("web.35"), T("web.36"), "gauge", "#ef4444,#b91c1c"],
  imclean: [T("web.37"), T("web.38"), "chat", "#22c55e,#15803d"],
  desktop: [T("web.39"), T("web.40"), "desk", "#f59e0b,#d97706"],
  speedtest: [T("web.41"), T("web.42"), "gauge", "#06b6d4,#0e7490"],
  shuttimer: [T("web.43"), T("web.44"), "clock", "#6366f1,#4338ca"],
  popup: [T("web.45"), T("web.46"), "bell", "#f43f5e,#be123c"],
  wifi: [T("web.47"), T("web.48"), "wifi", "#06b6d4,#2563eb"],
  network: [T("web.49"), T("web.50"), "net", "#0ea5e9,#2563eb"],
  cmove: [T("web.51"), T("web.52"), "truck", "#0ea5e9,#0f766e"],
  junk: [T("web.53"), T("web.54"), "junk", "#22c55e,#16a34a"],
  slim: [T("web.55"), T("web.56"), "slim", "#84cc16,#4d7c0f"],
  aislim: [T("web.ai.name"), T("web.ai.desc"), "slim", "#6366f1,#0891b2"],
  uninst: [T("web.57"), T("web.58"), "trash", "#a855f7,#7e22ce"],
  leftovers: [T("web.59"), T("web.60"), "box", "#8b5cf6,#6d28d9"],
  startup: [T("web.61"), T("web.62"), "boot", "#f59e0b,#ea580c"],
  bootspeed: [T("web.63"), T("web.64"), "speed", "#fb923c,#dc2626"],
  proccheck: [T("web.pc.name"), T("web.pc.desc"), "search", "#0891b2,#1d4ed8"],
  services: [T("web.65"), T("web.66"), "gear", "#64748b,#334155"],
  registry: [T("web.67"), T("web.68"), "reg", "#8b5cf6,#6d28d9"],
  sysrepair: [T("web.69"), T("web.70"), "fixs", "#ef4444,#b91c1c"],
  fixtools: [T("web.71"), T("web.72"), "wrench", "#0ea5e9,#0369a1"],
  contextmenu: [T("web.73"), T("web.74"), "menu", "#14b8a6,#0f766e"],
  tweaks: [T("web.75"), T("web.76"), "bell", "#f43f5e,#be123c"],
  browser: [T("web.77"), T("web.78"), "globe", "#10b981,#047857"],
  privacy: [T("web.79"), T("web.80"), "eye", "#64748b,#334155"],
  sound: [T("web.81"), T("web.82"), "speaker", "#f97316,#c2410c"],
  camera: [T("web.83"), T("web.84"), "cam", "#06b6d4,#0e7490"],
  display: [T("web.85"), T("web.86"), "screens", "#6366f1,#4338ca"],
  printer: [T("web.87"), T("web.88"), "printer", "#0ea5e9,#0369a1"],
  power: [T("web.89"), T("web.90"), "moon", "#8b5cf6,#5b21b6"],
  disk: [T("web.91"), T("web.92"), "disk", "#3b82f6,#1d4ed8"],
  dupfile: [T("web.93"), T("web.94"), "dup", "#14b8a6,#0f766e"],
  dupimg: [T("web.95"), T("web.96"), "img", "#ec4899,#be185d"],
  shred: [T("web.97"), T("web.98"), "shred", "#64748b,#334155"],
  backup: [T("web.99"), T("web.100"), "backup", "#06b6d4,#0e7490"],
};
const CATS = [
  ["home", T("web.101"), "home", "", []],
  ["problems", T("web.102"), "aid", T("web.103"), []],
  ["search", T("web.104"), "search", "", []],
  ["c_clean", T("web.105"), "junk", T("web.106"),
    ["cmove", "slowpc", "junk", "imclean", "slim", "aislim", "uninst", "leftovers", "startup", "bootspeed", "services", "registry"]],
  ["c_net", T("web.107"), "net", T("web.108"), ["wifi", "network", "speedtest", "lanfix"]],
  ["c_media", T("web.109"), "speaker", T("web.110"), ["sound", "camera", "display"]],
  ["c_device", T("web.111"), "printer", T("web.112"), ["printer", "kbfix", "btfix", "usbfix"]],
  ["c_fix", T("web.69"), "fixs", T("web.113"), ["proccheck", "pcfix", "sysset", "sysrepair", "fixtools", "contextmenu"]],
  ["c_quiet", T("web.114"), "bell", T("web.115"), ["tweaks", "popup", "browser", "privacy"]],
  ["c_file", T("web.116"), "disk", T("web.117"), ["undelete", "disk", "desktop", "dupfile", "dupimg", "shred", "datasafe"]],
  ["c_power", T("web.118"), "moon", T("web.119"), ["power", "shuttimer", "pcinfo"]],
  ["backup", T("web.99"), "backup", "", []],
  ["settings", T("web.set.title"), "gear", "", []],
];
const catOf = p => (CATS.find(c => c[0] === p || c[4].includes(p)) || CATS[0]);
const state = {page: "home", info: {}, check: null, badges: {}};

function renderNav() {
  const cur = catOf(state.page)[0];
  $("#nav").innerHTML = CATS.map(c => {
    const n = c[4].reduce((a, t) => a + (state.badges[t] || 0), state.badges[c[0]] || 0);
    return (c[0] === "backup" ? '<div class="sep"></div>' : "") +
      `<a data-p="${c[0]}" class="${cur === c[0] ? "on" : ""}">${svg(c[2])}<span>${c[1]}</span>${n ? `<span class="dot">${n}</span>` : ""}</a>`;
  }).join("");
  document.querySelectorAll("#nav a").forEach(a => a.onclick = () => go(a.dataset.p));
}
const toolTile = t => { const x = TOOLS[t]; return `<div class="tile" data-go="${t}"><div class="ic" style="background:linear-gradient(135deg,${x[3]})">${svg(x[2])}</div>
  <b>${x[0]}${state.badges[t] ? `<span class="dot">${state.badges[t]}</span>` : ""}</b><span>${x[1]}</span></div>`; };
CATS.forEach(c => { if (c[4].length) VIEWS_CAT[c[0]] = c; });
function go(p) { const [base, focus] = String(p).split("#"); p = base; state.focus = focus || ""; state.page = p; renderNav(); $("#main").scrollTop = 0; (VIEWS[p] || (VIEWS_CAT[p] && catPage) || VIEWS.home)(p); }
const page = html => {
  const c = catOf(state.page);
  const crumb = c[4].includes(state.page) ? `<a class="crumb" data-crumb="${c[0]}">‹ ${c[1]}</a>` : "";
  $("#page").innerHTML = crumb + html;
  const b = $("[data-crumb]"); if (b) b.onclick = () => go(b.dataset.crumb);
  document.querySelectorAll("#page [data-url]").forEach(a => a.onclick = async () => {
    const r = await api("open_url", a.dataset.url);
    if (r && !r.ok) toast(r.msg);
  });
};
const emptyBox = t => `<div class="empty">${svg("ok")}${esc(t)}</div>`;
function riskTag(f) {
  if (f.risk === "high") return T("web.120");
  if (f.risk === "medium") return T("web.121");
  return T("web.122");
}

/* ---------- 通用：可勾选的问题列表 ---------- */
function findingList(key, items, opts = {}) {
  if (!items.length) return emptyBox(opts.empty || T("web.123"));
  const groups = {};
  items.forEach(f => (groups[f.category] = groups[f.category] || []).push(f));
  return `<div class="list">` + Object.entries(groups).map(([cat, fs]) => {
    const size = fs.reduce((a, f) => a + (f.size || 0), 0);
    const infoOnly = fs.every(f => f.extra && f.extra.fixable === false);   // 拂尘改不了、要用户自己处理的一组：不放勾选框
    return (infoOnly ? T("web.grp_info", esc(cat), fs.length) : T("web.124", esc(cat), fs.every(f => f.selected) ? "checked" : "", esc(cat), fs.length)) +
      fs.map(f => f.extra && f.extra.fixable === false ? T("web.125", esc(f.title), riskTag(f), f.detail ? `<div class="d">${esc(f.detail)}</div>` : "", f.reveal ? rv(f.reveal.path, f.reveal.inside) : "") :
        `<label class="item"><input type="checkbox" data-id="${f.id}" data-cat="${esc(cat)}" data-size="${f.size || 0}" ${f.selected ? "checked" : ""}>
        <div class="grow"><div class="t">${esc(f.title)}${riskTag(f)}</div>${f.detail ? `<div class="d">${esc(f.detail)}</div>` : ""}</div>
        ${f.reveal ? rv(f.reveal.path, f.reveal.inside) : ""}${f.size_text ? `<div class="r">${f.size_text}</div>` : ""}</label>`).join("");
  }).join("") + `</div>`;
}
function bindChecks(onChange) {
  document.querySelectorAll("[data-grp]").forEach(g => g.onchange = () => {
    document.querySelectorAll(`[data-cat="${CSS.escape(g.dataset.grp)}"]`).forEach(c => c.checked = g.checked); onChange();
  });
  document.querySelectorAll("[data-id]").forEach(c => c.onchange = onChange);
  onChange();
}
const checkedIds = () => [...document.querySelectorAll("[data-id]:checked")].map(c => +c.dataset.id);
const fmtSize = n => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : n < 1073741824 ? (n / 1048576).toFixed(1) + " MB" : (n / 1073741824).toFixed(2) + " GB";

/* ---------- 页面 ---------- */
const VIEWS = {};
function catPage(id) {
  const c = VIEWS_CAT[id];
  page(`<h1>${c[1]}</h1><p class="sub">${c[3]}</p><div class="tiles">${c[4].map(toolTile).join("")}</div>`);
  document.querySelectorAll("[data-go]").forEach(e => e.onclick = () => go(e.dataset.go));
}

VIEWS.home = function () {
  const c = state.check;
  const score = c ? c.score : null;
  const cls = c ? (score >= 80 ? "" : score >= 60 ? "bad" : "danger") : "";
  const R = 64, L = 2 * Math.PI * R, off = c ? L * (1 - score / 100) : L;
  page(`
  <div class="hero ${cls}">
    <div class="ring"><svg width="150" height="150"><circle cx="75" cy="75" r="${R}" stroke="rgba(255,255,255,.22)" stroke-width="12" fill="none"/>
      <circle id="arc" cx="75" cy="75" r="${R}" stroke="#fff" stroke-width="12" fill="none" stroke-linecap="round" stroke-dasharray="${L}" stroke-dashoffset="${L}" style="transition:stroke-dashoffset 1.1s ease"/></svg>
      <div class="v"><b>${c ? score : "?"}</b><span>${c ? T("web.126") : T("web.127")}</span></div></div>
    <div class="grow">
      <h2>${c ? (score >= 90 ? T("web.128") : c.grade) : T("web.129")}</h2>
      <p>${c ? T("web.133", c.seconds < 1 ? T("web.130") : c.seconds, c.items.filter(i => i.level !== "ok").length, c.connectivity.http ? T("web.131") : T("web.132")) :
        T("web.134")}</p>
      <div class="row"><button class="btn big" id="doCheck">${c ? T("web.135") : T("web.136")}</button>
      ${c && c.items.some(i => i.level !== "ok") ? T("web.137") : ""}</div>
    </div>
  </div>
  ${c ? T("web.141", c.items.length ? c.items.map(i => T("web.139", i.level, esc(i.text), i.deduct ? T("web.138", i.deduct) : "", i.key)).join("") : emptyBox(T("web.140"))) : ""}
  <div class="tiles">
    ${[["network", T("web.49"), T("web.142"), "net", "#0ea5e9,#2563eb"], ["junk", T("web.53"), T("web.143"), "junk", "#22c55e,#16a34a"],
       ["startup", T("web.61"), T("web.144"), "boot", "#f59e0b,#ea580c"], ["bootspeed", T("web.63"), T("web.145"), "speed", "#fb923c,#dc2626"],
       ["sysrepair", T("web.69"), T("web.146"), "fixs", "#ef4444,#b91c1c"], ["uninst", T("web.57"), T("web.147"), "trash", "#a855f7,#7e22ce"],
       ["registry", T("web.67"), T("web.148"), "reg", "#8b5cf6,#6d28d9"], ["disk", T("web.91"), T("web.149"), "disk", "#3b82f6,#1d4ed8"],
       ["dupfile", T("web.93"), T("web.150"), "dup", "#14b8a6,#0f766e"], ["dupimg", T("web.95"), T("web.151"), "img", "#ec4899,#be185d"],
       ["tweaks", T("web.75"), T("web.76"), "bell", "#f43f5e,#be123c"], ["fixtools", T("web.71"), T("web.152"), "wrench", "#0ea5e9,#0369a1"],
       ["browser", T("web.77"), T("web.153"), "globe", "#10b981,#047857"], ["slim", T("web.55"), T("web.154"), "slim", "#84cc16,#4d7c0f"],
       ["privacy", T("web.79"), T("web.155"), "eye", "#64748b,#334155"], ["backup", T("web.99"), T("web.156"), "backup", "#06b6d4,#0e7490"]]
      .map(t => `<div class="tile" data-go="${t[0]}"><div class="ic" style="background:linear-gradient(135deg,${t[4]})">${svg(t[3])}</div><b>${t[1]}</b><span>${t[2]}</span></div>`).join("")}
  </div>`);
  if (c) requestAnimationFrame(() => setTimeout(() => { const a = $("#arc"); if (a) a.style.strokeDashoffset = off; }, 30));
  document.querySelectorAll("[data-go]").forEach(e => e.onclick = () => go(e.dataset.go));
  $("#doCheck").onclick = async () => {
    state.check = await busy(T("web.157"), () => api("checkup"));
    const b = {};
    state.check.items.forEach(i => { if (i.level !== "ok") b[i.key] = (b[i.key] || 0) + 1; });
    state.badges = b; renderNav(); VIEWS.home();
  };
  const fa = $("#fixAll");
  if (fa) fa.onclick = async () => {
    if (!await confirmBox(T("web.158"), T("web.159"), T("web.160"))) return;
    const rp = $("#rpChk").checked;
    const r = await busy(T("web.161"), () => api("fix_all", rp));
    const errs = Object.values(r).flatMap(x => x.errors || []);
    const rpMsg = r.restore_point && !r.restore_point.ok ? T("web.162", r.restore_point.msg) : r.restore_point ? T("web.163") : "";
    toast((errs.length ? T("web.164", errs.length) : T("web.165")) + rpMsg, rpMsg ? 6000 : 3000);
    $("#doCheck").click();
  };
};

// 这些页面的修复会改系统设置，给“先创建还原点”选项
const RP_KEYS = ["network", "sysrepair", "registry", "browser", "services", "leftovers"];
function scanPage(key, title, sub, btnText, extra = "", opts = {}) {
  return async function () {
    page(T("web.168", title, sub, extra, emptyBox(T("web.166")), RP_KEYS.includes(key) ? T("web.167") : "", btnText));
    const run = async () => {
      const r = await busy(T("web.169"), () => api("scan", key));
      state.badges[key] = 0; renderNav();
      if (key === "network") renderNet(r.connectivity);
      $("#res").innerHTML = findingList(key, r.items, {empty: key === "network" ? T("web.170") : T("web.171")});
      bindChecks(() => {
        const ids = checkedIds(), size = [...document.querySelectorAll("[data-id]:checked")].reduce((a, c) => a + +c.dataset.size, 0);
        const fixable = r.items.filter(f => !(f.extra && f.extra.fixable === false)).length;
        /* 按钮灰着时要说清楚为什么：全是要自己处理的，还是还没勾 */
        $("#sel").textContent = !r.items.length ? "" : !fixable ? T("web.nofix", r.items.length)
          : !ids.length ? T("web.pick", fixable) : T("web.173", ids.length, fixable, size ? T("web.172") + fmtSize(size) : "");
        $("#go").disabled = !ids.length;
      });
      if (opts.after) opts.after();
    };
    $("#rescan").onclick = run;
    $("#go").onclick = async () => {
      const ids = checkedIds();
      const rp = !!($("#rp") && $("#rp").checked);
      const r = await busy(T("web.174"), () => api("fix", key, ids, null, rp));
      let msg = key === "junk" ? T("web.175", r.freed_text) + (r.skipped ? T("web.176", r.skipped) : "")
        : key === "leftovers" ? T("web.177", r.done) + (r.freed ? T("web.178", r.freed_text) : "") + T("web.179")
        : key === "network" ? (r.connectivity.http ? T("web.180") : T("web.181") + r.connectivity.detail)
        : T("web.182", r.done);
      if (r.errors && r.errors.length) msg += T("web.183", r.errors.length);
      if (r.restore_point) msg += r.restore_point.ok ? T("web.163") : T("web.162", r.restore_point.msg);
      toast(msg, r.restore_point ? 6000 : 4000);
      run();
    };
    run();
  };
}
function renderNet(c) {
  const box = $("#netst");
  if (!box || !c) return;
  const s = (ok, t, d) => `<div class="s"><div class="ic ${ok ? "ok-bg" : "bad-bg"}">${ok ? "✓" : "!"}</div><div><b>${t}</b><div class="muted small">${d}</div></div></div>`;
  box.innerHTML = s(c.dns, T("web.184"), c.dns ? T("web.185") : T("web.186")) + s(c.http, T("web.187"), c.http ? T("web.185") : T("web.188")) +
    s(c.dns && c.http, T("web.189"), c.dns && c.http ? T("web.190") : esc(c.detail));
}
VIEWS.network = scanPage("network", T("web.49"), T("web.191"),
  T("web.192"), '<div class="card"><div class="netst" id="netst"></div></div>');
VIEWS.junk = scanPage("junk", T("web.53"), T("web.193"), T("web.194"));
VIEWS.browser = scanPage("browser", T("web.77"), T("web.195"), T("web.196"));
VIEWS.services = scanPage("services", T("web.65"), T("web.197"), T("web.198"));
VIEWS.privacy = scanPage("privacy", T("web.79"), T("web.199"), T("web.200"));
VIEWS.sysrepair = scanPage("sysrepair", T("web.69"), T("web.201"), T("web.196"));
VIEWS.leftovers = scanPage("leftovers", T("web.59"), T("web.202"), T("web.203"));
VIEWS.registry = scanPage("registry", T("web.67"), T("web.204"), T("web.203"));

VIEWS.startup = async function () {
  page(T("web.205"));
  const r = await busy(T("web.206"), () => api("scan", "startup"));
  state.badges.startup = 0; renderNav();
  let filter = "all";
  const kindName = {run: T("web.207"), folder: T("web.208"), task: T("web.209"), service: T("web.210"), winlogon: T("web.211"), ifeo: T("web.212")};
  const draw = () => {
    const items = r.items.filter(f => filter === "all" || (filter === "warn" ? (f.extra.warnings || []).length :
      filter === "run" ? ["run", "folder"].includes(f.extra.kind) : f.extra.kind === filter));
    $("#res").innerHTML = items.length ? `<div class="list">` + items.map(f => {
      const w = f.extra.warnings || [], hij = ["winlogon", "ifeo"].includes(f.extra.kind);
      const tags = w.map(x => `<span class="tag ${x === T("web.213") ? "gry" : "red"}">${esc(x)}</span>`).join("");
      const ctl = hij ? T("web.214", f.id) :
        `<label class="sw" title="${f.extra.enabled ? T("web.215") : T("web.216")}"><input type="checkbox" data-sw="${f.id}" ${f.extra.enabled ? "checked" : ""}><i></i></label>`;
      return `<div class="item"><div class="grow"><div class="t">${esc(f.title)}<span class="tag blu">${kindName[f.extra.kind] || ""}</span>${tags}</div>
        <div class="d">${esc(f.detail)}</div><div class="d">${esc(f.category)}</div></div>${f.reveal ? rv(f.reveal.path) : ""}${ctl}</div>`;
    }).join("") + `</div>` : emptyBox(T("web.217"));
    document.querySelectorAll("[data-sw]").forEach(s => s.onchange = async () => {
      try { await api("set_startup", +s.dataset.sw, s.checked); r.items[+s.dataset.sw].extra.enabled = s.checked; toast(s.checked ? T("web.215") : T("web.218")); }
      catch (e) { s.checked = !s.checked; toast(T("web.219") + e.message); }
    });
    document.querySelectorAll("[data-fix]").forEach(b => b.onclick = async () => {
      await api("set_startup", +b.dataset.fix, false); toast(T("web.220")); VIEWS.startup();
    });
  };
  document.querySelectorAll("#seg a").forEach(a => a.onclick = () => {
    document.querySelectorAll("#seg a").forEach(x => x.classList.remove("on")); a.classList.add("on"); filter = a.dataset.f; draw();
  });
  draw();
};

VIEWS.bootspeed = async function () {
  page(T("web.221"));
  const r = await busy(T("web.222"), () => api("boot_report"));
  const lvl = {good: "grn", warn: "amb", danger: "red"};
  const imp = {[T("web.223")]: "red", [T("web.224")]: "amb", [T("web.225")]: "grn", [T("web.226")]: "gry"};
  const max = Math.max(1, ...r.boots.map(b => b.s));
  $("#res").innerHTML = T("web.237", r.last_s == null ? "—" : r.last_s, r.last_s == null ? "" : T("web.227"), r.rating ? `<span class="tag ${lvl[r.rating[1]]}">${r.rating[0]}</span>` : "", r.avg_s != null ? T("web.228", r.boots.length, r.avg_s) : "", r.items.length, r.fast_startup == null ? T("web.226") : r.fast_startup ? T("web.229") : T("web.230"), r.tips.map(t => `<li>${esc(t)}</li>`).join(""), r.boots.length ? T("web.232", r.boots.map(b => T("web.231", esc(b.time), (b.s / max * 100).toFixed(1), b.s > 60 ? "background:linear-gradient(90deg,#f59e0b,#ef4444)" : "", b.s)).join("")) : "", r.slow.length ? T("web.234", r.slow.map(x => T("web.233", esc(x.name), esc(x.kind), esc(x.path), rv(x.path), x.s)).join("")) : "", r.items.length ? `<div class="list">${r.items.map(x => T("web.235", esc(x.title), imp[x.impact], x.impact, esc(x.how), esc(x.cmd), esc(x.advice), rv(x.reveal), x.id)).join("")}</div>` : emptyBox(T("web.236")));
  document.querySelectorAll("[data-sw]").forEach(s => s.onchange = async () => {
    try { await api("set_startup", +s.dataset.sw, s.checked); toast(s.checked ? T("web.238") : T("web.218")); }
    catch (e) { s.checked = !s.checked; toast(T("web.219") + e.message); }
  });
};

VIEWS.tweaks = async function () {
  page(T("web.239"));
  let r;
  const draw = () => {
    const on = r.items.filter(t => t.on).length;
    const rv = r.items.filter(t => t.reverted).length;
    $("#cnt").textContent = T("web.240", on, r.items.length) + (rv ? T("web.241", rv) : "");
    $("#res").innerHTML = (r.recall ? T("web.242") : "") + r.groups.map(g => {
      const ts = r.items.filter(t => t.group === g);
      return ts.length ? `<div class="card"><b>${g}</b><div class="list">${ts.map(t => `<div class="item"><div class="grow">
        <div class="t">${esc(t.title)}${t.note ? `<span class="tag gry">${esc(t.note)}</span>` : ""}${t.reverted ? T("web.243") : t.remembered ? T("web.244") : ""}</div>
        <div class="d">${esc(t.desc)}</div></div>
        <label class="sw"><input type="checkbox" data-tw="${t.id}" ${t.on ? "checked" : ""}><i></i></label></div>`).join("")}</div></div>` : "";
    }).join("");
    document.querySelectorAll("[data-tw]").forEach(s => s.onchange = async () => {
      const res = await api("tweak_set", s.dataset.tw, s.checked);
      toast(res.ok ? res.msg : T("web.219") + res.msg);
      await load();
    });
  };
  const load = async () => { r = await api("tweaks_list"); state.badges.tweaks = r.items.filter(t => t.reverted).length; renderNav(); draw(); };
  const many = async on => {
    const ids = r.items.filter(t => (on ? r.ad_groups.includes(t.group) || t.reverted : true) && t.on !== on).map(t => t.id);
    if (!ids.length) return toast(on ? T("web.245") : T("web.246"));
    const res = await busy(T("web.247"), () => api("tweak_set_many", ids, on));
    toast(res.errors.length ? T("web.248", res.done, res.errors.length) : on ? T("web.249", res.done) : T("web.250", res.done));
    await load();
  };
  $("#allOn").onclick = () => many(true);
  $("#allOff").onclick = async () => { if (await confirmBox(T("web.251"), T("web.252"), T("web.253"))) many(false); };
  await load();
};

VIEWS.slim = async function () {
  page(T("web.254"));
  const draw = async () => {
    const r = await busy(T("web.255"), () => api("slim_report"));
    const used = r.total ? (1 - r.free / r.total) * 100 : 0;
    $("#res").innerHTML = T("web.259", esc(r.free_text), esc(r.total_text), used.toFixed(1), used > 90 ? "background:linear-gradient(90deg,#f59e0b,#ef4444)" : "", used > 90 ? T("web.256") : T("web.257"), r.items.map(i => `<div class="item"><div class="grow">
        <div class="t">${esc(i.title)}${i.size_text ? `<span class="tag blu">${esc(i.size_text)}</span>` : ""}${i.irreversible && i.actions.length ? T("web.258") : ""}</div>
        <div class="d">${esc(i.state)}</div><div class="d">${esc(i.advice)}</div></div>
        <div class="r">${i.actions.map((a, k) => `<button class="btn sm ${["hib_reduced", "hib_on", "comp_analyze", "comp_clean"].includes(a[0]) ? "" : "ghost"}" data-act="${a[0]}">${esc(a[1])}</button>`).join(" ")}</div></div>`).join(""), r.switches.map(t => `<div class="item"><div class="grow">
        <div class="t">${esc(t.title)}${t.reverted ? T("web.243") : ""}</div><div class="d">${esc(t.desc)}</div></div>
        <label class="sw"><input type="checkbox" data-tw="${t.id}" ${t.on ? "checked" : ""}><i></i></label></div>`).join(""));
    $("#res").insertAdjacentHTML("afterbegin", `<div class="card"><div class="item"><div class="grow"><div class="t">${T("web.use.slim")}</div><div class="d">${T("web.use.slimd")}</div></div><div class="r"><button class="btn sm" data-go="disk#scan">${T("web.use.slimb")}</button></div></div></div>`);
    document.querySelectorAll("#res [data-go]").forEach(e => e.onclick = () => go(e.dataset.go));
    document.querySelectorAll("[data-tw]").forEach(s => s.onchange = async () => {
      const res = await api("tweak_set", s.dataset.tw, s.checked);
      toast(res.ok ? res.msg : T("web.219") + res.msg, 5000);
      if (!res.ok) s.checked = !s.checked;
    });
    const WARN = {
      hib_off: T("web.260"),
      hib_reduced: T("web.261"),
      comp_clean: T("web.262"),
    };
    document.querySelectorAll("[data-act]").forEach(b => b.onclick = async () => {
      const a = b.dataset.act;
      if (WARN[a] && !await confirmBox(b.textContent, WARN[a], T("web.263"))) return;
      const res = await busy(b.textContent + "…", () => api("slim_act", a));
      toast(res.ok ? res.msg : T("web.264") + res.msg, 6000);
      draw();
    });
  };
  await draw();
};

/* AI 工具瘦身：规则库说东西在哪，能不能清由后端把关 */
VIEWS.aislim = async function () {
  page(T("web.ai.page"));
  let d = null;
  const pick = new Set();
  const all = () => d.tools.flatMap(t => t.rows.map(r => ({...r, tool: t})));
  const sum = () => all().filter(r => pick.has(r.id)).reduce((a, r) => a + r.size, 0);
  const size = n => n >= 1073741824 ? (n / 1073741824).toFixed(1) + " GB" : (n / 1048576).toFixed(0) + " MB";
  const btn = () => { $("#aiclean").disabled = !pick.size; $("#aiclean").textContent = pick.size ? T("web.ai.pick", size(sum())) : T("web.ai.pick", 0); };
  const row = (t, r) => `<div class="item">${r.level === "show" ? "" : `<input type="checkbox" data-ai="${esc(r.id)}" ${pick.has(r.id) ? "checked" : ""} ${t.running ? "disabled" : ""}>`}
    <div class="grow"><div class="t">${T(`web.ai.k.${r.kind}`)}<span class="tag ${r.level === "clean" ? "grn" : r.level === "review" ? "blu" : "gry"}">${T(`web.ai.${r.level}`)}</span></div>
      ${r.note ? `<div class="d">${esc(r.note)}</div>` : ""}${r.why && r.why !== "private" ? `<div class="d">${T(`web.ai.why.${r.why}`)}</div>` : ""}
      ${r.count > 1 ? `<details class="d"><summary>${T("web.ai.places", r.count)} · ${T("web.ai.where")}</summary>${r.paths.map(p => `<div>${esc(p)}</div>`).join("")}</details>` : `<div class="d">${esc(r.paths[0])}</div>`}</div>
    ${rv(r.paths[0])}<div class="r">${r.size_text}</div></div>`;
  const draw = () => {
    $("#res").innerHTML = !d.tools.length ? emptyBox(T("web.ai.none")) : `<div class="card"><b>${T("web.ai.sum", d.tools.length, d.size_text)}</b><div class="muted small">${T("web.ai.sums", d.clean_text, d.review_text, d.version, d.known)}</div></div>` +
      d.tools.map(t => `<div class="card"><div class="row"><div class="grow"><b>${esc(t.name)}</b> <span class="muted small">${esc(t.vendor)}</span>${t.running ? `<span class="tag red">${T("web.ai.run")}</span>` : ""}
        <div class="muted small">${esc(t.homes[0])}</div></div>${rv(t.homes[0], true)}<b>${t.size_text}</b></div>${t.rows.length ? `<div class="list">${t.rows.map(r => row(t, r)).join("")}</div>` : `<p class="muted small">${T("web.ai.nothing")}</p>`}</div>`).join("") +
      (d.unknown.length ? `<div class="card"><b>${T("web.ai.un", d.unknown.length)}</b><p class="muted small">${T("web.ai.uns")}</p><div class="list">${d.unknown.map(x => `<div class="item"><div class="grow"><div class="t">${esc(x.name)}</div><div class="d">${esc(x.path)}</div></div>${rv(x.path, true)}<div class="r">${x.size_text}</div></div>`).join("")}</div></div>` : "");
    document.querySelectorAll("[data-ai]").forEach(c => c.onchange = () => { c.checked ? pick.add(c.dataset.ai) : pick.delete(c.dataset.ai); btn(); });
    btn();
  };
  /* 按项目看：只有“能重新生成的”和“工具留下的记录”能勾，默认都不勾 */
  let mode = "tool", pj = null, days = 0, gone = false, byTime = false, shown = 50;
  const ppick = new Set();
  const plist = () => pj.projects.filter(p => gone ? p.state === "gone" : !days || (p.days || 0) >= days).sort((a, b) => byTime ? (b.days || 0) - (a.days || 0) : b.weight - a.weight);
  const pparts = () => pj.projects.flatMap(p => p.parts).filter(x => x.id && ppick.has(x.id));
  const psum = () => pparts().reduce((a, x) => a + x.size, 0);
  const pbtn = () => { $("#aiclean").disabled = !ppick.size; $("#aiclean").textContent = T("web.ai.pick", ppick.size ? size(psum()) : 0); };
  const prow = (p, x) => `<div class="item">${x.id ? `<input type="checkbox" data-pp="${esc(x.id)}" ${ppick.has(x.id) ? "checked" : ""} ${p.busy ? "disabled" : ""}>` : ""}<div class="grow"><div class="t">${T(`web.ai.p.${x.kind}`)}</div><div class="d">${T(`web.ai.pd.${x.kind}`)}</div>
      <details class="d"><summary>${T("web.ai.places", x.count)} · ${T("web.ai.where")}</summary>${x.paths.slice(0, 60).map(q => `<div>${esc(q)}</div>`).join("")}${x.count > 60 ? "<div>…</div>" : ""}</details></div>${rv(x.paths[0])}<div class="r">${x.size_text}</div></div>`;
  const pcard = p => `<div class="card"><div class="row"><div class="grow"><b>${esc(p.name)}</b> ${p.tools.map(t => `<span class="tag gry">${esc(t)}</span>`).join("")}${p.state !== "ok" ? `<span class="tag blu">${T(`web.ai.st.${p.state}`)}</span>` : ""}${p.busy ? `<span class="tag red">${T("web.ai.run")}</span>` : ""}
      <div class="muted small">${p.last ? T("web.ai.last", p.last, Math.max(0, Math.floor(p.days))) : ""}</div><div class="muted small">${esc(p.folder)}</div>${p.inside ? `<div class="muted small">${T("web.ai.inside", esc(p.inside))}</div>` : ""}</div>${p.state === "ok" ? rv(p.folder, true) : ""}<b>${p.weight_text}</b></div>
      <div class="list">${p.parts.map(x => prow(p, x)).join("")}</div>${p.nbig ? `<details class="small"><summary>${T("web.ai.files", p.nbig)}</summary><div class="list">${p.big.map(f => `<div class="item"><div class="grow"><div class="d">${esc(f.path)}</div></div>${rv(f.path)}<div class="r">${f.size_text}</div></div>`).join("")}</div></details>` : ""}</div>`;
  const pdraw = () => {
    const xs = plist(), tab = (on, k, t) => `<a class="${on ? "on" : ""}" data-pf="${k}">${t}</a>`;
    $("#res").innerHTML = `<div class="card"><b>${T("web.ai.psum", pj.projects.length)}</b><div class="muted small">${T("web.ai.psums", pj.rebuild_text, pj.records_text)}</div>
      <div class="seg">${tab(!days && !gone, "0", T("web.ai.f0"))}${[30, 60, 90].map(n => tab(days === n && !gone, n, T("web.ai.fd", n))).join("")}${tab(gone, "gone", T("web.ai.fgone"))}</div>
      <div class="row"><button class="btn ghost sm" id="psort">${byTime ? T("web.ai.ssize") : T("web.ai.stime")}</button><button class="btn ghost sm" id="pall">${T("web.ai.all")}</button></div></div>` +
      (xs.length ? xs.slice(0, shown).map(pcard).join("") : emptyBox(T("web.ai.pnone"))) + (xs.length > shown ? `<button class="btn ghost" id="pmore">${T("web.ai.more", Math.min(50, xs.length - shown))}</button>` : "");
    /* 换了筛选条件，看不见的就不再勾着 */
    document.querySelectorAll("[data-pf]").forEach(a => a.onclick = () => { gone = a.dataset.pf === "gone"; days = gone ? 0 : +a.dataset.pf; shown = 50; ppick.clear(); pdraw(); });
    $("#psort").onclick = () => { byTime = !byTime; ppick.clear(); shown = 50; pdraw(); };
    $("#pall").onclick = () => { xs.slice(0, shown).forEach(p => p.parts.forEach(x => { if (x.kind === "rebuild" && !p.busy) ppick.add(x.id); })); pdraw(); };
    if ($("#pmore")) $("#pmore").onclick = () => { shown += 50; pdraw(); };
    document.querySelectorAll("[data-pp]").forEach(c => c.onchange = () => { c.checked ? ppick.add(c.dataset.pp) : ppick.delete(c.dataset.pp); pbtn(); });
    pbtn();
  };
  const pscan = async () => {
    const r = await busy(T("modules.aitools.p4"), () => api("ai_projects"));
    if (r.stopped || state.page !== "aislim" || mode !== "proj") return;
    pj = r; ppick.clear(); pdraw();
  };
  const pclean = async () => {
    const n = pparts().filter(x => x.kind === "records").length;
    if (!await confirmBox(T("web.ai.q", ppick.size), (n ? T("web.ai.pqr", n) + " " : "") + T("web.ai.pqb", size(psum())), T("web.263"))) return;
    const r = await busy(T("web.ai.cleaning"), () => api("ai_project_clean", [...ppick])); toast(r.msg, 9000); pscan();
  };
  document.querySelectorAll("#aiseg a").forEach(a => a.onclick = () => {
    mode = a.dataset.m; document.querySelectorAll("#aiseg a").forEach(x => x.classList.toggle("on", x === a));
    if (mode === "proj") { if (pj) pdraw(); else { $("#res").innerHTML = ""; $("#aiclean").disabled = true; pscan(); } } else if (d) draw(); else { $("#res").innerHTML = ""; $("#aiclean").disabled = true; }
  });
  const scan = async () => {
    if (mode === "proj") return pscan();
    const r = await busy(T("web.ai.busy"), () => api("ai_scan"));
    if (r.stopped || state.page !== "aislim" || mode !== "tool") return;
    d = r; pick.clear(); all().forEach(x => { if (x.checked && !x.tool.running) pick.add(x.id); }); draw();
  };
  $("#aigo").onclick = scan;
  $("#aiclean").onclick = async () => {
    if (mode === "proj") return pclean();
    if (!await confirmBox(T("web.ai.q", pick.size), T("web.ai.qb", size(sum())), T("web.263"))) return;
    const r = await busy(T("web.ai.cleaning"), () => api("ai_clean", [...pick])); toast(r.msg, 9000); scan();
  };
};

VIEWS.fixtools = async function () {
  page(T("web.265"));
  const draw = async () => {
    const list = await api("fixtools_list");
    $("#res").innerHTML = `<div class="list">${list.map(a => T("web.269", esc(a.title), a.admin ? T("web.266") : "", a.can_undo ? T("web.267", esc(a.last)) : "", esc(a.when), esc(a.note), a.can_undo ? T("web.268", a.id) : "", a.id)).join("")}</div>`;
    document.querySelectorAll("[data-run]").forEach(b => b.onclick = async () => {
      const a = list.find(x => x.id === b.dataset.run);
      if (!await confirmBox(a.title, T("web.270", esc(a.note), esc(a.when)), T("web.271"))) return;
      const res = await busy(T("web.272", a.title), () => api("fixtool_run", a.id));
      toast(res.ok ? res.msg : T("web.264") + res.msg, 6000);
      draw();
    });
    document.querySelectorAll("[data-undo]").forEach(b => b.onclick = async () => {
      if (!await confirmBox(T("web.253"), T("web.273"), T("web.253"))) return;
      const res = await busy(T("web.274"), () => api("fixtool_undo", b.dataset.undo));
      toast(res.ok ? res.msg : T("web.264") + res.msg, 6000);
      draw();
    });
  };
  await draw();
};

VIEWS.contextmenu = async function () {
  page(T("web.275"));
  const r = await busy(T("web.276"), () => api("scan", "contextmenu"));
  state.badges.contextmenu = 0; renderNav();
  let filter = "all";
  const dead = () => r.items.filter(f => (f.extra.warnings || []).length && f.extra.enabled);
  const draw = () => {
    const items = r.items.filter(f => filter === "all" || (f.extra.warnings || []).length);
    $("#cmfix").disabled = !dead().length;
    $("#res").innerHTML = items.length ? `<div class="list">` + items.map(f => {
      const w = f.extra.warnings || [];
      const tags = w.map(x => `<span class="tag red">${esc(x)}</span>`).join("");
      return `<div class="item"><div class="grow"><div class="t">${esc(f.title)}<span class="tag blu">${esc(f.extra.location)}</span>
        <span class="tag gry">${f.extra.kind === "verb" ? T("web.277") : T("web.278")}</span>${tags}</div>
        <div class="d">${esc(f.detail)}</div><div class="d">${esc(f.target)}</div></div>
        <label class="sw" title="${f.extra.enabled ? T("web.279") : T("web.230")}"><input type="checkbox" data-sw="${f.id}" ${f.extra.enabled ? "checked" : ""}><i></i></label></div>`;
    }).join("") + `</div>` : emptyBox(filter === "dead" ? T("web.280") : T("web.281"));
    document.querySelectorAll("[data-sw]").forEach(s => s.onchange = async () => {
      try { await api("set_contextmenu", +s.dataset.sw, s.checked); r.items[+s.dataset.sw].extra.enabled = s.checked; toast(s.checked ? T("web.282") : T("web.283")); draw(); }
      catch (e) { s.checked = !s.checked; toast(T("web.219") + e.message); }
    });
  };
  $("#cmfix").onclick = async () => {
    const ids = dead().map(f => f.id);
    const res = await busy(T("web.284"), () => api("fix", "contextmenu", ids));
    toast(res.errors && res.errors.length ? T("web.285", res.fixed, res.errors.length) : T("web.286", res.fixed));
    VIEWS.contextmenu();
  };
  document.querySelectorAll("#seg a").forEach(a => a.onclick = () => {
    document.querySelectorAll("#seg a").forEach(x => x.classList.remove("on")); a.classList.add("on"); filter = a.dataset.f; draw();
  });
  draw();
};

function folderPicker(defaults) {
  const list = [...defaults];
  const html = T("web.287");
  const draw = () => {
    $("#dirs").innerHTML = list.map((d, i) => T("web.288", esc(d), i)).join("") || T("web.289");
    document.querySelectorAll("[data-rm]").forEach(a => a.onclick = () => { list.splice(+a.dataset.rm, 1); draw(); });
  };
  const bind = () => {
    draw();
    $("#addDir").onclick = async () => {
      let d = await api("pick_folder");
      if (!d) d = prompt(T("web.290"));
      if (d && !list.includes(d)) { list.push(d); draw(); }
    };
  };
  return {html, bind, list};
}

/* 进程体检：先出结果，签名在后台补 */
VIEWS.proccheck = async function () {
  page(T("web.pc.page"));
  let d = null, open = false, run = 0;
  const here = () => state.page === "proccheck";
  const act = (x, k, t, cls = "ghost") => `<button class="btn ${cls} sm" data-pa="${k}" data-id="${esc(x.id)}">${t}</button>`;
  const row = x => {
    const into = x.into ? T("web.pc.into", x.into.length, esc(x.into.slice(0, 6).join(T("web.pc.sep"))) + (x.into.length > 6 ? "…" : "")) : "";
    const tags = (x.pids.length > 1 ? `<span class="tag gry">${T("web.pc.n", x.pids.length)}</span>` : "") + (x.denied ? `<span class="tag gry">${T("web.pc.denied")}</span>` : "") +
      (x.sig === "ok" ? `<span class="tag grn">${T("web.pc.sigok")}</span>` : "") + (x.boot ? `<span class="tag blu">${T("web.pc.boot")}</span>` : "");
    return `<div class="item pc"><div class="grow"><div class="t">${esc(x.name)}${tags}</div>
      ${into ? `<div class="d">${into}</div>` : ""}${x.why.length ? `<div class="d pcwhy">${T("web.pc.why", x.why.map(esc).join(T("web.pc.semi")))}</div>` : ""}
      <div class="d">${[x.product !== x.name && x.product, x.company, x.by.length && T("web.pc.by", x.by.slice(0, 3).join(T("web.pc.sep"))), x.path].filter(Boolean).map(esc).join(" · ")}</div></div>
      ${x.path ? rv(x.path, x.kind === "part" && x.sig === "ok") : ""}<div class="pcact">${x.path && !x.windows ? act(x, "scan", T("web.pc.scan")) : ""}${x.can_boot_off ? act(x, "boot", T("web.pc.bootoff")) : ""}${x.kind === "part" ? act(x, "un", T("web.pc.un")) : ""}${x.can_end ? act(x, "end", T("web.pc.end")) : ""}</div></div>`;
  };
  const draw = () => {
    const all = [...d.check, ...d.parts, ...d.rest];
    $("#res").innerHTML = `<div class="card"><div class="row"><div class="grow"><b>${d.check.length ? T("web.pc.sum", d.total, d.check.length) : T("web.pc.sum0", d.total)}</b>
        <div class="muted small">${d.signed ? T("web.pc.signed") : T("web.pc.signing")}${d.denied ? T("web.pc.deniedn", d.denied) : ""} ${T("web.pc.at", d.at)}</div></div></div></div>
      ${d.check.length ? `<div class="card"><b>${T("web.pc.g1", d.check.length)}</b><p class="muted small">${T("web.pc.g1s")}</p><div class="list">${d.check.map(row).join("")}</div></div>` : ""}
      ${d.parts.length ? `<div class="card"><b>${T("web.pc.g2", d.parts.length)}</b><p class="muted small">${T("web.pc.g2s")}</p><div class="list">${d.parts.map(row).join("")}</div></div>` : ""}
      <div class="card"><details id="pcrest" ${open ? "open" : ""}><summary><b>${T("web.pc.g3", d.rest.length)}</b></summary><div class="list">${d.rest.map(row).join("")}</div></details></div>
      <p class="muted small">${T("web.pc.limit")}</p>`;
    $("#pcrest").ontoggle = e => { open = e.target.open; };
    document.querySelectorAll("[data-pa]").forEach(b => b.onclick = () => go1(all.find(x => x.id === b.dataset.id), b.dataset.pa));
  };
  const go1 = async (x, k) => {
    if (k === "un") { state.find = x.name; go("uninst"); return; }
    if (k === "scan") { const r = await busy(T("web.pc.scanning", x.name), () => api("proc_defender", x.id)); toast(r.msg, 8000); return; }
    if (k === "boot") { toast((await api("proc_boot_off", x.id)).msg, 5000); return scan(); }
    if (!await confirmBox(T("web.pc.endq", esc(x.name)), T("web.pc.endb", x.pids.length), T("web.pc.end"))) return;
    toast((await api("proc_end", x.id)).msg, 5000); scan();
  };
  const scan = async () => {
    const me = ++run, r = await busy(T("web.pc.busy"), () => api("proc_check"));
    if (!r.ok || me !== run || !here()) return;
    d = r; draw();
    const s = await api("proc_sign").catch(() => null);
    if (s && s.ok && me === run && here()) { d = s; draw(); }
  };
  $("#pcgo").onclick = scan; bindSet();
  const last = await api("proc_last");   /* 电脑体检刚查过：直接显示，不用再等一遍 */
  if (last.ok && !run && here()) { d = last; draw(); }
};

VIEWS.uninst = async function () {
  page(T("web.291"));
  let items = [], sortBy = "name";
  const load = async () => { const r = await busy(T("web.292"), () => api("soft_list")); items = r.items; draw(); };
  /* 没登记卸载信息的软件：单独一张卡片，和上面共用搜索框 */
  let extra = null;
  const loadUn = async () => { const r = await busy(T("web.un.busy"), () => api("unlisted_list")); if (r.stopped) return; extra = r.items || []; draw(); };
  const drawUn = q => {
    if (!extra) {
      $("#ulist").innerHTML = `<div class="card"><div class="row"><div class="grow"><b>${T("web.un.ask")}</b><div class="muted small">${T("web.un.asksub")}</div></div><button class="btn" id="unre">${T("web.un.find")}</button></div></div>`;
      $("#unre").onclick = loadUn; return;
    }
    const xs = extra.filter(x => !q || (x.name + x.company + x.path + x.reason).toLowerCase().includes(q));
    $("#ulist").innerHTML = `<div class="card"><div class="row"><b>${T("web.un.title", xs.length)}</b><span class="grow"></span><button class="btn ghost sm" id="unre">${T("web.un.again")}</button></div>
      <p class="muted small">${T("web.un.sub")}</p>` + (xs.length ? `<div class="list">` + xs.map(x => `<div class="item soft"><span class="av" style="background:${col(x.name)}">${esc([...x.name][0] || "?")}</span>
        <div class="grow"><div class="t">${esc(x.name)}${x.ime ? `<span class="tag blu">${T("web.un.ime")}</span>` : ""}${x.running ? `<span class="tag grn">${T("web.un.run")}</span>` : ""}</div>
        <div class="d">${T("web.un.why", esc(x.reason))}</div><div class="d">${[x.company, x.path].filter(Boolean).map(esc).join(" · ")}</div></div>
        ${rv(x.path, x.inside)}<div class="r">${x.size_text}</div>${x.has_uninstaller ? `<button class="btn ghost sm" data-uu="${esc(x.id)}">${T("web.un.uninst")}</button>`
          : x.tip ? `<button class="btn ghost sm" data-set="language">${T("web.un.set")}</button>`
          : x.can_remove ? `<button class="btn ghost sm" data-ur="${esc(x.id)}">${T("web.un.remove")}</button>` : `<span class="muted small">${T("web.un.manual")}</span>`}</div>`).join("") + `</div>` : emptyBox(T("web.un.none"))) + `</div>`;
    $("#unre").onclick = loadUn;
    const of = id => extra.find(x => x.id === id);
    document.querySelectorAll("[data-uu]").forEach(b => b.onclick = async () => {
      const x = of(b.dataset.uu);
      if (!await confirmBox(T("web.un.uq", esc(x.name)), T("web.un.ub", esc(x.path)), T("web.un.uninst"))) return;
      const r = await api("unlisted_uninstall", x.id); toast(r.ok ? T("web.un.started") : r.msg, 7000);
    });
    document.querySelectorAll("[data-ur]").forEach(b => b.onclick = async () => {
      const x = of(b.dataset.ur);
      if (!await confirmBox(T("web.un.rq", esc(x.name)), T("web.un.rb", esc(x.path)), T("web.un.remove"))) return;
      const r = await busy(T("web.un.rbusy", x.name), () => api("unlisted_remove", x.id)); toast(r.msg, 8000); loadUn();
    });
  };
  const col = s => { let h = 0; for (const c of s) h = (h * 31 + c.charCodeAt(0)) % 360; return `hsl(${h},55%,45%)`; };
  const draw = () => {
    const q = $("#q").value.trim().toLowerCase();
    let xs = items.filter(x => !q || x.name.toLowerCase().includes(q) || x.publisher.toLowerCase().includes(q));
    xs = xs.slice().sort(sortBy === "size" ? (a, b) => b.size - a.size : sortBy === "date" ? (a, b) => (b.date || "").localeCompare(a.date || "") : (a, b) => a.name.localeCompare(b.name, LOCALE));
    $("#slist").innerHTML = xs.length ? T("web.294", items.length, q ? T("web.293", xs.length) : "") + xs.map(x => {
      const tags = (x.runtime ? T("web.295") : "") + (x.broken ? T("web.296") : "") +
        (x.no_remove ? T("web.297") : "") + (x.per_user ? T("web.298") : "");
      const btn = x.no_remove ? T("web.299") : x.broken ? T("web.300", esc(x.key)) :
        T("web.301", esc(x.key));
      return `<div class="item soft"><span class="av" style="background:${col(x.name)}">${esc([...x.name][0] || "?")}</span>
        <div class="grow"><div class="t">${esc(x.name)}${tags}</div><div class="d">${[x.publisher, x.version && T("web.302") + x.version, x.date && T("web.303") + x.date].filter(Boolean).map(esc).join(" · ")}</div></div>
        ${rv(x.location)}<div class="r">${x.size_text || ""}</div>${btn}</div>`;
    }).join("") + "</div>" : emptyBox(q ? T("web.304") : T("web.305"));
    drawUn(q);
    document.querySelectorAll("[data-un]").forEach(b => b.onclick = () => un(items.find(x => x.key === b.dataset.un)));
    document.querySelectorAll("[data-force]").forEach(b => b.onclick = () => force(items.find(x => x.key === b.dataset.force)));
  };
  const showLeft = r => {
    items = items.filter(x => x.name !== r.name);
    $("#q").value = ""; draw();
    if (!r.leftovers.length) { $("#left").innerHTML = ""; toast(T("web.306", r.name), 4000); return; }
    $("#left").innerHTML = T("web.307", esc(r.name), r.leftovers.length, findingList("leftovers", r.leftovers));
    bindChecks(() => { $("#lgo").disabled = !checkedIds().length; });
    $("#lskip").onclick = () => $("#left").innerHTML = "";
    $("#lgo").onclick = async () => {
      const x = await busy(T("web.308"), () => api("fix", "leftovers", checkedIds()));
      toast(T("web.309", x.done) + (x.freed ? T("web.178", x.freed_text) : "") + T("web.179") + (x.errors.length ? T("web.183", x.errors.length) : ""), 4500);
      $("#left").innerHTML = "";
    };
    $("#main").scrollTop = 0;
  };
  const un = async x => {
    if (!await confirmBox(T("web.310", esc(x.name)), T("web.311") +
      (x.runtime ? T("web.312") : ""), T("web.313"))) return;
    let r = await busy(T("web.314", x.name), () => api("soft_uninstall", x.key), { partial: true });
    if (r.status === "unsure") {
      if (!await confirmBox(T("web.315"), T("web.316", esc(x.name)), T("web.317"))) return;
      r = await busy(T("web.318"), () => api("soft_check", x.key));
      if (r.status === "still") { toast(T("web.319", x.name), 4000); return; }
    }
    if (r.status === "done") showLeft(r);
    else if (r.status === "gone") { toast(r.msg); load(); }
    else toast(r.msg || T("web.320"), 5000);
  };
  const force = async x => {
    if (!await confirmBox(T("web.321", esc(x.name)), T("web.322"), T("web.323"))) return;
    const r = await busy(T("web.324"), () => api("soft_force", x.key));
    if (r.status === "done") showLeft(r); else toast(r.msg, 4000);
  };
  $("#q").oninput = draw;
  document.querySelectorAll("#sort a").forEach(a => a.onclick = () => {
    document.querySelectorAll("#sort a").forEach(y => y.classList.remove("on")); a.classList.add("on"); sortBy = a.dataset.s; draw();
  });
  if (state.find) { $("#q").value = state.find; state.find = ""; }
  load();
};

/* ---------- 实用工具 ---------- */
const minText = m => m === 0 ? T("web.325") : m < 60 ? T("web.326", m) : m % 60 ? T("web.327", Math.floor(m / 60), m % 60) : T("web.328", m / 60);
const minSelect = (id, cur, choices) => {
  const cs = choices.includes(cur) || cur == null ? choices : [...choices, cur].sort((a, b) => (a || 1e9) - (b || 1e9));
  return `<select class="input mins" data-k="${id}" ${cur == null ? "disabled" : ""}>${cur == null ? T("web.329") :
    cs.map(m => `<option value="${m}" ${m === cur ? "selected" : ""}>${minText(m)}</option>`).join("")}</select>`;
};
const setBtn = (name, text) => `<button class="btn ghost sm" data-set="${name}">${text}</button>`;
const bindSet = () => document.querySelectorAll("[data-set]").forEach(b => b.onclick = async () => {
  const r = await api("open_settings", b.dataset.set); if (!r.ok) toast(r.msg);
});
const said = r => { toast(r.ok ? (r.msg || T("web.330")) : r.msg, r.ok ? 2500 : 5000); return r.ok; };

VIEWS.power = async function () {
  const g = await api("power_get");
  const bat = g.battery;
  page(T("web.339", g.presets.map(p => `<button class="btn ghost sm" data-pre="${p.id}">${esc(p.name)}</button>`).join(" "), bat ? T("web.331") : "", g.items.map(i => T("web.332", esc(i.name), minSelect(i.id + ":ac", i.ac, g.choices), bat ? minSelect(i.id + ":dc", i.dc, g.choices) : "")).join(""), bat ? "" : T("web.333"), g.screensaver.active ? "checked" : "", [1, 2, 3, 5, 10, 15, 20, 30, 45, 60].concat([1, 2, 3, 5, 10, 15, 20, 30, 45, 60].includes(g.screensaver.minutes) ? [] : [g.screensaver.minutes])
        .map(m => T("web.334", m, m === g.screensaver.minutes ? "selected" : "", m)).join(""), g.screensaver.savers.map(x => `<option value="${x.file}" ${x.file.toLowerCase() === g.screensaver.file.toLowerCase() ? "selected" : ""}>${x.name}</option>`).join("") || T("web.335"), g.screensaver.secure ? "checked" : "", g.has_backup ? T("web.336") : "", setBtn("power", T("web.337")), setBtn("screensaver", T("web.338"))));
  bindSet();
  document.querySelectorAll(".mins").forEach(sel => sel.onchange = async () => {
    const [id, which] = sel.dataset.k.split(":");
    said(await api("power_set", id, which === "ac" ? +sel.value : null, which === "dc" ? +sel.value : null));
  });
  document.querySelectorAll("[data-pre]").forEach(b => b.onclick = async () => { if (said(await api("power_preset", b.dataset.pre))) VIEWS.power(); });
  $("#ssSave").onclick = async () => { if (said(await api("power_saver", $("#ssOn").checked, +$("#ssMin").value, $("#ssSec").checked, $("#ssFile").value))) VIEWS.power(); };
  $("#ssPrev").onclick = async () => { const r = await api("power_preview", $("#ssFile").value || "scrnsave.scr"); if (!r.ok) toast(r.msg); else toast(T("web.340")); };
  if ($("#pRestore")) $("#pRestore").onclick = async () => {
    if (!await confirmBox(T("web.341"), T("web.342"), T("web.343"))) return;
    if (said(await api("power_restore"))) VIEWS.power();
  };
};

VIEWS.sound = scanPage("sound", T("web.81"), T("web.344"),
  T("web.196"), T("web.345"), { after: async () => {
    const r = await api("sound_status");
    const ds = r.devices || [];
    const row = d => `<div class="item"><span class="av2">${svg(d.flow === "render" ? "speaker" : "mic")}</span><div class="grow"><div class="t">${esc(d.name)}
      ${d.default ? T("web.346") : ""}${d.state === "disabled" ? T("web.347") : d.state === "unplugged" ? T("web.348") : ""}${d.muted ? T("web.349") : ""}</div></div>
      ${d.state === "active" && d.volume != null ? `<input type="range" min="0" max="100" value="${Math.round(d.volume * 100)}" data-vol="${esc(d.id)}" class="vol"><span class="vv">${Math.round(d.volume * 100)}</span>
        <button class="btn ghost sm" data-mute="${esc(d.id)}" data-m="${d.muted ? 0 : 1}">${d.muted ? T("web.350") : T("web.351")}</button>` : ""}</div>`;
    const part = (flow, t) => { const xs = ds.filter(d => d.flow === flow); return T("web.352", t, xs.length) + (xs.length ? xs.map(row).join("") : T("web.353")); };
    $("#devs").innerHTML = T("web.359", setBtn("sound", T("web.354")), setBtn("mic_privacy", T("web.355")), r.error ? T("web.356", esc(r.error)) : `<div class="list">${part("render", T("web.357"))}${part("capture", T("web.358"))}</div>`);
    bindSet();
    document.querySelectorAll("[data-vol]").forEach(x => {
      x.oninput = () => x.nextElementSibling.textContent = x.value;
      x.onchange = async () => { const q = await api("sound_set", x.dataset.vol, null, x.value / 100); if (!q.ok) toast(q.msg); };
    });
    document.querySelectorAll("[data-mute]").forEach(b => b.onclick = async () => {
      const q = await api("sound_set", b.dataset.mute, b.dataset.m === "1", null); if (!q.ok) toast(q.msg); else VIEWS.sound();
    });
  } });

VIEWS.camera = scanPage("camera", T("web.83"), T("web.360"),
  T("web.196"), T("web.361"), { after: async () => {
    const u = await api("camera_usage");
    const sw = (cap, who, on, text) => `<div class="pr"><span>${text}</span><label class="sw"><input type="checkbox" data-acc="${cap}:${who}" ${on ? "checked" : ""}><i></i></label></div>`;
    const list = (rows, what) => rows.length ? `<div class="list">${rows.slice(0, 12).map(x => T("web.363", esc(x.name), x.in_use ? T("web.362", what) : "", x.path ? esc(x.path) + " · " : "", x.last, x.path ? rv(x.path) : "")).join("")}</div>` : T("web.364", what);
    $("#camu").innerHTML = T("web.374", u.devices.length ? u.devices.map(d => esc(d.name)).join(T("web.365")) : T("web.366"), setBtn("cam_privacy", T("web.367")), u.webcam_allow.all ? "" : T("web.368"), sw("webcam", "me", u.webcam_allow.me, T("web.369")), sw("webcam", "desktop", u.webcam_allow.desktop, T("web.370")), sw("microphone", "me", u.microphone_allow.me, T("web.371")), sw("microphone", "desktop", u.microphone_allow.desktop, T("web.372")), list(u.webcam, T("web.83")), list(u.microphone, T("web.373")));
    bindSet();
    document.querySelectorAll("[data-acc]").forEach(c => c.onchange = async () => {
      const [cap, who] = c.dataset.acc.split(":");
      const q = await api("camera_access", cap, who, c.checked); if (!said(q)) c.checked = !c.checked;
    });
  } });

VIEWS.printer = scanPage("printer", T("web.87"), T("web.375"),
  T("web.196"), T("web.376"), { after: async () => {
    const r = await api("printer_status");
    $("#plist").innerHTML = T("web.378", setBtn("printers", T("web.377"))) +
      (r.error ? T("web.379", esc(r.error)) :
      r.printers.length ? `<div class="list">${r.printers.map(p => T("web.383", svg("printer"), esc(p.name), p.default ? T("web.346") : "", p.offline ? T("web.380") : "", p.jobs ? T("web.381", p.jobs) : "", esc(p.port), p.default ? "" : T("web.382", esc(p.name)), esc(p.name))).join("")}</div>` : emptyBox(T("web.384")));
    bindSet();
    document.querySelectorAll("[data-def]").forEach(b => b.onclick = async () => { if (said(await api("printer_default", b.dataset.def))) VIEWS.printer(); });
    document.querySelectorAll("[data-test]").forEach(b => b.onclick = async () => said(await api("printer_test", b.dataset.test)));
  } });

VIEWS.display = async function () {
  const r = await api("display_info");
  const modes = [["internal", T("web.385"), T("web.386")], ["clone", T("web.387"), T("web.388")],
    ["extend", T("web.389"), T("web.390")], ["external", T("web.391"), T("web.392")]];
  page(T("web.401", modes.map(m => `<button class="mode" data-mode="${m[0]}"><b>${m[1]}</b><span>${m[2]}</span></button>`).join(""), setBtn("display", T("web.393")), r.error ? T("web.394", esc(r.error)) : r.displays.map((d, i) => {
        const low = d.native_w && d.w * d.h < d.native_w * d.native_h;
        return T("web.400", svg("screens"), esc(d.name || T("web.395") + (i + 1)), d.primary ? T("web.396") : "", low ? T("web.397") : "", d.w, d.h, d.hz > 1 ? ` · ${d.hz} Hz` : "", d.scale, d.native_w ? T("web.398", d.native_w, d.native_h) : "", low ? T("web.399", i) : "");
      }).join("")));
  bindSet();
  document.querySelectorAll("[data-mode]").forEach(b => b.onclick = async () => said(await api("display_switch", b.dataset.mode)));
  $("#cast").onclick = async () => { const q = await api("display_cast"); if (!q.ok) toast(q.msg); else toast(T("web.402")); };
  document.querySelectorAll("[data-res]").forEach(b => b.onclick = async () => {
    const d = r.displays[+b.dataset.res];
    const q = await api("display_res", d.device, d.native_w, d.native_h);
    if (!q.ok) return toast(q.msg, 5000);
    /* 和 Windows 一样：15 秒内不点“保留”就自动改回去（万一屏幕黑了也不怕） */
    let left = 15;
    const keep = confirmBox(T("web.403"), T("web.404", d.native_w, d.native_h, left, d.w, d.h), T("web.405"));
    const t = setInterval(() => { left--; const c = $("#cd"); if (c) c.textContent = T("web.406", left, d.w, d.h); if (left <= 0) { clearInterval(t); $("#mNo").click(); } }, 1000);
    const ok = await keep; clearInterval(t);
    if (!ok) { await api("display_res", d.device, d.w, d.h); toast(T("web.407")); }
    else toast(T("web.408"));
    VIEWS.display();
  });
};

/* ---------- 遇到问题：按症状找 ---------- */
const SYMPTOMS = [
  [T("web.107"), [[T("web.409"), "network", T("web.410")], [T("web.411"), "network", T("web.412")],
    [T("web.413"), "network", T("web.414")], [T("web.415"), "wifi", T("web.416")], [T("web.417"), "wifi", T("web.418")],
    [T("web.419"), "lanfix#lan", T("web.420")],
    [T("web.421"), "browser", T("web.422")]]],
  [T("web.423"), [[T("web.424"), "sound", T("web.425")], [T("web.426"), "sound", T("web.427")],
    [T("web.428"), "camera", T("web.429")], [T("web.430"), "display", T("web.431")],
    [T("web.432"), "display", T("web.433")]]],
  [T("web.434"), [[T("web.435"), "printer", T("web.436")], [T("web.437"), "printer", T("web.438")],
    [T("web.439"), "printer", T("web.440")], [T("web.441"), "lanfix#printshare", T("web.442")]]],
  [T("web.443"), [[T("web.444"), "kbfix#kbd", T("web.445")], [T("web.446"), "kbfix#hotkeys", T("web.447")],
    [T("web.448"), "kbfix#ime", T("web.449")], [T("web.450"), "kbfix#clip", T("web.451")],
    [T("web.452"), "btfix#bt", T("web.453")], [T("web.454"), "usbfix#eject", T("web.455")],
    [T("web.456"), "usbfix#usbrepair", T("web.457")]]],
  [T("web.458"), [[T("web.459"), "junk", T("web.460")], [T("web.461"), "cmove", T("web.462")], [T("web.463"), "slim", T("web.464")],
    [T("web.465"), "startup", T("web.466")], [T("web.467"), "bootspeed", T("web.468")],
    [T("web.469"), "uninst", T("web.470")], [T("web.471"), "disk", T("web.472")]]],
  [T("web.473"), [[T("web.474"), "sysrepair", T("web.475")], [T("web.476"), "sysrepair", T("web.477")],
    [T("web.478"), "fixtools", T("web.479")], [T("web.480"), "fixtools", T("web.481")],
    [T("web.482"), "fixtools", T("web.483")], [T("web.484"), "fixtools", T("web.485")],
    [T("web.486"), "contextmenu", T("web.487")], [T("web.488"), "tweaks", T("web.489")], [T("web.490"), "pcfix#taskbar", T("web.491")],
    [T("web.492"), "pcfix#filelock", T("web.493")], [T("web.494"), "pcfix#time", T("web.495")],
    [T("web.496"), "pcfix#wake", T("web.497")], [T("web.498"), "pcfix#shutdown", T("web.499")]]],
  [T("web.500"), [[T("web.501"), "sysset#winupd", T("web.502")], [T("web.503"), "sysset#perf", T("web.504")],
    [T("web.505"), "sysset#eyecare", T("web.506")], [T("web.507"), "sysset#fontblur", T("web.508")],
    [T("web.509"), "sysset#openwith", T("web.510")], [T("web.511"), "sysset#edgelinks", T("web.512")],
    [T("web.513"), "pcinfo#pcinfo", T("web.514")], [T("web.515"), "pcinfo#battery", T("web.516")],
    [T("web.517"), "pcinfo#drivers", T("web.518")]]],
  [T("web.519"), [[T("web.520"), "slowpc#slowdown", T("web.521")], [T("web.522"), "imclean#imclean", T("web.523")],
    [T("web.524"), "desktop#desktop", T("web.525")], [T("web.526"), "speedtest#speedtest", T("web.527")],
    [T("web.528"), "shuttimer#shuttimer", T("web.529")], [T("web.530"), "popup#popup", T("web.531")]]],
  [T("web.532"), [[T("web.533"), "undelete", T("web.534")], [T("web.535"), "datasafe#onedrive", T("web.536")], [T("web.537"), "datasafe#bitlocker", T("web.538")]]],
  [T("web.539"), [[T("web.540"), "power", T("web.541")], [T("web.542"), "power", T("web.543")],
    [T("web.544"), "power", T("web.545")]]],
  [T("web.546"), [[T("web.547"), "tweaks", T("web.548")], [T("web.549"), "privacy", T("web.550")]]],
  [T("web.551"), [[T("web.552"), "dupimg", T("web.553")], [T("web.554"), "dupfile", T("web.555")],
    [T("web.556"), "shred", T("web.557")], [T("web.558"), "backup", T("web.559")]]],
];
VIEWS.problems = function () {
  const all = SYMPTOMS.flatMap(([g, xs]) => xs.map(x => ({g, t: x[0], p: x[1], k: (x[0] + " " + x[2] + " " + TOOLS[x[1].split("#")[0]][0]).toLowerCase()})));
  const btn = x => `<button class="sym" data-go="${x.p}"><b>${esc(x.t)}</b><span>${esc(TOOLS[x.p.split("#")[0]][0])} ›</span></button>`;
  page(T("web.560", svg("search"), SYMPTOMS.map(([g, xs]) => `<div class="symg"><div class="symh">${g}</div><div class="syms">${xs.map(x => btn({t: x[0], p: x[1]})).join("")}</div></div>`).join("")));
  const bind = () => document.querySelectorAll("[data-go]").forEach(e => e.onclick = () => go(e.dataset.go));
  bind();
  const q = $("#pq");
  q.focus();
  q.oninput = () => {
    const words = q.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) { $("#pres").innerHTML = ""; $("#pall").style.display = ""; return; }
    /* 每个词都要对上；对不上时退一步：任意一个字对上也算（中文不分词） */
    let hit = all.filter(x => words.every(w => x.k.includes(w)));
    if (!hit.length) hit = all.filter(x => words.some(w => [...w].filter(ch => x.k.includes(ch)).length >= Math.min(2, w.length)));
    /* 排序：问题名里直接有这个词的在前，越短越贴切（“文件删不掉”排在“打印任务卡住删不掉”前面） */
    const score = x => words.reduce((n, w) => n + (x.t.toLowerCase() === w ? 100 : x.t.toLowerCase().includes(w) ? 10 : 0), 0);
    hit = hit.map((x, i) => [x, i]).sort((a, b) => score(b[0]) - score(a[0]) || a[0].t.length - b[0].t.length || a[1] - b[1]).map(x => x[0]);
    $("#pall").style.display = "none";
    $("#pres").innerHTML = hit.length ? `<div class="syms">${hit.slice(0, 12).map(btn).join("")}</div>` :
      `<div class="card">${emptyBox(T("web.561"))}</div>`;
    bind();
  };
  q.onkeydown = e => { if (e.key === "Enter") { const f = $("#pres [data-go]"); if (f) f.click(); } };
};

/* ---------- 找文件 ---------- */
const FS = {mode: "name", type: "all", scope: "", sort: "rank", system: false, q: "", refreshed: false};
const FS_ICON = {folder: "folder", doc: "fdoc", image: "img", video: "fvid", audio: "fmus", zip: "fzip", exe: "fexe", other: "fany"};
const FS_TYPES = [["all", T("web.562")], ["folder", T("web.563")], ["doc", T("web.564")], ["image", T("web.565")], ["video", T("web.566")], ["audio", T("web.567")], ["zip", T("web.568")], ["exe", T("web.569")]];
const FS_CTYPES = [["all", T("web.570"), ""], ["word", "Word", ".doc .docx .wps .rtf .odt"], ["excel", "Excel", ".xls .xlsx .et .csv .ods"],
  ["ppt", "PPT", ".ppt .pptx .dps .odp"], ["pdf", "PDF", ".pdf"], ["text", T("web.571"), ".txt .md .log .ini .json .xml .htm .html .py .js .c .cpp .java .sql .bat .ps1 .srt"]];
function fsMark(text, words) {
  let h = esc(text);
  words.filter(w => w.length && !/[\\]/.test(w)).forEach(w => {
    const re = new RegExp(w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "ig");
    h = h.replace(re, m => `<mark>${m}</mark>`);
  });
  return h;
}
const RUNNABLE = /\.(exe|msi|bat|cmd|com|ps1|vbs|js|lnk|scr|reg)$/i;
async function fsOpen(path, dir) {
  if (!dir && RUNNABLE.test(path) && !await confirmBox(T("web.572"), T("web.573", esc(path)), T("web.574"))) return;
  const r = await api(dir ? "reveal" : "fs_open", path, true);
  if (r && r.ok === false) toast(r.msg);
}
VIEWS.search = async function () {
  page(T("web.575", svg("search"), esc(FS.q)));
  const q = $("#fq");
  const words = () => q.value.trim().split(/\s+/).filter(Boolean);
  const kindIcon = k => `<span class="fic k-${k}">${svg(FS_ICON[k] || "fany")}</span>`;
  const row = (x, snip) => T("web.576", esc(x.path), x.dir ? 1 : "", kindIcon(x.kind), fsMark(x.name, words()), snip ? `<div class="snip">${fsMark(x.snippet, words())}</div>` : "", esc(x.path), x.size_text || "", x.mtime_text || "", rv(x.path), esc(x.path), x.dir ? 1 : "");
  const bindRows = () => {
    document.querySelectorAll("#fres .fp:not([data-done])").forEach(e => { e.dataset.done = 1; fitMiddle(e, e.dataset.p); e.title = e.dataset.p; });
    document.querySelectorAll("#fres [data-o]:not([data-b])").forEach(b => { b.dataset.b = 1; b.onclick = e => { e.stopPropagation(); fsOpen(b.dataset.o, !!b.dataset.d); }; });
    document.querySelectorAll("#fres .frow:not([data-b])").forEach(r => { r.dataset.b = 1; r.ondblclick = () => fsOpen(r.dataset.open, !!r.dataset.dir); });
  };
  /* 范围：所有盘 / 每个盘 / 自己输文件夹 */
  const st0 = await api("fs_status");
  const drives = (await api("fs_drives")) || [];
  $("#fscope").innerHTML = T("web.578", drives.map(d => T("web.577", d, d)).join(""));
  if (FS.scope && ![...$("#fscope").options].some(o => o.value === FS.scope)) $("#fscope").insertAdjacentHTML("beforeend", `<option value="${esc(FS.scope)}">${esc(FS.scope)}</option>`);
  $("#fscope").value = FS.scope; $("#fsort").value = FS.sort; $("#fsys").checked = FS.system;
  const drawTypes = () => {
    $("#fmode").querySelectorAll("a").forEach(a => a.classList.toggle("on", a.dataset.m === FS.mode));
    const list = FS.mode === "name" ? FS_TYPES : FS_CTYPES;
    if (!list.some(t => t[0] === FS.type)) FS.type = "all";
    $("#ftypes").innerHTML = list.map(t => `<a data-t="${t[0]}" class="${FS.type === t[0] ? "on" : ""}">${t[1]}</a>`).join("");
    $("#ftypes").querySelectorAll("a").forEach(a => a.onclick = () => { FS.type = a.dataset.t; drawTypes(); if (FS.mode === "name") runName(); });
    q.placeholder = FS.mode === "name" ? T("web.579") : T("web.580");
    $("#fsort").style.display = FS.mode === "name" ? "" : "none";
  };
  const opts = () => ({type: FS.mode === "name" ? FS.type : "all", scope: FS.scope, sort: FS.sort, system: FS.system,
    exts: FS.mode === "content" && FS.type !== "all" ? FS_CTYPES.find(t => t[0] === FS.type)[2].split(" ") : null});
  const tips = () => T("web.581");
  const bindTips = () => document.querySelectorAll("[data-try]").forEach(a => a.onclick = () => { q.value = a.dataset.try; run(); });
  let seq = 0;
  async function runName() {
    const my = ++seq;
    FS.q = q.value;
    if (!words().length && FS.type === "all" && !FS.scope) { $("#fres").innerHTML = tips(); bindTips(); return; }
    const r = await api("fs_search", q.value, opts());
    if (my !== seq) return;
    if (!r.ready) { $("#fres").innerHTML = ""; return; }
    $("#fres").innerHTML = r.items.length ? T("web.585", r.more ? T("web.582") : "", r.total.toLocaleString(), r.total > r.items.length ? T("web.583", r.items.length) : "", FS.sort !== "rank" && r.total > 5000 ? T("web.584") : "", r.ms, r.items.map(x => row(x)).join("")) : `<div class="card">${emptyBox(T("web.586"))}</div>`;
    bindRows();
  }
  async function runContent() {
    FS.q = q.value;
    if (!words().length) { $("#fres").innerHTML = tips(); bindTips(); return; }
    $("#fres").innerHTML = T("web.587");
    let n = 0;
    const poll = async () => {
      const r = await api("fs_content_live");
      if (r.items.length) { $("#fcl").insertAdjacentHTML("beforeend", r.items.map(x => row(x, true)).join("")); bindRows(); }
      n = r.count; const c = $("#fcc"); if (c) c.textContent = T("web.588", n);
    };
    const t = setInterval(poll, 700);
    let r;
    try { r = await busy(T("web.589"), () => api("fs_content", q.value, opts()), {partial: true}); }
    finally { clearInterval(t); }
    await poll();
    const c = $("#fcc");
    if (!r || r.ok === false) { if (c) c.textContent = (r && r.msg) || T("web.590"); return; }
    if (c) c.textContent = r.stopped ? T("web.591", r.count) : T("web.592", r.files.toLocaleString(), r.count);
    if (!r.count) $("#fcl").innerHTML = `<div class="card">${emptyBox(T("web.593"))}</div>`;
  }
  let tmr;
  const run = () => FS.mode === "name" ? runName() : runContent();
  q.oninput = () => { if (FS.mode !== "name") return; clearTimeout(tmr); tmr = setTimeout(runName, 120); };
  q.onkeydown = e => { if (e.key === "Enter") { FS.mode === "name" ? runName() : runContent(); } };
  $("#fmode").querySelectorAll("a").forEach(a => a.onclick = () => { FS.mode = a.dataset.m; FS.type = "all"; drawTypes();
    if (FS.mode === "name") runName(); else { $("#fres").innerHTML = words().length ? T("web.594") : tips(); bindTips(); } q.focus(); });
  $("#fscope").onchange = async () => {
    let v = $("#fscope").value;
    if (v === "?") {
      const ok = await confirmBox(T("web.595"), T("web.596"), T("web.1"));
      v = ok ? ($("#fdir").value || "").trim().replace(/[\\/]+$/, "") : "";
      if (v && ![...$("#fscope").options].some(o => o.value === v)) $("#fscope").insertAdjacentHTML("beforeend", `<option value="${esc(v)}">${esc(v)}</option>`);
      $("#fscope").value = v;
    }
    FS.scope = v; if (FS.mode === "name") runName();
  };
  $("#fsort").onchange = () => { FS.sort = $("#fsort").value; runName(); };
  $("#fsys").onchange = () => { FS.system = $("#fsys").checked; if (FS.mode === "name") runName(); };
  drawTypes();
  /* 文件列表：第一次打开时在后台列一遍（有旧的先用旧的） */
  const showStatus = s => {
    const fast = s.admin ? "" : T("web.597");
    $("#fst").innerHTML = s.building ? T("web.600", esc(s.note || T("web.598")), s.progress.toLocaleString(), s.ready ? T("web.599") : fast) :
      s.error ? T("web.601", esc(s.error)) : s.ready ? T("web.602", s.count.toLocaleString(), s.built) : "";
  };
  showStatus(st0);
  if (!FS.refreshed || !st0.ready) { FS.refreshed = true; await api("fs_build"); }
  const watch = async () => {
    if (state.page !== "search") return;
    const s = await api("fs_status");
    if (state.page !== "search") return;
    showStatus(s);
    if (s.building) setTimeout(watch, 600);
    else if (FS.mode === "name") runName();
  };
  watch();
  if (FS.mode === "name") runName(); else { $("#fres").innerHTML = tips(); bindTips(); }
  q.focus();
};

/* ---------- 各类小毛病修复（通用页面） ---------- */
function fixPage(pid, title, sub) {
  return async function () {
    page(T("web.603", title, sub));
    const list = await busy(T("web.604"), () => api("qf_page", pid));
    const box = $("#qfs");
    const icon = s => s === "ok" ? `<i class="qi ok">✓</i>` : s === "bad" ? `<i class="qi bad">!</i>` : `<i class="qi info">i</i>`;
    const needAdmin = c => c.admin && state.info.admin === false && c.can_fix && c.problem;
    const blockMsg = c => c.blocked || (needAdmin(c) ? T("web.605") : "");
    const render = c => {
      const input = c.input === "file" ? T("web.607", c.arg ? esc(c.arg) : T("web.606"))
        : c.input === "usb" && (c.choices || []).length ? T("web.608", c.choices.map(x => `<option value="${x.drive}" ${x.drive === c.arg ? "selected" : ""}>${esc(x.label)}</option>`).join("")) : "";
      return T("web.614", c.problem ? "has" : "", c.id, c.id, esc(c.title), c.admin && !state.info.admin ? T("web.266") : "", c.problem ? T("web.609") : c.lines.some(l => l.s === "ok") ? T("web.610") : "", c.undo ? T("web.611") : "", esc(c.when), input, c.lines.map(l => `<div class="ql ${l.s}">${icon(l.s)}<span>${esc(l.t)}</span></div>`).join(""), c.opts.length ? `<div class="qopts">${c.opts.map(o => `<label class="qo ${o.disabled ? "dim" : ""}"><input type="${o.radio ? "radio" : "checkbox"}" ${o.radio ? `name="r-${c.id}"` : ""} data-opt="${esc(o.id)}" ${o.on ? "checked" : ""} ${o.disabled ? "disabled" : ""}><span>${esc(o.label)}${o.note ? `<em>${esc(o.note)}</em>` : ""}</span></label>`).join("")}</div>` : "", c.copy ? T("web.612") : "", c.links.map(([k, t]) => `<button class="btn ghost sm" data-link="${k}">${esc(t)}</button>`).join(""), c.can_fix && !needAdmin(c) ? `<button class="btn sm" data-fix>${esc(c.fix_label)}</button>` : "", blockMsg(c) ? `<div class="qblock"><i>!</i><span>${esc(blockMsg(c))}</span>${c.blocked_admin || needAdmin(c) ? T("web.613") : ""}</div>` : "");
    };
    const bind = (el, c) => {
      const re = async arg => { const n = await busy(T("web.604"), () => api("qf_check", c.id, arg === undefined ? c.arg : arg)); el.outerHTML = render(n); const ne = $("#qf-" + c.id); bind(ne, n); return ne; };
      el.querySelector("[data-recheck]").onclick = () => re();
      const ad = el.querySelector("[data-admin]"); if (ad) ad.onclick = async () => { const r = await api("relaunch_admin"); if (r && !r.ok) toast(r.msg, 5000); };
      el.querySelectorAll("[data-link]").forEach(b => b.onclick = async () => {
        if (b.dataset.link.startsWith("go:")) { go(b.dataset.link.slice(3)); return; }
        const r = await api("open_settings", b.dataset.link); if (!r.ok) toast(r.msg, 4000); });
      const cp = el.querySelector("[data-copyinfo]"); if (cp) cp.onclick = async () => toast(await copyText(c.copy) ? T("web.615") : T("web.616"), 3000);
      el.querySelectorAll("[data-pick]").forEach(b => b.onclick = async () => {
        const p = b.dataset.pick === "f" ? (await api("pick_files") || [])[0] : await api("pick_folder");
        if (p) re(p);
      });
      const u = el.querySelector("[data-usb]"); if (u) u.onchange = () => re(u.value);
      const opts = () => [...el.querySelectorAll("[data-opt]:checked")].map(x => x.dataset.opt);
      const f = el.querySelector("[data-fix]");
      if (f) f.onclick = async () => {
        const chosen = opts();
        if (c.opts.length && !chosen.length) { toast(T("web.617"), 3000); return; }
        const labels = c.opts.filter(o => chosen.includes(o.id)).map(o => o.label);
        if (!await confirmBox(c.title, labels.length ? T("web.618", labels.map(l => `<li>${esc(l)}</li>`).join("")) : T("web.619", esc(c.fix_label)), c.fix_label)) return;
        const r = await busy(T("web.620") + c.fix_label, () => api("qf_fix", c.id, chosen, c.arg));
        if (r.ok && r.msg.includes("\n")) await confirmBox(T("web.621"), `<pre class="qpre">${esc(r.msg)}</pre>`, T("web.622"), {noCancel: true});
        else toast(r.ok ? r.msg : T("web.623") + r.msg, 7000);
        await re();
      };
      const ud = el.querySelector("[data-undo]");
      if (ud) ud.onclick = async () => {
        if (!await confirmBox(T("web.253"), T("web.624", esc(c.title)), T("web.253"))) return;
        const r = await api("qf_undo", c.id); toast(r.msg, 5000); await re();
      };
    };
    box.innerHTML = list.map(render).join("");
    list.forEach(c => bind($("#qf-" + c.id), c));
    if (state.focus) { const el = $("#qf-" + state.focus); if (el) { el.scrollIntoView({block: "start"}); el.classList.add("flash"); } }
  };
}
VIEWS.pcfix = fixPage("pcfix", T("web.17"), T("web.625"));
VIEWS.kbfix = fixPage("kbfix", T("web.19"), T("web.626"));
VIEWS.lanfix = fixPage("lanfix", T("web.21"), T("web.627"));
VIEWS.btfix = fixPage("btfix", T("web.23"), T("web.628"));
VIEWS.usbfix = fixPage("usbfix", T("web.25"), T("web.629"));
VIEWS.sysset = fixPage("sysset", T("web.31"), T("web.630"));
VIEWS.pcinfo = fixPage("pcinfo", T("web.33"), T("web.631"));
VIEWS.slowpc = fixPage("slowpc", T("web.35"), T("web.632"));
VIEWS.imclean = fixPage("imclean", T("web.37"), T("web.633"));
VIEWS.desktop = fixPage("desktop", T("web.39"), T("web.634"));
VIEWS.speedtest = fixPage("speedtest", T("web.41"), T("web.635"));
VIEWS.shuttimer = fixPage("shuttimer", T("web.43"), T("web.636"));
VIEWS.popup = fixPage("popup", T("web.45"), T("web.637"));
VIEWS.datasafe = fixPage("datasafe", T("web.27"), T("web.638"));

/* ---------- WiFi 密码与热点 ---------- */
async function copyText(t) {
  try { await navigator.clipboard.writeText(t); return true; } catch (e) {
    const ta = document.createElement("textarea"); ta.value = t; document.body.appendChild(ta); ta.select();
    const ok = document.execCommand("copy"); ta.remove(); return ok; }
}
VIEWS.wifi = async function () {
  page(T("web.639"));
  let st = null, filter = "";
  const qrBox = (title, svgText, tip) => confirmBox(title, `<div class="qrbox">${svgText}</div><p class="muted small" style="text-align:center">${tip}</p>`, T("web.640"), {noCancel: true});
  const showPw = async (name, el) => {
    const r = await api("wifi_password", name);
    if (!r.ok) { toast(r.msg, 5000); return; }
    el.textContent = r.password || T("web.641"); el.classList.add("shown");
  };
  const doQr = async (name, ssid) => {
    const r = await api("wifi_qr", name);
    if (!r.ok) { toast(r.msg, 5000); return; }
    qrBox(T("web.642", esc(ssid)), r.svg, T("web.643"));
  };
  const doCopy = async name => {
    const r = await api("wifi_password", name);
    if (!r.ok) { toast(r.msg, 5000); return; }
    toast(await copyText(r.password) ? T("web.644") : T("web.645"), 4000);
  };
  const tags = w => [w.current ? T("web.647", w.signal != null ? T("web.646") + w.signal + "%" : "") : "",
    !w.has_pw ? T("web.648") : w.enterprise ? T("web.649") : "",
    w.last && !w.current ? T("web.650", w.last) : "", w.old ? T("web.651") : ""].join("");
  const drawList = () => {
    const xs = st.wifi.filter(w => !filter || w.ssid.toLowerCase().includes(filter));
    $("#wfList").innerHTML = T("web.657", st.wifi.length, esc(filter), xs.length ? `<div class="list">${xs.map(w => `<div class="item"><input type="checkbox" data-wf="${esc(w.name)}" ${w.current ? T("web.652") : ""}>
        <div class="grow"><div class="t">${esc(w.ssid)} ${tags(w)}</div>
        ${w.has_pw && !w.enterprise ? T("web.653", esc(w.name)) : ""}</div>
        <div class="row" style="gap:6px">${w.has_pw && !w.enterprise ? T("web.654", esc(w.name), esc(w.name)) : ""}
        ${!w.enterprise ? T("web.655", esc(w.name)) : ""}</div></div>`).join("")}</div>`
        : emptyBox(st.has_wifi ? T("web.366") : T("web.656")));
    $("#wfQ").oninput = e => { filter = e.target.value.trim().toLowerCase(); drawList(); const q = $("#wfQ"); q.focus(); q.setSelectionRange(q.value.length, q.value.length); };
    document.querySelectorAll("[data-see]").forEach(b => b.onclick = () => showPw(b.dataset.see, document.querySelector(`[data-pwfor="${CSS.escape(b.dataset.see)}"]`)));
    document.querySelectorAll("[data-copy]").forEach(b => b.onclick = () => doCopy(b.dataset.copy));
    document.querySelectorAll("[data-qr]").forEach(b => b.onclick = () => doQr(b.dataset.qr, st.wifi.find(w => w.name === b.dataset.qr).ssid));
    document.querySelectorAll("[data-wf]").forEach(c => c.onchange = upd);
    upd();
  };
  const sel = () => [...document.querySelectorAll("[data-wf]:checked")].map(c => c.dataset.wf);
  const upd = () => { const n = sel().length; $("#wfSel").textContent = n ? T("web.658", n) : T("web.659"); $("#wfForget").disabled = !n; };
  const drawTop = () => {
    const c = st.wifi.find(w => w.current);
    $("#wfTop").firstElementChild.innerHTML = c ? T("web.663", esc(c.ssid), c.signal != null ? T("web.660") + c.signal + "% · " : "", c.auth_text, c.has_pw ? `<div class="pw big" id="curPw">••••••••</div>` : T("web.661"), c.has_pw ? T("web.662") : "")
      : T("web.667", st.current ? esc(st.current.ssid) : T("web.664"), st.has_wifi ? T("web.665") : T("web.666"));
    if (c) {
      if ($("#curSee")) $("#curSee").onclick = () => showPw(c.name, $("#curPw"));
      if ($("#curCopy")) $("#curCopy").onclick = () => doCopy(c.name);
      $("#curQr").onclick = () => doQr(c.name, c.ssid);
    }
  };
  const drawGone = () => {
    $("#wfGone").innerHTML = st.forgotten.length ? T("web.669", st.forgotten.map(f => T("web.668", esc(f.name), f.time, esc(f.name))).join("")) : "";
    document.querySelectorAll("[data-back]").forEach(b => b.onclick = async () => { const r = await api("wifi_restore", b.dataset.back); toast(r.msg, 4000); load(); });
  };
  const drawHot = async () => {
    const h = await api("hotspot_status");
    const box = $("#wfHot");
    if (!h.ok) { box.innerHTML = T("web.670", esc(h.why)); return; }
    box.innerHTML = T("web.674", h.on ? "checked" : "", esc(h.ssid), h.on ? T("web.671", h.clients, h.max) : T("web.672"), h.svg && h.on ? T("web.673", h.svg) : "");
    $("#hotSee").onclick = () => { $("#hotPw").textContent = h.password; };
    $("#hotOn").onchange = async e => {
      const r = await busy(e.target.checked ? T("web.675") : T("web.676"), () => api("hotspot_set", e.target.checked));
      toast(r.ok ? r.msg : T("web.623") + r.msg, 5000); drawHot();
    };
    $("#hotEdit").onclick = async () => {
      if (!await confirmBox(T("web.677"), T("web.678", esc(h.ssid), esc(h.password || "")), T("web.679"))) return;
      const r = await api("hotspot_config", document.getElementById("hn").value, document.getElementById("hp").value);
      toast(r.msg, 4000); drawHot();
    };
  };
  const load = async () => {
    st = await api("wifi_status");
    $("#wfAdmin").innerHTML = st.need_admin && !st.admin ? T("web.680") : "";
    drawTop(); drawList(); drawGone();
  };
  $("#wfOld").onclick = () => { let n = 0; document.querySelectorAll("[data-wf]").forEach(c => { const w = st.wifi.find(x => x.name === c.dataset.wf); if (w && w.old && !w.current) { c.checked = true; n++; } }); upd(); toast(n ? T("web.681", n) : T("web.682"), 3000); };
  $("#wfForget").onclick = async () => {
    const names = sel();
    if (!await confirmBox(T("web.683"), T("web.685", names.length, names.slice(0, 12).map(n => `<li>${esc(n)}</li>`).join(""), names.length > 12 ? T("web.684", names.length) : ""), T("web.686"))) return;
    const r = await api("wifi_forget", names);
    toast(T("web.687", r.done.length) + (r.errors.length ? T("web.688") + r.errors.join(T("web.689")) : ""), 5000); load();
  };
  await load(); drawHot();
};

/* ---------- C盘搬家 ---------- */
VIEWS.cmove = async function () {
  page(T("web.690"));
  let data = null;
  const groups = [["known", T("web.691"), T("web.692")], ["app", T("web.693"), T("web.694")], ["big", T("web.695"), T("web.696")]];
  const sel = () => [...document.querySelectorAll("[data-cm]:checked")].map(c => c.dataset.cm);
  const update = () => {
    const ids = sel(), it = data.items.filter(i => ids.includes(i.id));
    const sum = it.reduce((a, i) => a + i.size, 0);
    $("#cmSel").textContent = ids.length ? T("web.697", ids.length, fmtSize(sum)) : T("web.698");
    $("#cmGo").disabled = !ids.length || !$("#cmTo") || !$("#cmTo").value;
  };
  const draw = () => {
    const c = data.c, used = c.total - c.free, pct = c.total ? Math.round(used / c.total * 100) : 0;
    $("#cmHead").innerHTML = T("web.702", c.free < 15 * 2 ** 30 ? "red-t" : "muted", c.free_text, c.total_text, pct, pct > 85 ? "hot" : "", data.targets.length ? T("web.700", data.targets.map(t => T("web.699", t.drive, t.drive === data.best ? "selected" : "", t.drive, t.free_text)).join(""), data.best, data.best) : T("web.701"));
    const row = i => T("web.703", i.blocked ? "dim" : "", esc(i.id), i.selected && !i.blocked ? "checked" : "", i.blocked ? "disabled" : "", esc(i.name), i.files.toLocaleString(), esc(i.path), esc(i.desc), i.blocked ? `<div class="d red-t">${esc(i.blocked)}</div>` : i.note ? `<div class="d amb-t">${esc(i.note)}</div>` : "", rv(i.path, true), i.size_text);
    $("#cmList").innerHTML = groups.map(([k, t, tip]) => { const xs = data.items.filter(i => i.kind === k);
      return xs.length ? `<div class="card"><div class="row" style="margin-bottom:6px"><b>${t}</b><span class="muted small" style="margin-left:10px">${tip}</span></div><div class="list">${xs.map(row).join("")}</div></div>` : ""; }).join("") ||
      `<div class="card">${emptyBox(T("web.704"))}</div>`;
    $("#cmMoved").innerHTML = data.moved.length ? T("web.706", data.moved.map(m => T("web.705", esc(m.name), fmtSize(m.size), m.time, esc(m.src), esc(m.dst), rv(m.dst, true), m.id)).join("")) : "";
    document.querySelectorAll("[data-cm]").forEach(c => c.onchange = update);
    if ($("#cmTo")) $("#cmTo").onchange = update;
    document.querySelectorAll("[data-undo]").forEach(b => b.onclick = async () => {
      const m = data.moved.find(x => x.id === b.dataset.undo);
      if (!await confirmBox(T("web.707"), T("web.708", esc(m.name), fmtSize(m.size), esc(m.dst), esc(m.src)), T("web.709"))) return;
      const r = await busy(T("web.710"), () => api("cmove_undo", m.id), {partial: true});
      toast(r.msg, 6000); scan();
    });
    update();
  };
  const scan = async () => {
    const r = await busy(T("web.711"), () => api("cmove_scan"), {partial: true});
    if (!r || r.stopped) { $("#cmHead").innerHTML = T("web.712"); return; }
    data = r; draw();
  };
  $("#cmRescan").onclick = scan;
  $("#cmGo").onclick = async () => {
    const ids = sel(), it = data.items.filter(i => ids.includes(i.id)), to = $("#cmTo").value;
    if (!await confirmBox(T("web.713"), T("web.715", it.length, to, fmtSize(it.reduce((a, i) => a + i.size, 0)), it.map(i => T("web.714", esc(i.name), i.size_text)).join("")), T("web.713"))) return;
    const r = await busy(T("web.716"), () => api("cmove_run", ids, to), {partial: true});
    const msg = [...r.done, ...r.errors.map(e => T("web.717") + e)];
    await confirmBox(r.stopped ? T("web.10") : r.errors.length ? T("web.718") : T("web.719"), `<ul class="promise">${msg.map(m => `<li>${esc(m)}</li>`).join("") || T("web.720")}</ul>`, T("web.622"));
    scan();
  };
  scan();
};

VIEWS.undelete = async function () {
  page(T("web.721"));
  const ds = await api("undel_drives");
  let drive = null, cur = null, shown = false;
  const fsName = d => d.mode === "raw" ? T("web.722") : d.fs || T("web.723");
  $("#udDrives").innerHTML = ds.drives.map(d => T("web.726", d.drive, d.ok ? "" : "disabled", d.drive, d.usb ? T("web.724") : "", esc(fsName(d)), d.ok ? "" : T("web.725"))).join("");
  const bar = t => `<div class="warnbar" style="margin-top:10px">${t}</div>`;
  document.querySelectorAll("[name=udd]").forEach(r => r.onchange = () => {
    drive = r.value; cur = ds.drives.find(x => x.drive === drive); $("#udScan").disabled = false;
    $("#udScan").textContent = cur.mode === "raw" ? T("web.727") : T("web.728");
    $("#udWarn").innerHTML = (cur.mode === "raw" ? bar(T("web.729", drive)) : "") +
      (cur.ssd ? bar(T("web.730", drive)) : "") +
      (cur.system ? bar(T("web.731")) : "") +
      (cur.usb && !cur.ssd && cur.mode !== "raw" ? T("web.732") : "") +
      (ds.admin ? "" : bar(T("web.733")));
  });
  let kind = "", q = "", good = false, noise = false;
  const list = async () => {
    const r = await api("undel_items", q, kind, good, noise);
    const tag = x => x.state === "good" ? (x.check === true ? T("web.734") : cur.ssd ? T("web.735") : T("web.736")) : x.state === "part" ? T("web.737", Math.round(x.ow * 100)) :
      `<span class="tag gry">${x.wiped ? (cur.ssd ? T("web.738") : T("web.739")) : T("web.740")}</span>`;
    const when = x => !x.mtime ? "" : (x.carved ? T("web.741") : T("web.742")) + new Date(x.mtime * 1000).toLocaleString(LOCALE, {hour12: false});
    $("#udList").innerHTML = r.items.length ? `<div class="list">${r.items.map(x => `<label class="item ${x.state === "lost" ? "dim" : ""}"><input type="checkbox" data-ud="${x.id}" ${x.state === "lost" ? "disabled" : ""}>
      <div class="grow"><div class="t">${esc(x.name)} ${tag(x)}${x.bin ? T("web.743") : ""}${x.carved ? T("web.744") : ""}</div>
      <div class="d">${x.carved ? T("web.745") : T("web.746") + esc(x.folder)}${when(x)}${x.guess ? T("web.747") : ""}</div></div><div class="r">${fmtSize(x.size)}</div></label>`).join("")}</div>
      ${r.total > r.items.length ? T("web.748", r.total.toLocaleString(), r.items.length) : ""}` : emptyBox(q || kind ? T("web.749") : T("web.750"));
    $("#udCount").textContent = T("web.751", r.total.toLocaleString()) + (r.hidden_noise ? T("web.752", r.hidden_noise.toLocaleString()) : "");
    const upd = () => { const n = document.querySelectorAll("[data-ud]:checked").length; $("#udGo").disabled = !n; $("#udSel").textContent = n ? T("web.658", n) : ""; };
    document.querySelectorAll("[data-ud]").forEach(c => c.onchange = upd); upd();
  };
  const show = () => {
    if (shown) return; shown = true;
    const kinds = ["", T("web.565"), T("web.564"), T("web.566"), T("web.567"), T("web.568"), T("web.753")];
    const canCarve = cur.mode === "fat" || cur.mode === "raw";
    $("#udRes").innerHTML = T("web.755", drive, kinds.map(k => `<a data-k="${k}" class="${k === kind ? "on" : ""}">${k || T("web.562")}</a>`).join(""), canCarve ? T("web.754", drive) : "");
    document.querySelectorAll("#udKind a").forEach(a => a.onclick = () => { kind = a.dataset.k; document.querySelectorAll("#udKind a").forEach(b => b.classList.toggle("on", b === a)); list(); });
    let t; $("#udQ").oninput = () => { clearTimeout(t); t = setTimeout(() => { q = $("#udQ").value.trim(); list(); }, 250); };
    $("#udGood").onchange = () => { good = $("#udGood").checked; list(); };
    $("#udNoise").onchange = () => { noise = $("#udNoise").checked; list(); };
    if ($("#udCarve")) $("#udCarve").onclick = carve;
    $("#udGo").onclick = recover;
  };
  const carve = async () => {
    const r = await busy(T("web.756", drive), () => api("undel_carve", drive), {partial: true});
    if (!r.ok) { if (!shown) $("#udRes").innerHTML = `<div class="card">${emptyBox(r.msg)}</div>`; else toast(r.msg, 6000); return; }
    show();
    toast(r.count ? T("web.758", r.count, r.stopped_early ? T("web.757") : "") : T("web.759"), 5000);
    list();
  };
  const recover = async () => {
    const ids = [...document.querySelectorAll("[data-ud]:checked")].map(c => +c.dataset.ud);
    const other = ds.drives.filter(d => d.drive !== drive && d.mode !== "raw" && d.fs).sort((a, b) => a.system - b.system);
    if (!other.length) { toast(T("web.760"), 6000); return; }
    const ok = await confirmBox(T("web.761"), T("web.763", ids.length, drive, other.map(d => T("web.762", d.drive, d.drive)).join("")), T("web.764"));
    if (!ok) return;
    const dest = $("#udTo").value;
    const r = await busy(T("web.765"), () => api("undel_recover", ids, dest), {partial: true});
    if (!r.ok) { toast(r.msg, 6000); return; }
    if (await confirmBox(r.fail.length ? T("web.766") : T("web.767"), T("web.768", r.done.length, fmtSize(r.size), esc(r.dest), r.fail.length ? `<ul class="promise">${r.fail.map(f => `<li>${esc(f)}</li>`).join("")}</ul>` : ""), T("web.769"))) api("reveal", r.dest, true);
  };
  $("#udScan").onclick = async () => {
    shown = false; $("#udRes").innerHTML = "";
    if (cur.mode === "raw") return carve();
    const r = await busy(T("web.770", drive), () => api("undel_scan", drive), {partial: true});
    if (!r.ok) {
      $("#udRes").innerHTML = `<div class="card">${emptyBox(r.msg)}${cur.mode === "fat" && !r.stopped ? T("web.771") : ""}</div>`;
      if ($("#udCarve0")) $("#udCarve0").onclick = carve;
      return;
    }
    show(); list();
  };
};

VIEWS.disk = function () {
  const root = (state.info.profile || "C:").slice(0, 2) + "\\";
  page(T("web.772", esc(root)));
  $("#dpick").onclick = async () => { const d = await api("pick_folder"); if (d) $("#dpath").value = d; };
  $("#dgo").onclick = async () => {
    const r = await busy(T("web.773"), () => api("disk_scan", $("#dpath").value.trim(), parseFloat($("#dmin").value) || 100));
    const top = r.root.replace(/\\$/, "") || r.root;
    let tab = "usage", crumbs = [top], rows = r.children, dived = false;   // dived：从“占用排行”点“看里面”进来的，给个明显的返回
    const LV = {clean: ["grn", T("web.use.lv_clean")], look: ["amb", T("web.use.lv_look")], keep: ["red", T("web.use.lv_keep")]};
    const usage = u => `<div class="use-head ${u.odd.length || u.blocked ? "odd" : ""}"><b>${u.odd.length ? T("web.use.odd", u.odd.length, u.odd.map(o => T("web.use.one", esc(o.name), o.size_text)).join(T("web.use.sep")), u.odd_text) : T("web.use.fine")}</b>
        ${u.odd.map(o => `<div class="d"><a data-into="${esc(o.path)}">${esc(o.path)}</a> · ${o.size_text} · ${esc(o.why)}</div>`).join("")}
        <div class="d">${u.clean ? T("web.use.clean", u.clean_text) + " · " : ""}${T("web.use.safe")}</div>${u.blocked ? `<div class="d need-admin">${T("web.use.blocked", u.blocked)} <button class="btn sm" data-admin>${T("web.use.admin")}</button></div>` : ""}</div>` +
      u.items.map(x => `<div class="use-row"><span class="rk">${x.rank || ""}</span><div class="grow">
        <div class="t">${esc(x.name)}${x.level ? `<span class="tag ${LV[x.level][0]}">${LV[x.level][1]}</span>` : ""}${x.known ? "" : `<span class="tag gry">${T("web.use.unknown")}</span>`}</div>
        ${x.parts.length ? `<div class="d">${T("web.use.mainly", x.parts.map(p => `${esc(p.name)} ${p.size_text}`).join(T("web.use.sep")))}</div>` : ""}
        <div class="d">${esc(x.advice)}</div>${x.path ? `<div class="d path" title="${esc(x.paths.join("\n"))}">${esc(x.path)}${x.paths.length > 1 ? T("web.use.more", x.paths.length) : ""}</div>` : ""}</div>
        <span class="meter"><i style="width:${Math.max(0.5, Math.min(100, 100 * x.size / u.items[0].size))}%"></i></span><span class="sz">${x.size_text}<small>${x.pct}%</small></span>
        <span class="acts">${x.path && !/\.sys$/i.test(x.path) ? `<button class="btn sm ghost" data-into="${esc(x.path)}">${T("web.use.in")}</button>` : ""}${x.go ? `<button class="btn sm" data-goto="${x.go}">${T("web.use.go")}</button>` : ""}</span></div>`).join("");
    const tabs = () => T("web.774", tab === "tree" ? "on" : "", tab === "big" ? "on" : "", r.big.length, tab === "empty" ? "on" : "", r.empty.length, tab === "usage" ? "on" : "");
    const draw = () => {
      let body = "";
      if (tab === "usage") body = usage(r.usage);
      else if (tab === "tree") {
        body = (dived ? `<a class="use-back" data-back>${T("web.use.back")}</a>` : "") + `<div class="crumb">` + crumbs.map((c, i) => `<a data-cr="${i}">${esc(i ? c.split("\\").pop() : c)}</a>`).join(" › ") + `</div>` +
          (rows.length ? rows.map((x, i) => `<div class="bar-row ${x.has_kids ? "click" : ""}" data-i="${i}"><span class="nm" title="${esc(x.path)}">${x.has_kids ? svg("folder") : ""}${esc(x.name)}</span>
            <span class="meter"><i style="width:${Math.max(0.5, x.pct)}%"></i></span><span class="sz">${x.size_text}</span><span class="pc">${x.pct}%</span>${rv(x.path, x.has_kids)}</div>`).join("") : emptyBox(T("web.775")));
      } else if (tab === "big") {
        body = r.big.length ? `<div class="list">` + r.big.map((b, i) => b.system ?
          T("web.776", esc(b.path.split("\\").pop()), esc(b.path), rv(b.path), b.size_text) :
          `<label class="item"><input type="checkbox" data-b="${i}"><div class="grow"><div class="t">${esc(b.path.split("\\").pop())}</div><div class="d">${esc(b.path)}</div></div>${rv(b.path)}<div class="r">${b.size_text}</div></label>`).join("") +
          T("web.777") : emptyBox(T("web.778"));
      } else {
        body = r.empty.length ? `<div class="list">` + r.empty.map((p, i) => `<label class="item"><input type="checkbox" data-e="${i}" checked><div class="grow"><div class="t">${esc(p.split("\\").pop())}</div><div class="d">${esc(p)}</div></div>${rv(p)}</label>`).join("") +
          T("web.779") : emptyBox(T("web.780"));
      }
      $("#dres").innerHTML = T("web.781", r.size_text, r.files, tabs(), body);
      document.querySelectorAll("#dseg a").forEach(a => a.onclick = () => { dived = false; tab = a.dataset.t; draw(); });
      const bk = $("#dres [data-back]"); if (bk) bk.onclick = () => { dived = false; tab = "usage"; draw(); };
      const ad = $("#dres [data-admin]"); if (ad) ad.onclick = async () => { const x = await api("relaunch_admin"); if (x && !x.ok) toast(x.msg, 5000); };
      document.querySelectorAll("#dres [data-goto]").forEach(b => b.onclick = async () => {
        const g = b.dataset.goto;
        if (g.startsWith("settings:")) { const r = await api("open_settings", g.slice(9)); if (r && !r.ok) toast(r.msg, 6000); }
        else go(g);
      });
      document.querySelectorAll("#dres [data-into]").forEach(b => b.onclick = async () => {
        // 从最上层一级级走到这个文件夹，上面的路径才能点回去
        crumbs = [top]; b.dataset.into.slice(top.length).split("\\").filter(Boolean).forEach(n => crumbs.push(crumbs[crumbs.length - 1] + "\\" + n));
        rows = await api("disk_children", crumbs[crumbs.length - 1]); dived = true; tab = "tree"; draw();
      });
      document.querySelectorAll("[data-cr]").forEach(a => a.onclick = async () => {
        crumbs = crumbs.slice(0, +a.dataset.cr + 1); rows = await api("disk_children", crumbs[crumbs.length - 1]); draw();
      });
      document.querySelectorAll(".bar-row.click").forEach(el => el.onclick = async () => {
        const x = rows[+el.dataset.i]; crumbs.push(x.path); rows = await api("disk_children", x.path); draw();
      });
      const bsel = () => [...document.querySelectorAll("[data-b]:checked")].map(c => r.big[+c.dataset.b].path);
      document.querySelectorAll("[data-b]").forEach(c => c.onchange = () => $("#brm").disabled = !bsel().length);
      if ($("#brm")) $("#brm").onclick = async () => {
        const ps = bsel();
        if (!await confirmBox(T("web.782"), T("web.783", ps.length), T("web.782"))) return;
        const x = await busy(T("web.784"), () => api("disk_recycle", ps));
        toast(T("web.785", x.done, x.freed_text) + (x.errors.length ? T("web.786", x.errors.length) : ""), 4000);
        r.big = r.big.filter(b => !ps.includes(b.path) || x.errors.some(e => e.startsWith(b.path)));
        r.size_text = x.size_text; r.files = x.files; r.usage = x.usage; rows = await api("disk_children", crumbs[crumbs.length - 1]); draw();
      };
      if ($("#erm")) $("#erm").onclick = async () => {
        const ps = [...document.querySelectorAll("[data-e]:checked")].map(c => r.empty[+c.dataset.e]);
        const x = await busy(T("web.787"), () => api("disk_remove_empty", ps));
        toast(T("web.788", x.done) + (x.errors.length ? T("web.789", x.errors.length) : ""), 4000);
        r.empty = r.empty.filter(p => !ps.includes(p)); draw();
      };
    };
    draw();
  };
  if (state.focus === "scan") $("#dgo").click();
};

VIEWS.dupfile = function () {
  const fp = folderPicker([state.info.documents, state.info.profile + "\\Downloads", state.info.profile + "\\Desktop"].filter(Boolean));
  page(T("web.791", fp.html, emptyBox(T("web.790"))));
  fp.bind();
  let keep = {};
  $("#scan").onclick = async () => {
    const r = await busy(T("web.792"), () => api("dup_scan", fp.list, Math.max(0, parseFloat($("#minkb").value) || 0)));
    keep = {};
    $("#sel").textContent = r.groups.length ? T("web.793", r.groups.length, r.total_text) : "";
    $("#go").disabled = !r.groups.length;
    $("#res").innerHTML = r.groups.length ? r.groups.map(g => {
      keep[g.id] = g.files.find(f => f.keep).path;
      return T("web.794", g.files.length, g.size_text, g.crc, g.wasted_text) +
        g.files.map(f => T("web.795", g.id, g.id, esc(f.path), f.keep ? "checked" : "", esc(f.path), f.mtime, rv(f.path))).join("") + "</div>";
    }).join("") : emptyBox(T("web.796"));
    document.querySelectorAll("[data-g]").forEach(x => x.onchange = () => keep[x.dataset.g] = x.value);
  };
  $("#go").onclick = async () => {
    if (!await confirmBox(T("web.797"), T("web.798"), T("web.799"))) return;
    const r = await busy(T("web.174"), () => api("dup_remove", keep));
    toast(T("web.800", r.removed, r.freed_text) + (r.errors.length ? T("web.786", r.errors.length) : ""));
    $("#scan").click();
  };
};

VIEWS.dupimg = function () {
  const fp = folderPicker([state.info.pictures].filter(Boolean));
  page(T("web.801", fp.html, `<div class="card">${emptyBox(T("web.790"))}</div>`));
  fp.bind();
  let rm = {}, groups = [];
  const count = () => {
    const n = Object.values(rm).reduce((s, v) => s + v.size, 0);
    $("#go").disabled = !n; $("#go").textContent = n ? T("web.802", n) : T("web.803");
  };
  const paint = gid => document.querySelectorAll(`.ic-card[data-g="${gid}"]`).forEach(x => {
    const del = rm[gid].has(x.dataset.p);
    x.classList.toggle("del", del); x.classList.toggle("keep", !del);
    x.querySelector(".tag").textContent = x.dataset.best ? T("web.804") : "";
  });
  const card = g => {
    const title = g.kind === "same" ? T("web.805", g.images.length)
      : T("web.806", g.images.length);
    return T("web.807", g.id, title, g.images.map(i => `<div class="ic-card" data-g="${g.id}" data-p="${esc(i.path)}" ${i.keep ? 'data-best="1"' : ""} title="${esc(i.path)}">
        <img src="${i.thumb}" alt=""><div class="m"><div><span class="tag"></span><b>${i.dim}</b> · ${i.size_text}</div><div class="muted">${esc(i.path.split("\\").pop())}</div></div>${rv(i.path)}</div>`).join(""));
  };
  $("#scan").onclick = async () => {
    /* 边扫边出：每秒取一次新找到的组，直接加到页面上 */
    $("#res").innerHTML = T("web.808");
    $("#sel").textContent = ""; $("#go").disabled = true;
    let polling = true;
    const poll = async () => {
      while (polling) {
        try {
          const x = await api("img_live");
          if (!polling) break;
          for (const g of x.groups) {
            rm[g.id] = new Set(g.images.filter(i => i.remove).map(i => i.path));
            const old = document.querySelector(`#liveList [data-gid="${g.id}"]`);
            if (old) old.outerHTML = card(g); else $("#liveList").insertAdjacentHTML("beforeend", card(g));
            paint(g.id);
          }
          if (x.count) $("#liveHead").innerHTML = T("web.809", x.count, x.same, x.count - x.same);
        } catch (e) {}
        await new Promise(ok => setTimeout(ok, 1000));
      }
    };
    poll();
    let r;
    try { r = await busy(T("web.810"), () => api("img_scan", fp.list, +$("#th").value), { partial: true }); }
    finally { polling = false; }
    groups = r.groups; rm = {};
    const nsame = r.groups.filter(g => g.kind === "same").length;
    $("#sel").textContent = (r.stopped ? T("web.811") : "") + (r.groups.length ? T("web.812", nsame, r.total_text, r.groups.length - nsame) : "");
    $("#res").innerHTML = r.groups.length ? r.groups.map(g => {
      rm[g.id] = new Set(g.images.filter(i => i.remove).map(i => i.path));
      return card(g);
    }).join("") : `<div class="card">${emptyBox(r.stopped ? T("web.813") : T("web.814"))}</div>`;
    r.groups.forEach(g => paint(g.id));
    count();
    document.querySelectorAll(".ic-card").forEach(c => c.ondblclick = async () => {
      const x = await api("open_image", c.dataset.p); if (!x.ok) toast(x.msg);
    });
    document.querySelectorAll(".ic-card").forEach(c => c.onclick = () => {
      const s = rm[c.dataset.g], g = groups.find(x => String(x.id) === c.dataset.g);
      if (s.has(c.dataset.p)) s.delete(c.dataset.p);
      else if (s.size + 1 >= g.images.length) { toast(T("web.815")); return; }
      else s.add(c.dataset.p);
      paint(c.dataset.g); count();
    });
  };
  $("#go").onclick = async () => {
    const send = {}; let n = 0;
    for (const [g, s] of Object.entries(rm)) if (s.size) { send[g] = [...s]; n += s.size; }
    if (!await confirmBox(T("web.816"), T("web.817", n), T("web.799"))) return;
    const r = await busy(T("web.174"), () => api("img_remove", send));
    toast(T("web.818", r.removed, r.freed_text) + (r.errors.length ? T("web.789", r.errors.length) : ""), 4000);
    $("#scan").click();
  };
};

VIEWS.shred = function () {
  const list = [];
  page(T("web.819"));
  const draw = () => {
    $("#plist").innerHTML = list.map((p, i) => T("web.820", esc(p), rv(p), i)).join("");
    document.querySelectorAll("[data-rm]").forEach(a => a.onclick = () => { list.splice(+a.dataset.rm, 1); draw(); });
    $("#sel").textContent = list.length ? T("web.821", list.length) : ""; $("#go").disabled = !list.length;
  };
  const add = async kind => {
    let ps = kind === "f" ? await api("pick_files") : [await api("pick_folder")];
    ps = (ps || []).filter(Boolean);
    if (!ps.length) { const p = prompt(T("web.822")); if (p) ps = [p]; }
    ps.forEach(p => { if (!list.includes(p)) list.push(p); }); draw();
  };
  $("#addF").onclick = () => add("f"); $("#addD").onclick = () => add("d");
  $("#go").onclick = async () => {
    if (!await confirmBox(T("web.823"), T("web.824", list.map(p => `<div class="p">${esc(p)}</div>`).join("")), T("web.823"))) return;
    const r = await busy(T("web.825"), () => api("shred", list, +$("#passes").value));
    toast(T("web.826", r.files, r.bytes_text) + (r.refused.length ? T("web.827", r.refused.length) : "") + (r.errors.length ? T("web.786", r.errors.length) : ""), 4500);
    list.length = 0; draw();
  };
  draw();
};

VIEWS.backup = async function () {
  const r = await api("backups");
  page(T("web.830", r.quarantine, r.quarantine ? "" : "disabled", r.backups.length ? `<div class="list">` + r.backups.map(b => T("web.828", esc(b.name), b.time, esc(b.file))).join("") + "</div>" : emptyBox(T("web.829")), esc(state.info.data_dir)));
  const q = $("#qr"); if (q) q.onclick = async () => { const x = await busy(T("web.831"), () => api("quarantine_restore")); toast(T("web.832", x.restored)); VIEWS.backup(); };
  document.querySelectorAll("[data-rs]").forEach(b => b.onclick = async () => {
    if (!await confirmBox(T("web.833"), T("web.834"), T("web.835"))) return;
    const x = await busy(T("web.836"), () => api("restore", b.dataset.rs)); toast(x.error || T("web.837", x.restored));
  });
};

/* ---------- 设置（以后加设置项都放在这一页；设置存在“拂尘数据\设置.json”） ---------- */
VIEWS.settings = async function () {
  const g = await api("settings_get");
  const nameOf = c => (g.languages.find(l => l.code === c) || {name: c}).name;
  const cur = g.settings.language;
  const opts = [`<option value="auto" ${cur === "auto" ? "selected" : ""}>${esc(T("web.set.auto", nameOf(g.system)))}</option>`]
    .concat(g.languages.map(l => `<option value="${esc(l.code)}" ${cur === l.code ? "selected" : ""}>${esc(l.name)}</option>`));
  page(T("web.set.page", opts.join("")));
  $("#sLang").onchange = async e => {
    const r = await api("settings_set", {language: e.target.value});
    if (!r.restart) { toast(T("web.set.saved")); return; }
    if (!await confirmBox(T("web.set.restart_t"), T("web.set.restart_q"), T("web.set.restart_ok"))) { toast(T("web.set.later")); return; }
    toast(T("web.set.reopening"));
    const x = await api("restart");
    if (!x.ok) toast(x.msg);
    else if (x.reload) setTimeout(() => location.reload(), 2500);
  };
};
VIEWS.about = function () {
  page(T("web.841", esc(state.info.version), state.info.simulated ? T("web.838") : "Windows", state.info.admin ? T("web.839") : T("web.840")));
};

/* ---------- 启动 ---------- */
let booted = false;
async function boot() {
  if (booted) return; booted = true;
  try { state.info = await api("info"); } catch (e) { state.info = {}; }
  $("#sideFoot").innerHTML = T("web.843", esc(state.info.version || ""), state.info.simulated ? T("web.842") : "");
  if (state.info.admin === false) {
    const b = $("#banner");
    b.innerHTML = T("web.844");
    b.classList.remove("hidden");
    $("#btnAdmin").onclick = async () => {
      const r = await api("relaunch_admin");
      if (r && !r.ok) toast(r.msg);
    };
  }
  $("#greenLink").onclick = () => go("about");
  renderNav(); go(location.hash.slice(1) || "home");
}
window.addEventListener("pywebviewready", boot);
// 浏览器预览（没有 pywebview）时自己启动
setTimeout(() => { if (!window.pywebview) boot(); }, 600);
