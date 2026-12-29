import { esc, icon, clock, dayName, dayLabel, empty, segmented, searchBox } from "./ui.js";
import {
  active,
  attention,
  badge,
  caption,
  imageList,
  original,
  ordered,
  preview,
  via,
  which,
} from "./artwork.js";

const when = (j) => dayName(j.created) + " " + clock(j.created);
const number = (n) => Number(n).toLocaleString("zh-CN");
const ruler = (n, max) =>
  `<div class="track"><i style="width:${Math.min(100, (n * 100) / Math.max(1, max))}%"></i></div>`;
const photo = (j, f) =>
  `<button class="art" data-photo="${f.index}" data-id="${esc(j.id)}" aria-label="预览${esc(caption(j, f))}">${preview(j, f)}</button>`;
const filters = { all: "全部", live: "进行中", hold: "需关注" };

function setup(prefs) {
  const cfg = prefs.values;
  if (!cfg.enabled)
    return ["开启聊天生图", "先选生图接口，填好允许使用的群和 QQ 号，再打开「开启 QQ 生图」。"];
  if (cfg.mode === "responses" && !prefs.native)
    return ["原生工具尚未接入", "请启用 GPT 联网 v1.4.0 或更新版，或改用独立 Images 接口。"];
  if (cfg.mode === "images" && !cfg.api_base && !cfg.provider)
    return ["选择图片接口", "可复用已有提供商的连接，或单独填写 API Base 和 API Key。"];
  if (!cfg.users.length)
    return ["还没有允许使用的人", "请在「使用范围」里填写 QQ 号。留空时任何人都不能发起生图。"];
  if (!cfg.private && !cfg.groups.length)
    return ["还没有开放的会话", "请填写允许使用的群号，或为已授权的用户开启私聊。"];
}

function panel(snapshot, prefs) {
  const art = imageList(snapshot.jobs)
    .filter(([, f]) => !f.preview_expired)
    .slice(0, 4);
  const cfg = prefs.values;
  return `<aside class="stacked">
    ${
      art.length
        ? `<section class="card">
      <div class="card-head"><h2>最近作品</h2><button class="link" data-tab="gallery">查看全部 ${icon("right")}</button></div>
      <div class="contact-sheet count-${art.length}">${art.map(([j, f]) => photo(j, f)).join("")}</div>
    </section>`
        : ""
    }
    <section class="card">
      <div class="card-head"><h2>今日额度</h2><button class="link" data-tab="usage">查看用量 ${icon("right")}</button></div>
      <div class="quota"><div class="line"><b>${number(snapshot.today)} <small>/ ${number(cfg.total_limit)} 张</small></b>
      <span class="fine">剩余 ${number(Math.max(0, cfg.total_limit - snapshot.today))} 张</span></div>
      ${ruler(snapshot.today, cfg.total_limit)}
      <p>每人 ${number(cfg.user_limit)} 张 · 每会话 ${number(cfg.chat_limit)} 张 · 每批最多 ${cfg.max_count} 张</p>${cfg.mode === "responses" ? "<p>原生请求会先预占一批额度，未调用生图时释放。</p>" : ""}</div>
    </section>
  </aside>`;
}

export function tasks(snapshot, prefs) {
  const issue = setup(prefs);
  return `${
    issue
      ? `<section class="intro card"><div><h2>${issue[0]}</h2><p>${issue[1]}</p></div>
    <button class="btn primary" data-tab="settings">去设置</button></section>`
      : ""
  }
    <div class="desk">
      <section class="stacked">
        <div class="toolbar">
          <div id="filters"></div>
          ${searchBox("query", "", "搜需求、群号或 QQ 号")}
        </div>
        <div id="task-results"></div>
      </section>
      ${panel(snapshot, prefs)}
    </div>`;
}

export function more(snapshot, label = "加载更早的任务") {
  return snapshot.more
    ? `<div class="more"><button class="btn" data-do="more">${icon("down")}${label}</button></div>`
    : "";
}

function taskRow(j, labels) {
  const inProgress = active.includes(j.state);
  const first = ordered(j)[0];
  const amount =
    inProgress && j.count > 1
      ? j.files.length + " / " + j.count + " 张"
      : j.files.length > 0
        ? j.files.length + " 张"
        : "";
  const method = [via(j), amount].filter(Boolean).join(" · ");
  return `<button class="job" data-open="${esc(j.id)}">
     <span class="mini${inProgress ? " drawing" : ""}">${preview(j, j.preview_key ? null : first)}</span>
     <span class="summary"><strong>${esc(original(j))}</strong>
       <small>${esc(which(j))} · ${esc(j.uid)} · ${esc(when(j))}</small>
     </span>
     <span class="method">${method}</span>${badge(j, labels)}${icon("right")}</button>`;
}

export function results(snapshot, filter, term) {
  const key = term.trim().toLowerCase();
  const all = snapshot.jobs.filter(
    (j) => !key || [original(j), which(j), j.uid].some((v) => String(v).toLowerCase().includes(key)),
  );
  const groups = { all, live: all.filter((j) => active.includes(j.state)), hold: all.filter(attention) };
  const list = groups[filter];
  const [title, hint] = key
    ? [
        "没找到匹配的任务",
        snapshot.more ? "已搜索当前列表，可以加载更早的任务。" : "换个关键词、群号或 QQ 号试试。",
      ]
    : filter === "hold"
      ? ["没有需要关注的任务", "待补看、待核对、未交付、部分送达或失败的任务会显示在这里。"]
      : filter === "live"
        ? ["没有正在处理的任务", "排队、绘图、看图和发送进度会显示在这里。"]
        : ["还没有绘图任务", "让已授权的用户试试「画一辆开往海边的小火车」。"];
  return {
    tools: segmented(
      "filter",
      Object.keys(filters).map((k) => [k, filters[k] + " " + groups[k].length]),
      filter,
      "筛选已加载任务",
    ),
    body: `${
      list.length
        ? `<div class="rows card">${list.map((j) => taskRow(j, snapshot.labels)).join("")}</div>`
        : `<div class="card">${empty(title, hint, key ? "search" : "image")}</div>`
    }
      ${snapshot.more ? `<p class="fine list-help">已加载 ${snapshot.jobs.length} 条，筛选与搜索仅限当前列表。</p>` : ""}
      ${more(snapshot)}`,
  };
}

export function gallery(snapshot, prefs) {
  const list = imageList(snapshot.jobs);
  const days = new Map();
  for (const [j, f] of list) {
    const day = dayName(j.created);
    if (!days.has(day)) days.set(day, []);
    days.get(day).push([j, f]);
  }
  const content = Array.from(
    days,
    ([day, items]) => `<section class="album"><div class="line">
    <h2>${esc(day)}</h2><span class="fine">${items.length} 张</span></div>
    <div class="gallery">${items
      .map(([j, f]) => {
        const pos = j.order.indexOf(f.index);
        const label =
          j.files.length > 1 ? (pos >= 0 ? "第 " + (pos + 1) + " 张" : "生成图 " + f.index) + " · " : "";
        return `<article>${photo(j, f)}<button data-open="${esc(j.id)}" class="photo-info" title="任务详情">
        <strong>${label}${esc(caption(j, f))}</strong>
        <small>${f.width} × ${f.height} · ${clock(j.created)}${f.expired ? " · 仅副本" : ""}</small>${icon("right")}
      </button></article>`;
      })
      .join("")}</div></section>`,
  ).join("");
  return `<div class="line"><p class="fine">原图保留 ${prefs.values.keep_days} 天 · 看图副本保留 ${prefs.values.preview_days} 天</p>
      <span class="fine">点图片放大，点标题看任务</span></div>
    ${content || `<div class="card">${empty("还没有可查看的作品", "收到的图片会按绘图日期排在这里。", "image")}</div>`}
    ${more(snapshot, "加载更早的作品")}`;
}

function tile(title, value, suffix, symbol, hint) {
  return `<section class="tile">${icon(symbol)}<h3>${title}</h3><strong>${number(value)}<small>${suffix}</small></strong>
    <p>${hint}</p></section>`;
}

function history(days) {
  if (!days.length) return empty("还没有用量记录", "首次绘图后，这里会显示每天占用的额度。", "chart");
  const maximum = Math.max(...days.map((d) => d.units), 1);
  const total = days.reduce((n, d) => n + d.units, 0);
  return `<div class="card-head"><h2>最近 30 天</h2><span class="fine">共占 ${number(total)} 张</span></div>
    <div class="log">
    <div class="day headings"><span>日期</span><span>占用额度</span><span>已交付 / 总批次</span><span>原生工具</span></div>
    ${days
      .map(
        (
          d,
        ) => `<div class="day"><span>${esc(dayLabel(d.day))}</span><div class="quantity">${ruler(d.units, maximum)}
      <strong>${number(d.units)} 张</strong></div><span>${number(d.sent)} / ${number(d.jobs)}</span>
      <span>${number(d.native)} 批</span></div>`,
      )
      .join("")}
    </div>`;
}

export function usage(snapshot, prefs) {
  const cfg = prefs.values;
  return `<div class="tiles limits">
    ${tile("今日已占", snapshot.today, "/ " + number(cfg.total_limit) + " 张", "coins", "还可用 " + number(Math.max(0, cfg.total_limit - snapshot.today)) + " 张")}
    ${tile("每人每天", cfg.user_limit, "张", "chat", "群聊和私聊共用")}
    ${tile("每个会话每天", cfg.chat_limit, "张", "news", "每个群或私聊单独计算")}
    ${tile("单批上限", cfg.max_count, "张", "image", "原生工具按上限预占")}
  </div><section class="card">${history(snapshot.days)}</section>
    <p class="fine">按服务器日期统计，只列出有任务的日期。原生工具尚未开画时，预占额度只计入「今日已占」。已交付包含部分送达。排队会预占额度，已发出的失败请求也可能计入。实际金额请查看上游账单。</p>`;
}
