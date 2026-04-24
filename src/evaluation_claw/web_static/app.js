const state = {
  defaults: null,
  workflow: null,
};

window.__YUSHANG_APP_READY = true;

const DEBUG_SESSION_ID = "web-loading-stuck";
const DEBUG_RUN_ID = "pre-fix";
const DEBUG_SERVER_URL = "http://127.0.0.1:7777/event";

// #region debug-point A:init-debug
function reportDebug(hypothesisId, location, msg, data = {}) {
  fetch(DEBUG_SERVER_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      sessionId: DEBUG_SESSION_ID,
      runId: DEBUG_RUN_ID,
      hypothesisId,
      location,
      msg: `[DEBUG] ${msg}`,
      data,
      ts: Date.now(),
    }),
  }).catch(() => {});
}
// #endregion

async function requestJson(url, options = {}) {
  // #region debug-point B:request-start
  reportDebug("B", "web_static/app.js:requestJson:start", "request start", {
    url,
    method: options.method || "GET",
  });
  // #endregion
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!response.ok) {
    const text = await response.text();
    // #region debug-point D:request-fail
    reportDebug("D", "web_static/app.js:requestJson:fail", "request failed", {
      url,
      status: response.status,
      body: text.slice(0, 500),
    });
    // #endregion
    throw new Error(text || `Request failed: ${response.status}`);
  }
  const payload = await response.json();
  // #region debug-point B:request-success
  reportDebug("B", "web_static/app.js:requestJson:success", "request success", {
    url,
    method: options.method || "GET",
  });
  // #endregion
  return payload;
}

function showError(id, error) {
  const message = error instanceof Error ? error.message : String(error);
  setResult(id, `发生错误:\n${message}`);
}

function pretty(value) {
  return JSON.stringify(value, null, 2);
}

function setResult(id, payload) {
  document.getElementById(id).textContent = typeof payload === "string" ? payload : pretty(payload);
}

function renderEvaluatePreview(results) {
  const tbody = document.getElementById("evaluate-table-body");
  if (!tbody) return;
  tbody.innerHTML = "";
  (results || []).forEach((item) => {
    const tr = document.createElement("tr");
    const redLine = item.red_line && item.red_line.triggered ? `命中: ${(item.red_line.items || []).join("、")}` : "未命中";
    const detailBlocks = [];
    ["触达", "效果", "话术"].forEach((name) => {
      const module = item[name] || {};
      const deductions = module.deductions || [];
      if (deductions.length) {
        const list = deductions
          .map((d) => `<li>一级问题：${d["一级问题"] || ""}<br/>二级问题：${d["二级问题"] || ""}<br/>扣分：${d.deduction}<br/>原因：${d.reason || ""}</li>`)
          .join("");
        detailBlocks.push(`<div><strong>${name}</strong><ul class="deduction-list">${list}</ul></div>`);
      } else {
        detailBlocks.push(`<div><strong>${name}</strong><div>无扣分</div></div>`);
      }
    });
    const detailHtml = detailBlocks.join("");
    const touchScore = item["触达"] && item["触达"].score !== undefined ? item["触达"].score : "";
    const effectScore = item["效果"] && item["效果"].score !== undefined ? item["效果"].score : "";
    const speechScore = item["话术"] && item["话术"].score !== undefined ? item["话术"].score : "";
    const totalScore = item.total_score !== undefined ? item.total_score : "";
    tr.innerHTML = `
      <td>${item.call_id || ""}</td>
      <td>${redLine}</td>
      <td><span class="score-badge">${touchScore}</span></td>
      <td><span class="score-badge">${effectScore}</span></td>
      <td><span class="score-badge">${speechScore}</span></td>
      <td><span class="score-badge">${totalScore}</span></td>
      <td>${item.level || ""}</td>
      <td>${detailHtml}</td>
    `;
    tbody.appendChild(tr);
  });
}

function fillForm(selector, values) {
  const form = document.querySelector(selector);
  if (!form || !values) return;
  Object.entries(values).forEach(([key, value]) => {
    const input = form.querySelector(`[name="${key}"]`);
    if (input && value !== undefined && value !== null) {
      input.value = value;
    }
  });
}

function setupTabs() {
  const buttons = document.querySelectorAll(".nav-item");
  buttons.forEach((button) => {
    button.addEventListener("click", () => {
      // #region debug-point A:tab-click
      reportDebug("A", "web_static/app.js:setupTabs", "nav tab clicked", {
        target: button.dataset.target,
      });
      // #endregion
      buttons.forEach((item) => item.classList.remove("active"));
      button.classList.add("active");
      document.querySelectorAll(".panel").forEach((panel) => panel.classList.remove("visible"));
      const targetPanel = document.getElementById(button.dataset.target);
      if (targetPanel) {
        targetPanel.classList.add("visible");
      }
    });
  });
}

function renderWorkflow(workflow) {
  const container = document.getElementById("workflow-map");
  if (!container) return;
  container.innerHTML = "";
  (workflow.groups || []).forEach((group) => {
    const section = document.createElement("div");
    section.className = "workflow-group";
    section.innerHTML = `<h3>${group.title}</h3>`;
    const lane = document.createElement("div");
    lane.className = "workflow-lane";
    group.stages.forEach((stage) => {
      const card = document.createElement("div");
      card.className = "workflow-card";
      card.innerHTML = `
        <div class="workflow-card-title">${stage.name}</div>
        <div class="workflow-card-desc">${stage.description}</div>
      `;
      lane.appendChild(card);
    });
    section.appendChild(lane);
    container.appendChild(section);
  });
}

async function loadDefaults() {
  const defaults = await requestJson("/api/defaults");
  // #region debug-point A:defaults-loaded
  reportDebug("A", "web_static/app.js:loadDefaults", "defaults loaded", {
    rawDir: defaults.raw_dir,
    outputDir: defaults.output_dir,
  });
  // #endregion
  state.defaults = defaults;
  document.getElementById("default-raw-dir").textContent = defaults.raw_dir;
  document.getElementById("default-output-dir").textContent = defaults.output_dir;
  document.getElementById("default-cases-path").textContent = defaults.suggestions.cases_path;
  document.getElementById("files-base-dir").value = defaults.raw_dir;
  document.getElementById("json-preview-path").value = `${defaults.output_dir}/full_run/rereview_report.json`;
  const explorerLink = document.getElementById("open-review-explorer");
  if (explorerLink) {
    explorerLink.href = `/review-explorer?results_path=${encodeURIComponent(`${defaults.output_dir}/full_agent_run2/rule_evaluations.json`)}`;
  }
  const simpleLink = document.getElementById("open-simple");
  if (simpleLink) {
    simpleLink.href = "/simple";
  }

  fillForm("#agent-form", {
    cases_path: defaults.suggestions.cases_path,
    feedback_path: defaults.suggestions.feedback_path,
    standards_path: defaults.suggestions.standards_path,
    output_dir: `${defaults.output_dir}/platform_run`,
    session_root: ".agent_sessions",
  });
  fillForm("#prepare-form", {
    input_path: defaults.suggestions.cases_path,
    output_path: `${defaults.output_dir}/prepared_calls.jsonl`,
  });
  fillForm("#annotation-form", {
    input_path: defaults.suggestions.cases_path,
    output_path: `${defaults.output_dir}/外呼实验评测_自动生成.xlsx`,
  });
  fillForm("#evaluate-form", {
    input_path: defaults.suggestions.cases_path,
    output_path: `${defaults.output_dir}/rule_evaluations.json`,
  });
  fillForm("#rereview-form", {
    machine_results_path: `${defaults.output_dir}/rule_evaluations.json`,
    human_labels_path: defaults.suggestions.feedback_path,
    output_path: `${defaults.output_dir}/rereview_report.json`,
  });
  fillForm("#dashboard-form", {
    rereview_report_path: `${defaults.output_dir}/rereview_report.json`,
    output_json_path: `${defaults.output_dir}/dashboard_data.json`,
    output_html_path: `${defaults.output_dir}/dashboard.html`,
    workflow_report_path: `${defaults.output_dir}/platform_run/workflow_report.json`,
  });
  fillForm("#bundle-form", {
    output_path: `${defaults.output_dir}/platform_bundle.json`,
  });
}

async function loadWorkflow() {
  const workflow = await requestJson("/api/workflow-map");
  // #region debug-point A:workflow-loaded
  reportDebug("A", "web_static/app.js:loadWorkflow", "workflow loaded", {
    groupCount: (workflow.groups || []).length,
  });
  // #endregion
  state.workflow = workflow;
  renderWorkflow(workflow);
}

async function bindForms() {
  // #region debug-point A:bind-forms
  reportDebug("A", "web_static/app.js:bindForms", "binding form listeners");
  // #endregion
  document.getElementById("refresh-defaults").addEventListener("click", loadDefaults);

  document.getElementById("agent-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const form = new FormData(event.target);
      const payload = Object.fromEntries(form.entries());
      payload.sample_size = Number(payload.sample_size || 50);
      // #region debug-point B:agent-submit
      reportDebug("B", "web_static/app.js:agent-form", "agent form submitted", payload);
      // #endregion
      const result = await requestJson("/api/run-agent", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setResult("agent-result", result);
    } catch (error) {
      // #region debug-point D:agent-error
      reportDebug("D", "web_static/app.js:agent-form:error", "agent form error", {
        error: error instanceof Error ? error.message : String(error),
      });
      // #endregion
      showError("agent-result", error);
    }
  });

  document.getElementById("prepare-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const payload = Object.fromEntries(new FormData(event.target).entries());
      // #region debug-point B:prepare-submit
      reportDebug("B", "web_static/app.js:prepare-form", "prepare form submitted", payload);
      // #endregion
      const result = await requestJson("/api/prepare", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setResult("prepare-result", result);
    } catch (error) {
      // #region debug-point D:prepare-error
      reportDebug("D", "web_static/app.js:prepare-form:error", "prepare form error", {
        error: error instanceof Error ? error.message : String(error),
      });
      // #endregion
      showError("prepare-result", error);
    }
  });

  document.getElementById("annotation-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const payload = Object.fromEntries(new FormData(event.target).entries());
      // #region debug-point B:annotation-submit
      reportDebug("B", "web_static/app.js:annotation-form", "annotation export submitted", payload);
      // #endregion
      const result = await requestJson("/api/export-annotation", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setResult("annotation-result", result);
    } catch (error) {
      // #region debug-point D:annotation-error
      reportDebug("D", "web_static/app.js:annotation-form:error", "annotation export error", {
        error: error instanceof Error ? error.message : String(error),
      });
      // #endregion
      showError("annotation-result", error);
    }
  });

  document.getElementById("evaluate-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const payload = Object.fromEntries(new FormData(event.target).entries());
      // #region debug-point B:evaluate-submit
      reportDebug("B", "web_static/app.js:evaluate-form", "evaluate form submitted", payload);
      // #endregion
      const result = await requestJson("/api/evaluate", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setResult("evaluate-result", result);
      renderEvaluatePreview(result.preview_results || []);
    } catch (error) {
      // #region debug-point D:evaluate-error
      reportDebug("D", "web_static/app.js:evaluate-form:error", "evaluate form error", {
        error: error instanceof Error ? error.message : String(error),
      });
      // #endregion
      showError("evaluate-result", error);
      renderEvaluatePreview([]);
    }
  });

  document.getElementById("preview-json").addEventListener("click", async () => {
    try {
      const path = document.getElementById("json-preview-path").value;
      const result = await requestJson(`/api/read-json?path=${encodeURIComponent(path)}`);
      setResult("json-preview", result.data);
    } catch (error) {
      showError("json-preview", error);
    }
  });

  document.getElementById("rereview-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const payload = Object.fromEntries(new FormData(event.target).entries());
      const result = await requestJson("/api/rereview", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setResult("rereview-result", result);
    } catch (error) {
      showError("rereview-result", error);
    }
  });

  document.getElementById("dashboard-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const payload = Object.fromEntries(new FormData(event.target).entries());
      const result = await requestJson("/api/dashboard", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setResult("dashboard-result", result);
    } catch (error) {
      showError("dashboard-result", error);
    }
  });

  document.getElementById("bundle-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const payload = Object.fromEntries(new FormData(event.target).entries());
      payload.input_path = payload.output_path;
      const result = await requestJson("/api/platform-bundle", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setResult("bundle-result", result);
    } catch (error) {
      showError("bundle-result", error);
    }
  });

  document.getElementById("load-files").addEventListener("click", async () => {
    try {
      const baseDir = document.getElementById("files-base-dir").value;
      const result = await requestJson(`/api/files?base_dir=${encodeURIComponent(baseDir)}`);
      const root = document.getElementById("file-list");
      root.innerHTML = "";
      (result.files || []).forEach((item) => {
        const node = document.createElement("div");
        node.className = "file-item";
        node.innerHTML = `
          <div><strong>${item.name}</strong> <span class="pill">${item.suffix || "file"}</span></div>
          <div class="file-path">${item.path}</div>
        `;
        root.appendChild(node);
      });
    } catch (error) {
      const root = document.getElementById("file-list");
      root.innerHTML = `<div class="file-item">发生错误：${error instanceof Error ? error.message : String(error)}</div>`;
    }
  });
}

window.addEventListener("DOMContentLoaded", async () => {
  // #region debug-point A:dom-ready
  reportDebug("A", "web_static/app.js:DOMContentLoaded", "dom content loaded");
  // #endregion
  setupTabs();
  await bindForms();
  try {
    await loadDefaults();
  } catch (error) {
    // #region debug-point D:defaults-error
    reportDebug("D", "web_static/app.js:loadDefaults:error", "defaults load error", {
      error: error instanceof Error ? error.message : String(error),
    });
    // #endregion
    showError("agent-result", error);
  }
  try {
    await loadWorkflow();
  } catch (error) {
    // #region debug-point D:workflow-error
    reportDebug("D", "web_static/app.js:loadWorkflow:error", "workflow load error", {
      error: error instanceof Error ? error.message : String(error),
    });
    // #endregion
    const container = document.getElementById("workflow-map");
    if (container) {
      container.innerHTML = `<div class="workflow-card">链路图加载失败：${error instanceof Error ? error.message : String(error)}</div>`;
    }
  }
});
