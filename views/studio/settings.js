import { $, esc } from "./ui.js";

const split = (value) => [...new Set(value.split(/[\s,，、]+/).filter(Boolean))];

export function form(prefs) {
  const v = prefs.values;
  const constraints = ["max_pixels", "min_pixels", "max_edge", "max_ratio", "step"];
  const field = (k, title, tip = "", type = "text") => {
    const value = k === "provider" && (v.api_base || prefs.has_key) ? "" : v[k],
      common = `name="${k}" aria-label="${title}"`;
    let control = "";
    if (typeof value === "boolean")
      return `<label class="toggle"><input type="checkbox" ${common} ${value ? "checked" : ""}>${title}</label>`;
    if (k === "quality" || k === "complexity") {
      const levels = [
        ["", "不发送"],
        ["low", "低 · low"],
        ["medium", "中 · medium"],
        ["high", "高 · high"],
      ];
      if (k === "quality")
        levels.push(["xhigh", "超高 · xhigh"], ["max", "最高 · max"], ["auto", "自动 · auto"]);
      const custom = !levels.some(([id]) => id === value);
      levels.push(["@other", "其他值"]);
      control = `<select ${common} data-custom="${k}">${levels.map(([id, label]) => `<option value="${id}" ${(custom ? id === "@other" : value === id) ? "selected" : ""}>${label}</option>`).join("")}</select>`;
      return `<div><label class="field"><span>${title}</span>${control}</label><label class="field" id="extra-${k}" ${custom ? "" : "hidden"}><span>自定义值</span><input type="text" name="extra_${k}" placeholder="填写上游支持的值" value="${esc(custom ? value : "")}"></label></div>`;
    }
    if (Array.isArray(type))
      control = `<select ${common}>${type.map(([id, label]) => `<option value="${esc(id)}" ${value === id ? "selected" : ""}>${esc(label)}</option>`).join("")}</select>`;
    else if (k in prefs.prompts)
      control = `<textarea rows="5" ${common}>${esc(value || prefs.prompts[k])}</textarea><button type="button" class="link" data-reset="${k}">恢复默认</button>`;
    else if (k === "api_key")
      control = `<input type="password" autocomplete="new-password" ${common} placeholder="${prefs.has_key ? "已设置，留空保留" : "未设置"}">`;
    else if (constraints.includes(k))
      control = `<input type="number" min="${k === "step" ? 1 : 0}" max="24000000" ${common} placeholder="${k === "step" ? "1" : k === "max_pixels" ? "不启用" : "不限"}" value="${value || ""}">`;
    else if (typeof value === "number")
      control = `<input required type="number" min="${k === "timeout" ? 30 : 1}" max="${k === "max_count" ? 3 : k === "timeout" ? 1800 : k.endsWith("_days") ? 3650 : 1000000}" ${common} value="${value}">`;
    else
      control = `<input type="text" ${common} placeholder="${{ size: "由上游决定", quality: "由上游决定", complexity: "不发送此参数", model: "默认模型（如接口支持）" }[k] || ""}" value="${esc(Array.isArray(value) ? value.join("，") : value)}">`;
    return `<label class="field"><span>${title}</span>${control}${tip ? `<small>${tip}</small>` : ""}</label>`;
  };
  const providers = [...new Set([...prefs.providers, v.provider].filter(Boolean))];
  const omit = (entries) => [["", "不发送"], ...entries];
  const choices = (values) => omit(values.map((x) => [x, x]));
  const channel = (
    id,
    label,
    tip,
  ) => `<label class="route"><input type="radio" name="mode" value="${id}" ${v.mode === id ? "checked" : ""}>
    <span><strong>${label}</strong><small>${tip}</small></span></label>`;
  return `<form id="config" autocomplete="off"><div class="columns"><div>
    <section class="card section"><h2>调用方式</h2>
      <div class="routes" role="radiogroup" aria-label="调用方式">
        ${channel("images", "Images · 独立接口", "可单独选生图服务。后台逐张画，聊天不必等。")}
        ${channel("responses", "Responses · 原生工具", "对话模型直接画。能在同一轮看图和评价。")}
      </div>
      <div id="images">
        <p class="help">对话模型决定画什么，插件按张请求图片接口。全部画完后，模型再看一遍成图并回复。可用 Chat Completions 或 Responses 聊天。</p>
        ${field("provider", "图片接口连接", "可复用提供商的 API Base 和 API Key，也可给图片服务单独填写。", [["", "单独填写 API Base 和 API Key"], ...providers.map((p) => [p, "复用 · " + p])])}
        <div id="independent">
          ${field("api_base", "独立 API Base", "含版本路径，例如 https://api.openai.com/v1，不用加 /images/generations。")}
          ${field("api_key", "独立 API Key", "填写上面这个图片接口的密钥，和聊天接口可以不同。")}
        </div>
        ${prefs.has_key ? '<label id="clearKey" class="toggle"><input type="checkbox" name="clear">切换到复用提供商，并移除原独立连接</label>' : ""}
        <details class="more-options" ${v.download_hosts.length ? "open" : ""}><summary>图片下载与超时</summary>
          ${field("download_hosts", "允许下载成图的其他域名", "通常留空。仅当接口返回其他域名的临时图片链接时，填入可信域名，如 cdn.example.com。直接返回图片数据时不用填。")}
          ${field("timeout", "每张最长等待秒数", "范围 30–1800 秒。生成 4K 图可能要等几分钟，超时后不会自动补画。")}
        </details>
      </div>
      <div id="native">
        <p class="help">使用当前对话提供商的地址和密钥，由模型调用 image_generation。成图后已有最终回复就直接交付，只有图片时再看一次。生成期间同群可能需要等待。</p>
        <p class="muted">${prefs.native ? "GPT 联网已接入。" : "需要启用 GPT 联网 v1.4.0 或更新版。"}对话模型和渠道都要支持 Responses 原生生图。一次请求可能画多张并分别计费，无法逐张硬限制。</p>
      </div>
      ${field("model", "生图模型 ID", "填写上游提供的生图模型名。留空时由上游决定，需支持默认模型。")}
      ${field("edits", "支持改图和参考图")}
      <p class="muted" id="editHelp"></p>
      <div id="editStorage">
        ${field("allow_avatars", "允许使用 QQ 头像作为参考图")}
        <p class="muted">${prefs.avatar_support ? "例如「画我和 @小雨 的海边合照」。" : "需由读空气 v1.10.0 或更新版接管会话。"}选中的头像原图会发给图片上游。普通参考图和头像合计最多 3 张。</p>
        ${field("allow_group_context", "允许根据群聊上下文选人和选图")}
        <p class="muted">${prefs.group_context_support ? "例如「接着小雨刚才那张改」「帮她重试」。" : "需由读空气 v1.11.0 或更新版接管群聊。"}获授权的群友能使用本群其他人发的图片和作品，按本次请求人扣额度。另开头像参考后可按上下文选群友。选中的原图会上传图片服务，撤回无法收回已上传的内容。请先确认群友接受。</p>
        ${field("allow_mask", "允许上传编辑蒙版")}<p class="muted">用户需另附一张与原图同尺寸的 PNG，完全透明处表示要修改的区域。</p>
        ${field("edit_no_store", "改图时发送 store=false")}<p class="muted">开启后，改图时请求上游不保存编辑会话。关闭后不发送 store，是否保存由上游决定。</p></div>
    </section>
    <section class="card section"><h2>使用范围</h2><p class="scope" id="scope"></p>${field("enabled", "开启 QQ 生图")}
      ${field("groups", "允许的群", "填写群号，多个用逗号分开。留空时所有群都关闭。")}
      ${field("users", "允许的人", "群聊须同时匹配群和用户。留空无人可用，填 * 对已开放的会话全员开放。")}
      ${field("private", "允许这些人私聊生图")}</section>
    </div><div>
    <section class="card section"><h2>图片参数</h2>
      ${field("profile", "参数来源", "", [
        ["custom", "自定义请求参数"],
        ["auto", "由上游决定"],
      ])}
      <p id="useDefaults" class="help">插件不发送分辨率、画质、格式、审核等参数，由上游决定。切回自定义后，之前的设置仍会保留。</p>
      <div id="custom">
        <p class="help">上游不支持某个参数时，选「不发送」或清空对应值。</p>
        <div class="pair">
          ${field("size", "默认分辨率") + field("quality", "默认画质")}
          ${field(
            "moderation",
            "内容审核",
            "",
            omit([
              ["low", "较宽松 · low"],
              ["auto", "自动 · auto"],
            ]),
          )}
          ${field("complexity", "画面规划")}
        </div>
        <p class="muted">画质控制渲染细节，画面规划控制构图计算量。部分型号才支持 xhigh 和 max。审核选「不发送」时，审核强度由上游决定。</p>
        <div class="pair">
          ${field("output_format", "输出格式", "", choices(["png", "jpeg", "webp", "gif"]))}
          ${field(
            "background",
            "默认背景",
            "",
            omit([
              ["auto", "自动 · auto"],
              ["transparent", "透明 · transparent"],
              ["opaque", "不透明 · opaque"],
            ]),
          )}
        </div>
        <p class="muted">透明背景需要 PNG 或 WebP。GIF 需要渠道支持动图。</p>
        <div id="nativeOptions">
          ${field(
            "action",
            "原生工具操作",
            "发起对话时确定参数。仅编辑需要提供参考图。",
            omit([
              ["auto", "自动选择 · auto"],
              ["generate", "只生成 · generate"],
              ["edit", "只编辑 · edit"],
            ]),
          )}
        </div>
        <details data-images class="more-options">
          <summary>模型可以选择的参数</summary>
          <p class="muted">模型按用途选择画幅，有明确要求时才改画质、背景或格式。可选值用逗号分开，默认值自动包含在内。只用固定规格时，清空这些列表和下方的总像素上限。</p>
          ${field("sizes", "可选分辨率", "例如 1024x1024、1536x1024。同一比例有多个尺寸时，按比例请求会选其中最大的一项。")}
          ${field("qualities", "可选画质", "GPT Image 常用 low、medium、high、auto。可按渠道添加其他档位。")}
          ${field("formats", "可选格式", "png、jpeg、webp。支持动图时可添加 gif。")}
          ${field("backgrounds", "可选背景", "auto、transparent、opaque。要完全停用背景参数，请同时清空此处和默认背景。")}
        </details>
        <details data-images class="more-options">
          <summary>按宽高比计算分辨率</summary>
          <p class="muted">接口支持任意尺寸时，填入总像素上限即可按需计算最大匹配尺寸，也允许直接指定范围内的像素值。只用固定规格就留空。</p>
          <div class="pair">${field("max_pixels", "总像素上限") + field("min_pixels", "总像素下限") + field("max_edge", "最长边（像素）") + field("step", "宽高需为几的倍数") + field("max_ratio", "长边与短边的最大比值")}</div>
          <p class="muted">总像素为宽乘高，最多 2400 万。长短边比值填 3 表示允许 1∶3 到 3∶1。</p>
        </details>
        <details class="more-options">
          <summary>压缩、动图与原图细节</summary>
          ${field("output_compression", "图片压缩值", "0 到 100。仅对 JPEG、WebP 生效。")}
          <div class="pair">${field("frame_count", "GIF 帧数", "可填 2 到 16。") + field("frame_duration_ms", "每帧毫秒数", "可填 20 到 2000。")}</div>
          <p class="muted">动图参数只随 GIF 请求发送。GIF 不支持蒙版和流式生成。</p>
          ${field(
            "input_fidelity",
            "保留原图细节",
            "仅用于支持 input_fidelity 的旧版编辑接口。GPT Image 2 及以上应选不发送。",
            omit([
              ["high", "高 · high"],
              ["low", "低 · low"],
            ]),
          )}
        </details>
        <details data-images class="more-options">
          <summary>传输方式与流式预览</summary>
          ${field(
            "response_format",
            "文生图返回方式",
            "仅在兼容接口要求时选择。GPT Image 建议不发送。",
            omit([
              ["b64_json", "图片数据 · b64_json"],
              ["url", "临时链接 · url"],
            ]),
          )}
          ${field(
            "stream",
            "图片接口传输方式",
            "",
            omit([
              ["true", "流式接收"],
              ["false", "一次性接收"],
            ]),
          )}
          <div id="partialSetting">${field("partial_images", "中间预览张数", "只在任务列表临时预览，不发到聊天，不算作成品。", choices(["0", "1", "2", "3"]))}</div>
        </details>
        <p class="muted" id="nativeSize">原生工具使用这里的默认参数。希望模型逐条选择尺寸或格式时，请使用 Images。</p>
      </div>
      <p class="muted">实际尺寸和接口返回的画质可在任务详情查看。</p>
    </section>
    <section class="card section"><h2>额度与保存</h2><div class="pair">
      ${
        field("max_count", "每批张数上限") +
        field("user_limit", "每天每人") +
        field("chat_limit", "每天每个会话") +
        field("total_limit", "每天总额度") +
        field("keep_days", "原图保留天数") +
        field("preview_days", "看图副本保留天数")
      }</div>
      <p class="muted" id="limitHelp"></p>
      <p class="muted">过期自动清理图片文件。改图需要原图，缩短天数可能清除已有作品。</p></section>
    <section class="card section"><h2>工具与看图说明</h2>
      <div data-images>${field("instructions", "什么时候使用生图工具")}</div>
      ${field("review", "看成图后怎么回复")}</section>
    </div></div>
    <div class="save"><span id="changes" role="status">保存后立即生效</span><button type="button" data-do="discard" class="btn subtle" disabled>放弃更改</button>
    <button type="submit" class="btn primary">保存设置</button></div></form>`;
}
export function mode() {
  const f = $("config").elements,
    native = f.mode.value === "responses";
  const independent = !f.provider.value;
  $("images").hidden = native;
  $("native").hidden = !native;
  $("independent").hidden = !independent;
  if ($("clearKey")) $("clearKey").hidden = independent;
  $("nativeSize").hidden = !native;
  $("nativeOptions").hidden = !native;
  $("partialSetting").hidden = f.stream.value !== "true";
  for (const el of $("config").querySelectorAll("[data-images]")) el.hidden = native;
  $("custom").hidden = f.profile.value !== "custom";
  $("useDefaults").hidden = !$("custom").hidden;
  $("editStorage").hidden = native || !f.edits.checked;
  for (const el of $("custom").querySelectorAll("select[data-custom]")) {
    const extra = $("extra-" + el.dataset.custom);
    extra.hidden = el.value !== "@other";
    extra.querySelector("input").required = !extra.hidden;
  }
  // Hidden fields keep their saved values, including when switching API modes.
  for (const el of $("config").querySelectorAll("input,select,textarea"))
    el.disabled = Boolean(el.closest("[hidden]"));
  const groups = split(f.groups.value),
    users = split(f.users.value);
  const people = users.includes("*") ? "所有人" : users.length + " 人";
  $("scope").textContent = !f.enabled.checked
    ? "生图已关闭。保存后，已有作品仍可查看。"
    : !users.length
      ? "还没有允许使用的人。"
      : !groups.length && !f.private.checked
        ? "请填写群号或开启私聊。"
        : [groups.length ? groups.length + " 个群" : "", f.private.checked ? "私聊" : ""]
            .filter(Boolean)
            .join("和") +
          "中，" +
          people +
          "可用。";
  $("editHelp").textContent = !f.edits.checked
    ? "只根据文字画新图。查看画过的图和讨论图片仍可用。"
    : native
      ? "例如“把刚才的猫换成白色”。原生工具会使用本轮带给对话模型的参考图，图片服务需要支持改图。按名字选 QQ 头像仅在 Images 方式下可用。"
      : "例如“把刚才的猫换成白色”。选中的原图会发给图片服务的 /images/edits 接口，普通文生图不上传原图。";
  $("limitHelp").textContent = native
    ? "按每批上限预留额度，未调用时释放。实际张数由上游决定，严格限额请选 Images。"
    : "没有指定张数时只画一张。多版逐张请求，失败不自动重画，也不会切换到原生工具。";
}

export function settingsValues(form, prefs) {
  const fields = form.elements;
  const values = {};
  for (const [k, v] of Object.entries(prefs.values)) {
    const el = fields[k];
    if (el.disabled) continue;
    if (el.dataset?.custom && el.value === "@other") {
      values[k] = fields["extra_" + k].value.trim();
      if (!values[k]) throw new Error("请填写其他值或选择「不发送」");
      continue;
    }
    values[k] =
      typeof v === "boolean"
        ? el.checked
        : typeof v === "number"
          ? el.value === ""
            ? k === "step"
              ? 1
              : 0
            : el.valueAsNumber
          : Array.isArray(v)
            ? split(el.value)
            : el.value.trim();
    if (values[k] === prefs.prompts[k]) values[k] = "";
  }
  if (values.mode === "responses") {
    for (const key of ["provider", "api_base", "download_hosts", "timeout"]) delete values[key];
  } else if (values.provider) {
    if (prefs.has_key && !fields.clear?.checked) throw new Error("请先确认移除原独立连接");
    values.api_base = "";
    values.api_key = "";
  } else if (!fields.api_key.disabled && fields.api_key.value) {
    values.api_key = fields.api_key.value;
  }
  return values;
}
