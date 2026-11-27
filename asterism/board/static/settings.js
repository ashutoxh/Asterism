const settingsPath = "/api/live/settings";
const workerLabels = {running: "Running", stopped: "Stopped", external: "Managed externally"};
const credentialLabels = {
  workspace: "Key saved for this workspace",
  environment: "Using a key from the environment",
};

function element(tag, text, className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function notice(node, text, failed = false) {
  node.textContent = text;
  node.hidden = !text;
  node.dataset.error = String(failed);
}

function healthRow(label, status, ready, detail) {
  const row = document.createElement("div");
  const state = element("dd", status, "settings-status");
  state.dataset.ready = String(ready);
  row.append(element("dt", label), state);
  if (detail) row.append(element("dd", detail, "settings-note"));
  return row;
}

function createCard(template, id) {
  const panel = template.content.firstElementChild.cloneNode(true);
  panel.dataset.provider = id;
  const field = (name) => panel.querySelector(`[data-provider-${name}]`);
  return {
    panel, form: panel.querySelector("form"), label: field("label"), status: field("status"),
    model: field("model"), key: field("key"), source: field("source"),
    save: panel.querySelector('[type="submit"]'), reset: field("reset"), test: field("test"),
    testHelp: field("test-help"), feedback: field("feedback"),
  };
}

export function createProviderSettings(ui, request, onChanged) {
  const trigger = ui["open-provider-settings"];
  const dialog = ui["provider-settings-dialog"];
  const refreshButton = ui["settings-refresh-health"];
  const healthStatus = ui["settings-health-status"];
  const cards = new Map();
  let busy = false;

  function updateCardControls(card) {
    const changed = card.model.value.trim() !== card.model.defaultValue || Boolean(card.key.value.trim());
    card.model.disabled = busy;
    card.key.disabled = busy;
    card.save.disabled = busy || !changed;
    card.reset.disabled = busy;
    card.test.disabled = busy || !card.provider.ready || changed;
    if (!card.test.hidden) {
      card.testHelp.textContent = changed
        ? "Save settings before testing API access."
        : "Checks access to the configured model.";
    }
  }

  function setBusy(value) {
    busy = value;
    refreshButton.disabled = busy;
    for (const card of cards.values()) updateCardControls(card);
  }

  function restoreControlFocus(fallback) {
    if (dialog.open && !dialog.contains(document.activeElement)) fallback.focus({preventScroll: true});
  }

  function bindCard(id, card) {
    const path = `${settingsPath}/${encodeURIComponent(id)}`;
    async function change(method, body) {
      if (busy) return;
      const saving = method === "PUT";
      notice(card.feedback, saving ? "Saving settings…" : "Resetting settings…");
      setBusy(true);
      try {
        const snapshot = await request(path, method, undefined, body);
        render(snapshot, id);
        notice(card.feedback, saving ? "Settings saved." : "Workspace settings removed.");
        onChanged();
      } catch (error) {
        const fallback = saving ? "Could not save settings. Check the model ID and key." : "Could not reset settings.";
        notice(card.feedback, error.status === 409 ? error.message : fallback, true);
      } finally {
        setBusy(false);
        restoreControlFocus(card.model);
      }
    }

    card.form.addEventListener("input", () => {
      notice(card.feedback, "");
      updateCardControls(card);
    });
    card.form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (card.save.disabled) return;
      const model = card.model.value.trim();
      const key = card.key.value.trim();
      card.key.value = "";
      if (!model || (card.key.required && !key)) {
        notice(card.feedback, "Enter a model ID and API key.", true);
        updateCardControls(card);
        (model ? card.key : card.model).focus();
        return;
      }
      change("PUT", key ? {model, api_key: key} : {model});
    });
    card.reset.addEventListener("click", () => {
      card.key.value = "";
      change("DELETE");
    });
    card.test.addEventListener("click", async () => {
      if (card.test.disabled || card.test.hidden) return;
      notice(card.feedback, "Checking API access…");
      setBusy(true);
      try {
        const result = await request(`${path}/test`, "POST");
        notice(card.feedback, result.message, !result.ok);
      } catch {
        notice(card.feedback, "Could not check API access. Verify the saved settings and try again.", true);
      } finally {
        setBusy(false);
        restoreControlFocus(card.test);
      }
    });
  }

  function render({providers, workspace}, resetId) {
    const {database_ready: databaseReady, worker} = workspace;
    const health = [
      healthRow("Database", databaseReady ? "Ready" : "Unavailable", databaseReady),
      healthRow("Research worker", workerLabels[worker] || "Unavailable", worker === "running"),
    ];
    for (const [id, provider] of Object.entries(providers)) {
      const status = provider.ready ? "Ready" : "Setup required";
      if (!provider.configurable) {
        health.push(healthRow(provider.label, status, provider.ready, provider.ready ? "" : provider.requirement));
        continue;
      }
      let card = cards.get(id);
      if (!card) {
        card = createCard(ui["settings-provider-template"], id);
        bindCard(id, card);
        cards.set(id, card);
        ui["settings-api-providers"].append(card.panel);
      }
      card.provider = provider;
      card.label.textContent = provider.label;
      card.status.textContent = provider.ready ? "Configured" : status;
      card.status.dataset.ready = String(provider.ready);
      const modelWasEdited = card.model.value !== card.model.defaultValue;
      card.model.defaultValue = provider.model || "";
      if (id === resetId || !modelWasEdited) card.model.value = card.model.defaultValue;
      card.key.required = !provider.credential_source;
      card.key.placeholder = provider.credential_source ? "Leave blank to keep the current key" : "";
      notice(card.source, credentialLabels[provider.credential_source] || "");
      card.reset.hidden = !provider.customized;
      card.test.hidden = !provider.can_test;
      card.testHelp.hidden = !provider.can_test;
      updateCardControls(card);
    }
    ui["settings-health-list"].replaceChildren(...health);
    ui["settings-api-section"].hidden = !cards.size;
  }

  async function refresh() {
    if (busy) return;
    notice(healthStatus, "Checking local health…");
    setBusy(true);
    try {
      render(await request(settingsPath));
      notice(healthStatus, "");
    } catch {
      notice(healthStatus, "Could not load provider settings. Try Refresh health again.", true);
    } finally {
      setBusy(false);
      restoreControlFocus(refreshButton);
    }
  }

  trigger.addEventListener("click", () => {
    dialog.showModal();
    refresh();
  });
  refreshButton.addEventListener("click", refresh);
  ui["close-provider-settings"].addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => {
    for (const card of cards.values()) {
      card.form.reset();
      notice(card.feedback, "");
      updateCardControls(card);
    }
    trigger.focus({preventScroll: true});
  });
}
