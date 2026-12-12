import {
  icon,
  esc,
  usd,
  num,
  btn,
  tool,
  currentQuote,
  active,
  quoteView,
  panels,
  ledger,
} from "./views.js";

const $ = (selector) => document.querySelector(selector);
const dialog = $("dialog");
const tabs = ["Script", "Presenter", "Scene", "Export"];
let state,
  system,
  tab = 0,
  index = 0,
  mode = "edit",
  busy = false,
  replace = false,
  timer;
let edits = {},
  frame = {},
  saveTimer;
const scene = () => state.sections[index];
const projectPath = () => `/api/projects/${state.project.id}`;
const dirty = () => Object.keys(edits).length || Object.keys(frame).length;

async function api(path, method = "GET", body) {
  const headers = { "X-Studio": "1" };
  if (body !== undefined && !(body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const res = await fetch(path, { method, body, headers });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : `Request failed (${res.status}). Check the studio server.`,
    );
  }
  return res.json();
}
async function update(path, body, method = "POST") {
  state = await api(projectPath() + path, method, body);
}
function status(message, ms = 4500) {
  clearTimeout(timer);
  $("#status").textContent = message;
  $("#status").hidden = !message;
  if (ms) timer = setTimeout(() => ($("#status").hidden = true), ms);
}
function modal(title, content) {
  $("#modal").innerHTML =
    `<div class="row spread"><h2>${title}</h2>${tool("close", "close", "Close")}</div>${content}`;
  if (!dialog.open) dialog.showModal();
}
async function openProject(id) {
  state = await api(`/api/projects/${id}`);
  localStorage.setItem("studio.project", id);
  index = tab = 0;
  mode = "edit";
}
async function start() {
  system = await api("/api/projects");
  const saved = localStorage.getItem("studio.project");
  if (!system.projects.length) {
    const project = await api("/api/projects", "POST", {
      name: "Untitled project",
      budget_limit_usd: "5",
    });
    system.projects.push(project.project);
  }
  await openProject(
    system.projects.find((p) => p.id === saved)?.id || system.projects[0].id,
  );
}
function render() {
  const { project: p, budget, sections } = state;
  index = Math.max(0, Math.min(index, sections.length - 1));
  const s = scene();
  const running = active(state);
  $("#projects").innerHTML = `<span>${esc(p.name)}</span>${icon("down")}`;
  $("#wallet").innerHTML =
    `${icon("wallet")}${usd(budget.spent)} / ${usd(budget.limit)}`;
  $("#title").textContent = s ? `Scene ${num(index)}` : "Scene editor";
  $("#tools").innerHTML = s
    ? tool("prev", "left", "Previous scene", index === 0) +
      tool("next", "right", "Next scene", index === sections.length - 1) +
      tool("replace", "swap", "Replace photo", running) +
      tool("delete", "trash", "Remove photo", running)
    : "";
  $("#count").textContent = `${sections.length} / 5`;
  $("#strip").innerHTML = Array.from({ length: 5 }, (_, i) => {
    const r = sections[i];
    return `<button class="frame ${r === s && s ? "selected" : ""}" data-do="${r ? "select:" + i : "add"}" data-index="${i}" draggable="${!!r && !running}" aria-label="${r ? "Choose scene " + (i + 1) : "Add photos"}" ${running && !r ? "disabled" : ""}>
      ${r ? `<img draggable="false" src="${r.still_url || r.photo_url}" alt="${esc(r.photo_name)}">` : icon("plus")}
      <span>${num(i)}${r?.export_url ? " ✓" : ""}</span></button>`;
  }).join("");
  $("#note").innerHTML =
    sections.length > 1
      ? `${tool("earlier", "left", "Move scene earlier", !index || running)}${tool("later", "right", "Move scene later", index === sections.length - 1 || running)}
    Move scene ${num(index)} or drag to reorder · Re-split after reordering.`
      : `${icon("lock")} Photos stay on this device. Add 3–5 to start.`;
  $("nav").innerHTML = tabs
    .map((label, i) =>
      btn(
        "tab:" + i,
        icon(label.toLowerCase()) + label,
        i === tab ? "active" : "",
      ),
    )
    .join("");
  const q = currentQuote(state);
  const blocked = state.jobs.some((j) => j.status === "uncertain");
  $("#panel").innerHTML = running
    ? `<h2>Generating video…</h2><p>Polling the saved job. You can safely reload this page.</p>${btn("activity", "View jobs")}`
    : `${blocked ? btn("activity", "Resolve uncertain charge", "danger") : ""}
    ${q ? btn("quote", `Review ${q.status} quote · ${usd(q.amount_usd)}`, "primary") : ""}
    ${state.batch?.status === "stopped" && tab === 3 ? `<div class="warn">Batch stopped: ${esc(state.batch.error)}</div>` : ""}
    ${panels[tab](state, s, system)}`;
  words();
  stage();
}
function words() {
  if ($("#words")) {
    const text = $('[data-field="script_text"]').value;
    $("#words").textContent =
      `${text.trim() ? text.trim().split(/\s+/).length : 0} words`;
  }
}
function stage() {
  const s = scene();
  const target = $("#stage");
  if (!s) {
    target.innerHTML = `<div class="drop">${btn("add", icon("upload") + "Add photos")}<span>or drop 3–5 photos here</span></div>`;
    $("#playbar").innerHTML =
      `<small>JPG, PNG or WebP · 20 MB each</small><small>Landscape</small>`;
    return;
  }
  if (mode !== "edit" && !s[mode + "_url"]) mode = "edit";
  if (mode === "edit") {
    target.innerHTML = `<img src="${s.photo_url}" alt="${esc(s.photo_name)}"><canvas width="960" height="540"></canvas>`;
    draw();
  } else if (mode === "still") {
    target.innerHTML = `<img src="${s.still_url}" alt="Composited still">`;
  } else {
    target.innerHTML = `<video controls playsinline src="${s[mode + "_url"]}"></video>`;
  }
  $("#playbar").innerHTML = `<div class="row">${[
    "edit",
    "still",
    "preview",
    "export",
  ]
    .map((m, i) =>
      m === "edit" || s[m + "_url"]
        ? btn(
            "mode:" + m,
            ["Editor", "Cutout", "Unanimated", "Final"][i],
            `plain ${mode === m ? "active" : ""}`,
          )
        : "",
    )
    .join("")}</div>
    <small>${s.duration_seconds ? Number(s.duration_seconds).toFixed(1) + "s · " : ""}Scene ${num(index)}</small>`;
}

// The low-resolution drag proxy is local only. FFmpeg produces the actual key.
let portrait,
  proxy,
  proxyKey,
  dragging = false;
function draw() {
  const canvas = $("#stage canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, 960, 540);
  const p = { ...state.project, ...edits },
    s = { ...scene(), ...frame };
  if (!p.presenter_url) return;
  if (portrait?.getAttribute("src") !== p.presenter_url) {
    portrait = new Image();
    portrait.onload = draw;
    portrait.src = p.presenter_url;
    return;
  }
  if (!portrait.naturalWidth) return;
  const key = [portrait.src, p.key_color, p.key_similarity, p.key_blend].join();
  if (key !== proxyKey) {
    proxy = document.createElement("canvas");
    proxy.height = 540;
    proxy.width = (540 * portrait.width) / portrait.height;
    const c = proxy.getContext("2d");
    c.drawImage(portrait, 0, 0, proxy.width, 540);
    const pixels = c.getImageData(0, 0, proxy.width, 540),
      d = pixels.data;
    const rgb = Number(p.key_color);
    for (let i = 0; i < d.length; i += 4) {
      const distance =
        Math.hypot(
          d[i] - (rgb >> 16),
          d[i + 1] - ((rgb >> 8) & 255),
          d[i + 2] - (rgb & 255),
        ) / 440;
      d[i + 3] =
        (255 * (distance - p.key_similarity)) / Math.max(0.001, p.key_blend);
    }
    c.putImageData(pixels, 0, 0);
    proxyKey = key;
  }
  const h = 540 * s.height_fraction,
    w = proxy.width * s.height_fraction;
  ctx.drawImage(
    proxy,
    s.center_x * 960 - w / 2,
    s.center_y * 540 - h / 2,
    w,
    h,
  );
}
$("#stage").addEventListener("pointerdown", (e) => {
  if (
    busy ||
    active(state) ||
    tab !== 2 ||
    !state.project.presenter_url ||
    e.target.tagName !== "CANVAS"
  )
    return;
  dragging = true;
  e.target.setPointerCapture(e.pointerId);
  drag(e);
});
function drag(e) {
  if (!dragging) return;
  const box = $("#stage").getBoundingClientRect();
  for (const [k, v] of [
    ["center_x", (e.clientX - box.left) / box.width],
    ["center_y", (e.clientY - box.top) / box.height],
  ]) {
    const input = $(`[data-field="${k}"]`);
    input.value = Math.round(v * 100);
    change(input);
  }
}
$("#stage").addEventListener("pointermove", drag);
$("#stage").addEventListener("lostpointercapture", () => (dragging = false));

function change(input) {
  const key = input.dataset.field;
  if (!key) return;
  let value = input.value;
  if (input.dataset.factor)
    value = Number(value) / Number(input.dataset.factor);
  if (key === "key_color") value = value.replace("#", "0x");
  if (input.type === "range")
    input.parentNode.querySelector("output").textContent =
      input.value + input.dataset.unit;
  if (tab === 2 && !key.startsWith("key_")) {
    frame[key] = value;
    const other = key === "zoom_start" ? "zoom_end" : "zoom_start";
    if (
      key.startsWith("zoom_") &&
      Number($('[data-field="zoom_start"]').value) >
        Number($('[data-field="zoom_end"]').value)
    ) {
      const paired = $(`[data-field="${other}"]`);
      paired.value = input.value;
      change(paired);
    }
  } else edits[key] = value;
  if (tab === 2) mode === "edit" ? draw() : ((mode = "edit"), stage());
  words();
  clearTimeout(saveTimer);
  saveTimer = setTimeout(autosave, 900);
}
function autosave() {
  if (dragging || busy) {
    saveTimer = setTimeout(autosave, 500);
    return;
  }
  if (dirty()) run(async () => {}, "", false);
}
$("#panel").addEventListener("input", (e) => change(e.target));
async function save() {
  if (Object.keys(edits).length) {
    await update("", edits, "PATCH");
    edits = {};
  }
  if (Object.keys(frame).length) {
    await update("/photos/" + scene().id, frame, "PATCH");
    frame = {};
  }
}
async function run(fn, message = "", refresh = true) {
  if (busy) return;
  busy = true;
  clearTimeout(saveTimer);
  const focused = document.activeElement;
  const field = focused.dataset.field;
  const selection = field
    ? [focused.selectionStart, focused.selectionEnd]
    : null;
  $("#panel").inert = true;
  document.body.classList.add("busy");
  dialog.close();
  status(message, 0);
  try {
    const changed = dirty();
    await save();
    await fn();
    if (refresh || changed) {
      const expanded = $("#panel details")?.open;
      render();
      if (!refresh && expanded && $("#panel details"))
        $("#panel details").open = true;
    }
    status("");
  } catch (error) {
    status(error.message, 10000);
    if (state && !dirty()) {
      try {
        state = await api(projectPath());
        render();
      } catch {
        /* show the original failure */
      }
    }
  } finally {
    busy = false;
    document.body.classList.remove("busy");
    $("#panel").inert = false;
    if (!refresh && field) {
      const input = $(`[data-field="${field}"]`);
      if (input && selection[0] != null) input.value = focused.value;
      input?.focus({ preventScroll: true });
      if (input && selection[0] != null) input.setSelectionRange(...selection);
    }
  }
}

async function reorder(from, to) {
  const ids = state.sections.map((s) => s.id);
  ids.splice(to, 0, ...ids.splice(from, 1));
  await update("/order", ids);
  index = to;
  mode = "edit";
}
function settings() {
  const p = state.project;
  modal(
    "Project settings",
    `<label>Name<input id="name" value="${esc(p.name)}" maxlength="120"></label>
    <label>Project budget (USD)<input id="limit" type="number" min=".01" step=".01" value="${Number(p.budget_limit_usd)}"></label>
    <div class="row fill">${btn("save", "Save changes", "primary")}${btn("new", "Create as new")}</div>
    <small>New projects start empty. Set a matching OpenRouter key limit to cap charges at the provider.</small>
    <hr><h3>Local projects</h3>${system.projects.map((item) => btn("open:" + item.id, esc(item.name), "", item.id === p.id)).join("")}`,
  );
}
function showQuote() {
  modal("Generation estimate", quoteView(state));
}
async function action(name, arg, arg2) {
  const s = scene();
  const q = currentQuote(state);
  switch (name) {
    case "close":
      return;
    case "settings":
      system = await api("/api/projects");
      return settings();
    case "activity":
      return modal("Project budget", ledger(state));
    case "new":
    case "save": {
      const info = {
        name: $("#name").value,
        budget_limit_usd: $("#limit").value,
      };
      if (name === "new")
        await openProject(
          (await api("/api/projects", "POST", info)).project.id,
        );
      else await update("", info, "PATCH");
      return;
    }
    case "open":
      return openProject(arg);
    case "tab":
      tab = Number(arg);
      if (tab === 3 && !state.first_clip_accepted) index = 0;
      mode = tab === 3 ? "export" : "edit";
      return;
    case "mode":
      mode = arg;
      return;
    case "next":
    case "prev":
    case "select":
      index =
        name === "select" ? Number(arg) : index + (name === "next" ? 1 : -1);
      mode = tab === 3 ? "export" : "edit";
      return;
    case "earlier":
    case "later":
      return reorder(index, index + (name === "later" ? 1 : -1));
    case "delete":
      return modal(
        "Remove this photo?",
        `<p>Removing a photo resets the script split. Saved performances stay cached.</p>${btn("remove", "Remove photo", "danger")}`,
      );
    case "remove":
      return update("/photos/" + s.id, undefined, "DELETE");
    case "shift":
      return update("/boundary", {
        boundary: Number(arg),
        take_from_right: arg2 === "1",
      });
    case "split":
    case "narrate":
    case "lock":
      return update("/actions/" + name);
    case "still":
    case "preview":
    case "export":
    case "local":
    case "firstExport":
      if (name === "firstExport") index = 0;
      if (name === "local") index = Number(arg);
      mode = ["still", "preview"].includes(name) ? name : "export";
      return update(`/photos/${scene().id}/${mode}`);
    case "portrait":
    case "first":
    case "batch":
    case "retake":
      if (q) return showQuote();
      await update(
        name === "retake" ? `/photos/${s.id}/retake` : "/actions/" + name,
      );
      return showQuote();
    case "quote":
      if (q) showQuote();
      return;
    case "approve":
    case "cancel":
    case "run":
      await update(`/quotes/${q.id}/${name}`);
      if (name === "approve") showQuote();
      if (name === "run") {
        if (q.kind === "presenter_image") {
          tab = 1;
          mode = "edit";
        } else {
          tab = 3;
          mode = "export";
          if (q.kind === "first_clip") index = 0;
        }
      }
      return;
    case "accept":
    case "reject": {
      if (name === "accept" && mode !== "export")
        throw Error("Select Final to review the finished first clip.");
      const checks = Object.fromEntries(
        [...$("#panel").querySelectorAll("[type=checkbox]")].map((el) => [
          el.name,
          name === "accept" && el.checked,
        ]),
      );
      if (name === "accept" && !Object.values(checks).every(Boolean))
        throw Error("Check all five items before accepting this clip.");
      return update("/review", { ...checks, notes: $("#notes").value });
    }
    case "resolve": {
      const cost = $("#charge-" + arg).value;
      if (!cost) throw Error("Enter a confirmed charge first.");
      state = await api(`/api/jobs/${arg}/reconcile`, "POST", {
        outcome: Number(cost) === 0 ? "not_billed" : "billed",
        actual_cost_usd: cost,
      });
    }
  }
}
const messages = {
  run: "Starting approved generation…",
  narrate: "Generating narration locally…",
  preview: "Rendering unanimated preview…",
  export: "Rendering locally…",
  still: "Checking cutout…",
};
document.addEventListener("click", (e) => {
  const button = e.target.closest("[data-do]");
  if (!button || busy) return;
  const [name, arg, arg2] = button.dataset.do.split(":");
  if (name === "add" || name === "replace") {
    replace = name === "replace";
    $("#files").multiple = !replace;
    $("#files").click();
    return;
  }
  run(() => action(name, arg, arg2), messages[name]);
});
function upload(files, replacing = false) {
  run(async () => {
    if (!replacing && state.sections.length + files.length > 5)
      throw Error("A project can hold up to five photos.");
    for (const file of files) {
      const data = new FormData();
      data.append("photo", file);
      await update(
        "/photos" + (replacing ? "?replace=" + scene().id : ""),
        data,
      );
    }
    mode = "edit";
  }, "Importing photos locally…");
}
$("#files").onchange = (e) => {
  upload([...e.target.files], replace);
  e.target.value = "";
};
$("#strip").ondragstart = (e) =>
  e.dataTransfer.setData("text/plain", e.target.dataset.index);
document.ondragover = (e) => {
  e.preventDefault();
  if (e.dataTransfer.types.includes("Files")) $("#stage").classList.add("drag");
};
document.ondragleave = (e) => {
  if (!e.relatedTarget) $("#stage").classList.remove("drag");
};
document.ondrop = (e) => {
  e.preventDefault();
  $("#stage").classList.remove("drag");
  if (e.dataTransfer.files.length) return upload([...e.dataTransfer.files]);
  const target = e.target.closest("[data-index]");
  const from = Number(e.dataTransfer.getData("text/plain")),
    to = Number(target?.dataset.index);
  if (state.sections[from] && state.sections[to] && from !== to)
    run(() => reorder(from, to));
};
window.onbeforeunload = (e) => {
  if (dirty()) e.preventDefault();
};
setInterval(() => {
  if (!state || busy || dirty() || dialog.open || !active(state)) return;
  run(async () => {
    state = await api(projectPath());
    if (!active(state)) mode = "export";
  });
}, 5000);
run(start);
