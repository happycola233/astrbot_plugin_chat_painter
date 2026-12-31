import { $, esc, icon, fullTime, openDialog } from "./ui.js";

const api = window.AstrBotPluginView;
const cache = new Map();
const loading = new Map();
export const waiting = ["review_failed", "uncertain", "undelivered"];
export const active = ["queued", "drawing", "reviewing", "sending"];
export const via = (j) => (j.mode === "images" ? "Images" : "Responses");
export const original = (j) => j.request || j.prompts[0] || "图片消息";
export const caption = (j, f) => f.caption || original(j);
export const which = (j) => (j.chat.split(":")[1] === "GroupMessage" ? "群 " + j.chat.split(":")[2] : "私聊");
export const attention = (j) => waiting.includes(j.state) || ["failed", "partial"].includes(j.state);
export function badge(j, labels) {
  const tone =
    j.state === "sent"
      ? "ok"
      : waiting.includes(j.state) || j.state === "partial"
        ? "warn"
        : j.state === "failed"
          ? "bad"
          : j.state === "cancelled"
            ? "muted-state"
            : "live";
  return `<span class="badge ${tone}">${esc(labels[j.state] || j.state)}</span>`;
}

// A QQ reply can place the second generated picture first. Do not renumber API file IDs.
export function ordered(j) {
  const rank = new Map(j.order.map((index, position) => [index, position]));
  return [...j.files].sort(
    (a, b) => (rank.get(a.index) ?? j.order.length) - (rank.get(b.index) ?? j.order.length),
  );
}
export const imageList = (jobs) =>
  jobs.flatMap((j) =>
    ordered(j)
      .filter((f) => !f.expired || !f.preview_expired)
      .map((f) => [j, f]),
  );

export function preview(j, f) {
  if (!f && j.preview_key)
    return `<img alt="绘制中" data-job="${esc(j.id)}" data-index="0" data-progress="${esc(j.preview_key)}">`;
  if (f?.preview_expired)
    return f.expired ? '<span class="fine">已过期</span>' : '<span class="fine">仅原图</span>';
  if (!f) return icon(active.includes(j.state) ? "refresh" : "image");
  return `<img alt="${esc(caption(j, f))}" data-job="${esc(j.id)}" data-index="${Number(f.index)}">`;
}

function fetchPreview({ job: id, index, progress }) {
  const key = [id, index, progress].join("/");
  if (cache.has(key)) return Promise.resolve(cache.get(key));
  if (!loading.has(key)) {
    const task = api
      .apiGet("picture", { id, index })
      .then(({ src }) => {
        if (!progress) {
          if (cache.size >= 36) cache.delete(cache.keys().next().value);
          cache.set(key, src);
        }
        return src;
      })
      .finally(() => loading.delete(key));
    loading.set(key, task);
  }
  return loading.get(key);
}

const observer = new IntersectionObserver(
  (entries) => {
    for (const { target: img, isIntersecting } of entries) {
      if (!isIntersecting || !img.isConnected) continue;
      observer.unobserve(img);
      fetchPreview(img.dataset)
        .then((src) => {
          if (img.isConnected) img.src = src;
        })
        .catch(() => {
          if (!img.isConnected || img.hidden) return;
          img.hidden = true;
          const error = document.createElement("span");
          error.className = "preview-error";
          error.textContent = "预览失败";
          img.after(error);
        });
    }
  },
  { rootMargin: "160px" },
);

export function observe(root) {
  for (const img of root.querySelectorAll("img[data-job]:not([src])")) {
    if (img.hidden) {
      if (img.nextElementSibling?.classList.contains("preview-error")) img.nextElementSibling.remove();
      img.hidden = false;
    }
    observer.observe(img);
  }
}
export function unobserve(root) {
  for (const img of root.querySelectorAll("img[data-job]")) observer.unobserve(img);
}

function openArtwork(options) {
  const dialog = $("dialog");
  unobserve(dialog);
  openDialog(options);
  $("dialog-body").scrollTop = 0;
  // Replacing a focused thumbnail or arrow while the dialog is open loses keyboard focus.
  if (!dialog.contains(document.activeElement)) {
    dialog.querySelector("[data-do=close-dialog]").focus({ preventScroll: true });
  }
}

const row = (label, val) =>
  val || val === 0 || val === false
    ? `<dt>${esc(label)}</dt><dd>${esc(typeof val === "boolean" ? (val ? "是" : "否") : val)}</dd>`
    : "";

function reply(j) {
  if (!j.text) return "";
  // The reply markers are generation indexes, whereas the viewer sees the delivery order.
  const text = esc(j.text)
    .replaceAll("[分段]", "\n")
    .replace(/\[图\s*(\d{1,5})\]/g, (raw, index) => {
      const position = j.order.indexOf(j.files[Number(index) - 1]?.index);
      return position < 0 ? raw : `<span class="photo-ref">${icon("image")}图 ${position + 1}</span>`;
    });
  return `<section class="reply"><h3>${j.receipt ? "看图回复" : "待发送的回复"}</h3><p>${text}</p></section>`;
}

function requestData(j) {
  const p = j.params;
  return `<details class="request-data"><summary>绘图请求与上游返回</summary><dl>${
    row("生图模型", p.model) +
    row("请求分辨率", p.size) +
    row("请求画质", p.quality) +
    row("画面规划", p.complexity) +
    row("输出格式", p.output_format) +
    row("审核强度", p.moderation) +
    row("背景", p.background) +
    row("压缩值", p.output_compression) +
    row("原图细节", p.input_fidelity) +
    row("原生操作", p.action) +
    row("文生图返回方式", p.response_format) +
    row("流式", p.stream) +
    row("中间预览", p.partial_images) +
    row("保存编辑会话", p.store) +
    row("蒙版编号", j.mask_slot) +
    row("GIF 帧数", p.frame_count) +
    row("帧时长（毫秒）", p.frame_duration_ms) +
    j.prompts.map((prompt, i) => row("请求 " + (i + 1), prompt)).join("") +
    j.files
      .map(
        (f) =>
          row("生成图 " + f.index + " · 模型", f.reported_model) +
          row("返回画质", f.reported_quality) +
          row("返回规划强度", f.reported_complexity) +
          row("返回背景", f.reported_background) +
          row("实际格式", f.ext || f.reported_format) +
          row("改写后", f.revised) +
          row("调用 ID", f.call),
      )
      .join("") +
    row("模型原文", j.text) +
    row("任务 ID", j.id)
  }</dl></details>`;
}

export function detail(j, labels) {
  const seen = j.seen === "native" ? "同一轮看图并作答" : j.seen === "vision" ? "整批回看后作答" : "尚未确认";
  const act =
    waiting.includes(j.state) &&
    j.files.length > 0 &&
    j.files.length <= 3 &&
    !j.receipt &&
    j.files.every((f) => !f.expired && (j.seen || !f.preview_expired));
  const photos = ordered(j)
    .map((f) => {
      const pos = j.order.indexOf(f.index),
        stale = f.expired && f.preview_expired;
      const title = pos < 0 ? "生成图 " + f.index : "QQ 第 " + (pos + 1) + " 张";
      return `<div><button class="art" data-zoom="${f.index}" data-id="${esc(j.id)}"
      aria-label="查看${title}" ${stale ? "disabled" : ""}>${stale ? "图片已过期" : preview(j, f)}</button>
      <p>${title}</p><small>${f.width} × ${f.height}${f.expired ? " · 原图已过期" : ""}</small>
      ${f.caption ? `<p class="caption">${esc(f.caption)}</p>` : ""}</div>`;
    })
    .join("");
  openArtwork({
    title: "任务详情",
    wide: true,
    body: `<div class="meta">${badge(j, labels)}<span>${esc(fullTime(j.created))}</span>
      <span>${esc(which(j))} · ${esc(j.uid)}</span></div>
      <p class="request">${esc(original(j))}</p>
      ${j.error ? `<p class="error">${esc(j.error)}</p>` : ""}
      ${photos ? `<div class="previews">${photos}</div>` : ""}
      ${reply(j)}<dl>${
        row("看图方式", seen) +
        row("对话模型", j.provider) +
        row("绘图方式", via(j) + (j.parents.length ? " · 改图" : "")) +
        row("发送方", j.linked ? "读空气" : "聊天生图") +
        row("本次请求", j.number ? "#" + j.number : "") +
        row("接着哪条画", j.resume_from ? "#" + j.resume_from : "") +
        row("QQ 回执", j.receipt || "未确认") +
        row("发图顺序", j.order.map((n) => "生成图 " + n).join(" → ")) +
        row("参考图", j.parents.map((p) => p.avatar ? p.avatar + "的头像" : p.label || "图 " + p.slot).join("、")) +
        row("占用额度", j.units + " 张")
      }</dl>${requestData(j)}`,
    foot: act
      ? `<button class="btn primary" data-resume="${esc(j.id)}">${j.seen ? "交付已有成图" : "补看后交付"}</button>`
      : "",
  });
  observe($("dialog"));
}

export function viewer(list, j, f, fromDetail = false, full = false) {
  const pos = list.findIndex(([job, file]) => job.id === j.id && file.index === f.index);
  if (pos < 0) throw new Error("这张图片已过期。");
  const originalSize = full || f.preview_expired;
  const step = (i, dir, label) => `<button class="btn icon" aria-label="${label}" data-step="${i}"
      ${i < 0 || i >= list.length ? "disabled" : ""}>${icon(dir)}</button>`;
  const id = esc(j.id);
  openArtwork({
    title: originalSize ? "原图" : f.expired ? "看图副本" : "作品预览",
    wide: true,
    body: `<div class="canvas" id="canvas" data-at="${pos}" data-detail="${fromDetail}">
        <img class="full" id="full" alt="${esc(caption(j, f))}">
      </div>
      <p class="canvas-caption">${esc(caption(j, f))}</p>
      <p class="fine">${f.width} × ${f.height} · ${esc(fullTime(j.created))}${f.expired ? " · 原图已过期" : ""}</p>`,
    foot: `<div class="pager left">${step(pos - 1, "left", "上一张")}${pos + 1} / ${list.length}${step(pos + 1, "right", "下一张")}</div>
      ${!originalSize && !f.expired ? `<button class="btn" data-original="${pos}">查看原图</button>` : ""}
      <button class="btn tonal" data-open="${id}">${fromDetail ? "返回任务" : "任务详情"}</button>`,
  });
  const img = $("full");
  img.hidden = true;
  img.before(Object.assign(document.createElement("span"), { className: "spin" }));
  const showError = () => {
    if (img.isConnected) $("canvas").textContent = "图片加载失败，请重新打开。";
  };
  const fetch = originalSize
    ? api.apiGet("picture", { id: j.id, index: f.index, size: "original" }).then((data) => data.src)
    : fetchPreview({ job: j.id, index: f.index });
  fetch
    .then((src) => {
      if (!img.isConnected) return;
      img.onload = () => {
        img.previousElementSibling?.remove();
        img.hidden = false;
      };
      img.onerror = showError;
      img.src = src;
    })
    .catch(showError);
}
