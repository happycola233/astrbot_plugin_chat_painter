import { $, icon, esc, toast, attempt, confirmDialog, dialogActions } from "./ui.js";
import { form, mode, settingsValues } from "./settings.js";
import { tasks, results, gallery, usage } from "./pages.js";
import { imageList, observe, unobserve, detail, viewer, which } from "./artwork.js";

const api = window.AstrBotPluginView;
const view = $("view"),
  refresh = $("refresh"),
  tabs = $("tabs");
let prefs, snapshot, pending, resetTimer;
let tab = "tasks",
  filter = "all",
  query = "";
let dirty = false,
  saving = false,
  offline = false;
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function header() {
  const cfg = prefs.values;
  const state = $("state");
  state.textContent = offline
    ? "连接中断"
    : cfg.enabled
      ? cfg.mode === "images"
        ? "Images"
        : "Responses"
      : "未开启";
  state.classList.toggle("enabled", !offline && cfg.enabled);
  state.classList.toggle("offline", offline);
  const meter = $("meter");
  meter.hidden = false;
  meter.innerHTML = `${icon("coins")}<span>今日 ${snapshot.today} / ${cfg.total_limit} 张</span>`;
  meter.title = "查看用量";
  tabs.hidden = false;
  for (const btn of tabs.querySelectorAll("[role=tab]")) {
    const selected = btn.dataset.tab === tab;
    btn.setAttribute("aria-selected", String(selected));
    btn.tabIndex = selected ? 0 : -1;
  }
  view.setAttribute("aria-labelledby", "tab-" + tab);
}

function renderList() {
  const out = results(snapshot, filter, query);
  const container = $("task-results");
  const focused = $("filters").contains(document.activeElement);
  $("filters").innerHTML = out.tools;
  if (focused) $("filters").querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
  unobserve(container);
  container.innerHTML = out.body;
  observe(container);
}

function render() {
  header();
  unobserve(view);
  view.innerHTML = tab === "settings" ? form(prefs) : { tasks, gallery, usage }[tab](snapshot, prefs);
  if (tab === "settings") mode();
  if (tab === "tasks") {
    $("query").value = query;
    renderList();
  }
  observe(view);
}

// Server pages use a creation-time cursor. New jobs must not remove older pages
// when someone refreshes after pressing "load more".
function combine(data, older) {
  if (!snapshot) return data;
  if (older) return { ...data, jobs: [...snapshot.jobs, ...data.jobs] };
  if (!data.jobs.length || !data.more || snapshot.jobs.length <= 25) return data;
  const extra = snapshot.jobs.filter((j) => j.created < data.jobs.at(-1).created);
  return { ...data, jobs: [...data.jobs, ...extra], more: snapshot.more };
}

async function read(reason) {
  const older = reason === "more";
  const manual = reason === "manual";
  const before = older ? snapshot.jobs.at(-1)?.created : 0;
  const previous = prefs;
  const [data, settings] = await Promise.all([
    api.apiGet("summary", { before }),
    !prefs || (manual && !dirty && !saving) ? api.apiGet("settings") : null,
  ]);
  // Edits may have started or finished while the request was in flight.
  const next = combine(data, older);
  const changed = JSON.stringify(next) !== JSON.stringify(snapshot);
  snapshot = next;
  if (settings && !dirty && !saving && prefs === previous) prefs = settings;
  const newSettings = JSON.stringify(previous) !== JSON.stringify(prefs);
  offline = false;
  if ((changed && tab !== "settings") || newSettings) {
    const input = $("query");
    const cursor =
      input && document.activeElement === input ? [input.selectionStart, input.selectionEnd] : null;
    const top = window.scrollY;
    render();
    if (cursor && $("query")) {
      $("query").focus({ preventScroll: true });
      $("query").setSelectionRange(...cursor);
    }
    if (older) window.scrollTo(0, top);
  } else {
    header();
    if (manual) observe(view);
  }
  view.setAttribute("aria-busy", "false");
}

function connectionIssue(error) {
  offline = true;
  if (snapshot) {
    header();
    return;
  }
  $("state").textContent = "连接失败";
  view.setAttribute("aria-busy", "false");
  view.innerHTML = `<div class="empty card">${icon("alert")}<strong>暂时无法读取绘图任务</strong>
    <p>${esc(error.message || "请检查 AstrBot 是否在线。")}</p>
    <button class="btn tonal" data-do="refresh">${icon("refresh")}重新连接</button></div>`;
}

async function load(reason) {
  if (pending && reason === "auto") return;
  // Serialize a manual refresh and a paging request even when an auto refresh is outstanding.
  const request = pending ? pending.catch(() => {}).then(() => read(reason)) : read(reason);
  pending = request;
  try {
    await request;
  } catch (error) {
    connectionIssue(error);
    throw error;
  } finally {
    if (pending === request) pending = null;
  }
}

// A quick local response can complete before the very first paint.
// Keep the animation visible for a full turn, without delaying data updates.
function refreshNow() {
  if (refresh.disabled) return;
  clearTimeout(resetTimer);
  if (offline && $("toast").classList.contains("bad")) $("toast").hidden = true;
  refresh.classList.remove("success", "failed");
  refresh.innerHTML = icon("refresh");
  refresh.setAttribute("aria-busy", "true");
  $("feedback").textContent = "正在刷新";
  return attempt(refresh, async () => {
    const cycle = wait(560);
    let ok = false;
    try {
      await load("manual");
      ok = true;
    } finally {
      await cycle;
      refresh.setAttribute("aria-busy", "false");
      refresh.classList.add(ok ? "success" : "failed");
      refresh.innerHTML = icon(ok ? "check" : "alert");
      $("feedback").textContent = ok ? (dirty ? "任务已刷新，已保留未保存的设置" : "已刷新") : "刷新失败";
      resetTimer = setTimeout(
        () => {
          refresh.classList.remove("success", "failed");
          refresh.innerHTML = icon("refresh");
        },
        ok ? 1050 : 2000,
      );
    }
  });
}

async function switchTab(next) {
  if (next === tab || saving || !snapshot) return;
  if (dirty && !(await confirmDialog("离开设置", "尚未保存的修改会丢失。", "放弃更改"))) return;
  dirty = false;
  tab = next;
  render();
  $("tab-" + tab).focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

tabs.addEventListener("keydown", (e) => {
  const list = Array.from(tabs.children);
  const i = list.indexOf(e.target);
  const to = {
    ArrowLeft: (i + list.length - 1) % list.length,
    ArrowRight: (i + 1) % list.length,
    Home: 0,
    End: list.length - 1,
  }[e.key];
  if (to === undefined || i < 0) return;
  e.preventDefault();
  list[to].click();
});

$("dialog").addEventListener("close", () => unobserve($("dialog")));
$("dialog").addEventListener("keydown", (e) => {
  if (!$("canvas") || !["ArrowLeft", "ArrowRight"].includes(e.key)) return;
  e.preventDefault();
  const [left, right] = $("dialog-foot").querySelectorAll("[data-step]");
  (e.key === "ArrowLeft" ? left : right)?.click();
});

function openPicture(data) {
  const list = imageList(snapshot.jobs);
  const fromDetail = Boolean(data.zoom) || $("canvas")?.dataset.detail === "true";
  const selected = data.step ?? data.original;
  const pair =
    selected !== undefined
      ? list[Number(selected)]
      : list.find(([j, f]) => j.id === data.id && f.index === Number(data.zoom ?? data.photo));
  if (!pair) throw new Error("图片已过期，请刷新任务。");
  viewer(list, ...pair, fromDetail, data.original !== undefined);
}

async function resume(id) {
  const j = snapshot.jobs.find((j) => j.id === id);
  if (
    !(await confirmDialog(
      "确认还没有收到图片",
      `将把已有成图发回${which(j)}，不会重新画图。${j.seen ? "" : "补看会消耗对话模型额度。"}请先确认 QQ 没有收到这批图。`,
      "确认交付",
    ))
  ) {
    detail(j, snapshot.labels);
    return;
  }
  await api.apiPost("resume", { id, updated: j.updated, confirmed: true });
  toast("已提交");
  await load("update");
}

document.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (!btn || btn.disabled || (btn.type === "submit" && btn.form)) return;
  const d = btn.dataset,
    action = d.do;
  if (dialogActions[action]) return dialogActions[action]();
  if (action === "refresh") return refreshNow();
  if (!snapshot || saving) return;
  if (d.tab) return switchTab(d.tab);
  if (action === "more") return attempt(btn, () => load("more"));
  if (action === "filter") {
    filter = d.value;
    renderList();
    return;
  }
  attempt(null, async () => {
    if (d.open)
      return detail(
        snapshot.jobs.find((j) => j.id === d.open),
        snapshot.labels,
      );
    if (d.photo || d.zoom || d.step || d.original) return openPicture(d);
    if (d.resume) return resume(d.resume);
    if (action === "discard") {
      dirty = false;
      render();
      toast("已放弃未保存的更改");
    }
    if (d.reset) {
      $("config").elements[d.reset].value = prefs.prompts[d.reset];
      changes();
      toast("已恢复默认内容，保存后生效");
    }
  });
});

function changes() {
  dirty = true;
  $("changes").textContent = "更改尚未保存";
  $("config").querySelector("[data-do=discard]").disabled = false;
  mode();
}
view.addEventListener("input", (e) => {
  if (e.target.id === "query") {
    query = e.target.value;
    renderList();
  }
  if (tab === "settings") changes();
});
view.addEventListener("submit", (e) => {
  e.preventDefault();
  if (saving) return;
  const config = e.target;
  attempt(e.submitter, async () => {
    const values = settingsValues(config, prefs);
    saving = true;
    config.inert = true;
    $("changes").textContent = "正在保存…";
    try {
      prefs = await api.apiPost("save", { values });
      dirty = false;
      const expanded = [...config.querySelectorAll("details")].map((el) => el.open);
      render();
      $("config")
        .querySelectorAll("details")
        .forEach((el, i) => (el.open = !!expanded[i]));
      toast("设置已保存");
    } finally {
      saving = false;
      config.inert = false;
      if (dirty) $("changes").textContent = "更改尚未保存";
    }
  });
});

await attempt(null, async () => {
  try {
    await api.ready();
  } catch (error) {
    connectionIssue(error);
    return;
  }
  await load("initial");
});
setInterval(() => {
  if (
    !snapshot ||
    document.hidden ||
    $("dialog").open ||
    tab !== "tasks" ||
    view.contains(document.activeElement) ||
    window.scrollY > 80
  )
    return;
  // Keep the last usable snapshot when offline. Only explicit retries show a toast.
  load("auto").catch(() => {});
}, 8000);
