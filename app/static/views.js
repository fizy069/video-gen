const icons = {
  script: "M5 3h14v18H5z M9 8h6M9 12h6M9 16h4",
  presenter: "M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21v-2a8 5 0 0 1 16 0v2",
  scene: "M3 3h6M3 3v6m12-6h6v6M3 15v6h6m6 0h6v-6M8 8h8v8H8z",
  export: "M12 3v12m-5-5 5 5 5-5M4 15v6h16v-6",
  plus: "M12 5v14M5 12h14",
  upload: "M12 16V3m-5 5 5-5 5 5M4 15v6h16v-6",
  left: "M15 6l-6 6 6 6",
  right: "M9 6l6 6-6 6",
  down: "M6 9l6 6 6-6",
  wallet: "M20 8H5a2 2 0 0 1 0-4h13v4M3 6v13a1 1 0 0 0 1 1h16V8m0 4h-5v4h5",
  lock: "M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3",
  trash: "M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7",
  swap: "M4 8h16l-4-4M20 16H4l4 4",
  close: "M6 6l12 12M18 6 6 18",
  cut: "M9 7a3 3 0 1 1-6 0 3 3 0 0 1 6 0M9 17a3 3 0 1 1-6 0 3 3 0 1 1 6 0M8 9l12 11M8 15 20 4",
  play: "M6 4v16l14-8Z",
  mic: "M9 6a3 3 0 1 1 6 0v6a3 3 0 1 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v4",
  check: "M4 13l5 5L20 6",
  clock: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2",
};
export const icon = (name) =>
  `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${icons[name]}"/></svg>`;
export const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt()};`);
export const usd = (n) =>
  "$" +
  Number(n).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  });
export const num = (i) => String(i + 1).padStart(2, "0");
export const btn = (action, label, cls = "", disabled = false) =>
  `<button type="button" class="${cls}" data-do="${action}" ${disabled ? "disabled" : ""}>${label}</button>`;
export const tool = (action, name, label, disabled = false) =>
  `<button class="plain" title="${label}" aria-label="${label}" data-do="${action}" ${disabled ? "disabled" : ""}>${icon(name)}</button>`;
const intro = (title, text) =>
  `<div class="intro"><h2>${title}</h2><p>${text}</p></div>`;
const warn = (text) => `<div class="warn">${esc(text)}</div>`;
const info = (text) =>
  `<div class="info">${icon("lock")}<span>${text}</span></div>`;
const range = (
  obj,
  key,
  label,
  min,
  max,
  step = 1,
  factor = 100,
  unit = "%",
) => {
  const v = +(obj[key] * factor).toFixed(2);
  return `<label><span class="row spread">${label}<output>${v}${unit}</output></span>
    <input type="range" aria-label="${label}" min="${min}" max="${max}" step="${step}" value="${v}"
     data-field="${key}" data-factor="${factor}" data-unit="${unit}"></label>`;
};
const options = (values, current) =>
  values
    .map(
      ({ id, label }) =>
        `<option value="${esc(id)}" ${current === id ? "selected" : ""}>${esc(label)}</option>`,
    )
    .join("");

function script(state, scene, system) {
  const { project: p, sections: rows, split_ready: split } = state;
  const index = rows.indexOf(scene);
  const boundary = (i) => `<div class="row fill">
    ${btn(`shift:${i}:0`, `Send to ${num(i + 1)} →`, "", rows[i].sentence_end - rows[i].sentence_start < 2)}
    ${btn(`shift:${i}:1`, `← Take from ${num(i + 1)}`, "", rows[i + 1].sentence_end - rows[i + 1].sentence_start < 2)}
    </div>`;
  return `${intro("Script & voice", "Paste one English script. Split it into a section for each photo, then fine-tune the breaks.")}
    <label><span class="row spread">Full script <output id="words"></output></span>
      <textarea aria-label="Full script" data-field="script_text" rows="7" maxlength="8000" placeholder="Write or paste your narration here…">${esc(p.script_text)}</textarea></label>
    ${btn("split", icon("cut") + (split ? "Re-split evenly" : "Split across photos"), split ? "" : "primary", rows.length < 3)}
    ${
      split
        ? `<div class="card stack"><strong>Scene ${num(index)} · ${scene.sentence_end - scene.sentence_start} sentence(s)</strong>
      ${esc(scene.text)}
      ${index > 0 ? btn(`shift:${index - 1}:0`, `← Take a sentence from ${num(index - 1)}`, "", rows[index - 1].sentence_end - rows[index - 1].sentence_start < 2) : ""}
      ${index < rows.length - 1 ? boundary(index) : ""}
      ${scene.duration_warning ? warn(scene.duration_warning) : ""}
      ${scene.narration_url ? `<audio controls src="${scene.narration_url}"></audio>` : ""}</div>`
        : ""
    }
    <hr>
    <label><span class="row spread">Narrator <span class="badge">Kokoro · local</span></span>
      <select data-field="voice_id">${options(state.voices, p.voice_id)}</select></label>
    ${range(p, "voice_speed", "Voice speed", 0.8, 1.2, 0.05, 1, "×")}
    ${btn("narrate", icon("mic") + "Generate narration", "primary", !split)}
    ${!system.voice_ready ? warn("Install the Kokoro voices first: uv run --extra voice python -m app.setup_voice") : ""}
    ${info("Voice previews are free. Aim for 15–30 seconds of narration per photo.")}
    ${scene?.narration_url ? btn("tab:1", "Set up presenter " + icon("right")) : ""}`;
}

function portrait({ project: p }, scene, system) {
  return `${intro("Presenter", "Create one reusable portrait for the whole project. Clothing should contrast with green.")}
    ${
      p.presenter_url
        ? `<img class="portrait" src="${p.presenter_url}" alt="Generated presenter">
      <div class="row fill">${btn("still", "Preview cutout", "", !scene)}
      ${btn("lock", p.presenter_approved ? "Approved" : "Approve portrait", "primary", p.presenter_approved)}</div>`
        : ""
    }
    <label>Character description<textarea rows="3" data-field="presenter_description" maxlength="2000"
      placeholder="A friendly host in her thirties with short dark hair and a warm smile">${esc(p.presenter_description)}</textarea></label>
    <label>Outfit<input data-field="outfit" maxlength="500" placeholder="Navy blazer, white shirt" value="${esc(p.outfit)}"></label>
    ${btn("portrait", p.presenter_url ? "Quote a new portrait" : "Get portrait quote", p.presenter_url ? "" : "primary")}
    ${!system.provider_ready ? warn("Add OPENROUTER_API_KEY to .env and restart the studio for live generation.") : ""}
    ${p.presenter_url ? `<small>Description changes only apply to a new portrait. Generating one replaces the current presenter.</small>` : ""}
    <hr><label>Performance direction<textarea rows="2" maxlength="1000" data-field="motion_prompt"
      placeholder="Speak to camera with small natural nods.">${esc(p.motion_prompt)}</textarea></label>
    <label>Expressiveness<select data-field="motion_expressiveness">${options(
      ["low", "medium", "high"].map((id) => ({ id, label: id })),
      p.motion_expressiveness,
    )}</select></label>
    ${info("FLUX.2 Klein 4B · A quote is free. Only the description and outfit are sent for image generation.")}
    ${btn("tab:2", "Frame your scenes " + icon("right"))}`;
}

function framing({ project: p }, s) {
  if (!s)
    return intro(
      "Frame your scene",
      "Add a photo to adjust placement and camera motion.",
    );
  return `${intro("Frame your scene", "Drag the presenter on the photo or use the sliders. Camera moves apply to both layers.")}
    ${range(s, "center_x", "Horizontal position", 5, 95)}
    ${range(s, "center_y", "Vertical position", 5, 95)}
    ${range(s, "height_fraction", "Presenter height", 20, 85)}
    <hr><h3>Camera</h3>
    <div class="row fill">${range(s, "zoom_start", "Start zoom", 100, 115)}${range(s, "zoom_end", "End zoom", 100, 115)}</div>
    <div class="row fill">${range(s, "pan_x", "Pan across", -8, 8)}${range(s, "pan_y", "Pan down", -8, 8)}</div>
    <small>Zoom above 100% to leave room for a pan.</small>
    <details><summary>Green screen · all scenes</summary><div class="stack">
      <label>Backdrop color<input type="color" data-field="key_color" value="${p.key_color.replace("0x", "#")}"></label>
      ${range(p, "key_similarity", "Similarity", 1, 50)}${range(p, "key_blend", "Edge blend", 0, 30)}</div></details>
    <div class="row fill">${btn("still", "Check cutout", "", !p.presenter_url)}
    ${btn("preview", icon("play") + "Render preview", "primary", !p.presenter_url || !s.narration_url)}</div>
    <small>Free, unanimated preview with final narration. The editor canvas is an approximation.</small>
    ${s.performance_id ? btn("export", "Re-export locally") : ""}
    ${btn("tab:3", "Review & export " + icon("right"))}`;
}

const kinds = {
  presenter_image: "Presenter portrait",
  first_clip: "First clip",
  batch: "Remaining clips",
  retake: "New take",
};
export const currentQuote = (state) =>
  state.quotes.find((q) => ["pending", "approved"].includes(q.status));
export const active = (state) =>
  state.batch?.status === "running" ||
  state.jobs.some((j) =>
    ["submitting", "pending", "in_progress"].includes(j.status),
  );
export function quoteView(state) {
  const q = currentQuote(state);
  const approved = q.status === "approved";
  const lines = q.details.lines || [];
  return `<div class="row spread"><h2>${kinds[q.kind]}</h2><b>${usd(q.amount_usd)}</b></div>
    <small>${esc(q.details.model)} · ${q.details.resolution || "1 portrait"}</small>
    ${lines
      .map((line) => {
        const s = state.sections.find((s) => s.id === line.section_id);
        return `<div class="row spread"><span>Scene ${num(s.position)} · ${Number(s.duration_seconds).toFixed(1)}s</span>
        <b>${line.cached ? "Cached" : usd(line.amount)}</b></div>`;
      })
      .join("")}
    ${q.details.warnings?.length ? warn(q.details.warnings.join(" ")) : ""}
    ${Number(q.amount_usd) ? warn("This is an estimate. Completed takes can be billed even if you reject them. No automatic paid retries.") : ""}
    ${
      approved
        ? btn(
            "run",
            `Start ${kinds[q.kind].toLowerCase()} · ${usd(q.amount_usd)}`,
            "primary",
          )
        : btn(
            "approve",
            `Approve estimate · ${usd(q.amount_usd)}`,
            "primary",
            Number(q.amount_usd) > Number(state.budget.remaining),
          )
    }
    ${!approved && Number(q.amount_usd) > Number(state.budget.remaining) ? warn("This exceeds your remaining project budget.") : ""}
    ${btn("cancel", "Cancel quote")}`;
}

function exportsPanel(state, s) {
  const { sections, project: p, first_clip_accepted: accepted } = state;
  const first = sections[0];
  const complete = sections.filter((row) => row.export_url).length;
  const ready = p.presenter_approved && first?.narration_url;
  const checks = {
    lip_sync: "Lip sync",
    face: "Face & identity",
    clothing: "Clothing",
    hair_edges: "Hair edges",
    lighting: "Lighting",
  };
  return `${intro("Review & export", "Start with scene 01. Check the finished clip before paying for the remaining scenes.")}
    ${!ready ? warn("Approve a presenter and generate narration first.") : ""}
    ${!first?.export_url ? btn(first?.performance_id ? "firstExport" : "first", first?.performance_id ? "Finish first export locally" : "Quote first clip", "primary", !ready) : ""}
    ${
      first?.export_url && !accepted
        ? `<div class="card stack"><strong>Review scene 01</strong>
      ${state.review?.export_sha === first.export_sha && !state.review.accepted ? warn("Rejected. The batch is locked. Adjust framing locally or request a retake.") : ""}
      ${
        s !== first
          ? btn("select:0", "View scene 01")
          : `${Object.entries(checks)
              .map(
                ([key, label]) =>
                  `<label class="row"><input type="checkbox" name="${key}">${label}</label>`,
              )
              .join("")}
      <input id="notes" maxlength="1000" value="${esc(state.review?.notes)}" placeholder="Review notes (optional)">
      ${btn("accept", "Accept first clip", "primary")}${btn("reject", "Reject & stop")}`
      }</div>`
        : ""
    }
    ${
      accepted
        ? `<div class="info">${icon("check")}First clip accepted</div>
      ${complete < sections.length ? btn("batch", "Quote remaining clips", "primary") : ""}`
        : ""
    }
    <div class="row spread"><h3>Exports</h3><span class="badge">${complete} / ${sections.length} ready</span></div>
    ${sections
      .map(
        (r) => `<div class="row spread"><span>Scene ${num(r.position)}</span>
      ${
        r.export_url
          ? `<a download="scene-${num(r.position)}.mp4" href="${r.export_url}">${icon("export")} MP4</a>`
          : r.performance_id
            ? btn("local:" + r.position, "Render locally")
            : "<small>Not rendered</small>"
      }</div>`,
      )
      .join("")}
    ${s?.performance_id ? btn("retake", `Quote retake · scene ${num(s.position)}`, "", s !== first && !accepted) : ""}
    ${info("1080p · H.264 / AAC. Only the portrait, direction and audio go to HeyGen via OpenRouter. Photos stay local.")}
    ${btn("activity", "Budget & job history")}`;
}
export const panels = [script, portrait, framing, exportsPanel];

export function ledger(state) {
  const { budget: b, jobs } = state;
  return `${Object.entries(b)
    .map(
      ([key, value]) =>
        `<div class="row spread"><span>${key[0].toUpperCase() + key.slice(1)}</span><b>${usd(value)}</b></div>`,
    )
    .join("")}
    ${btn("settings", "Edit project limit")}<hr><h3>Job history</h3>
    ${!jobs.length ? "<p>No generation jobs yet.</p>" : ""}
    ${jobs
      .map(
        (
          j,
        ) => `<div class="card stack"><div class="row spread"><strong>${j.kind === "avatar" ? "Avatar" : "Portrait"} · ${esc(j.status)}</strong>
      ${j.actual_cost_usd === null ? "Est. " : ""}${usd(j.actual_cost_usd ?? j.quote_usd)}</div>
      <small>${esc(j.external_job_id || j.id)}<br>${esc(new Date(j.created_at).toLocaleString())}</small>
      ${j.error ? warn(j.error) : ""}
      ${
        j.status === "uncertain"
          ? `<p>Verify in OpenRouter activity first. Enter 0 only if confirmed unbilled.</p>
        <input type="number" min="0" step="any" id="charge-${j.id}" placeholder="Actual USD charge">${btn("resolve:" + j.id, "Reconcile charge")}`
          : ""
      }</div>`,
      )
      .join("")}`;
}
