import {splitKeywords} from "./live.js";

const drawerLayout = matchMedia("(max-width: 74rem)");
const searchPlanRequestKey = "asterism.review-search-plan";

function investigationURL(id) {
  return `/?project=${encodeURIComponent(id)}`;
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function announce(node, text) {
  node.textContent = text;
  node.hidden = !text;
}

function errorMessage(error, fallback) {
  return error.status ? error.message : fallback;
}

function requestSearchPlan(projectId) {
  try {
    sessionStorage.setItem(searchPlanRequestKey, projectId);
  } catch {
    // The Research tab still allows the user to request a plan.
  }
}

export function takeSearchPlanRequest(projectId) {
  try {
    const pendingId = sessionStorage.getItem(searchPlanRequestKey);
    sessionStorage.removeItem(searchPlanRequestKey);
    const [navigation] = performance.getEntriesByType("navigation");
    return Boolean(projectId && pendingId === projectId && navigation?.type === "navigate");
  } catch {
    return false;
  }
}

export function createInvestigations(ui, request, projectId, onCatalogReady) {
  const sidebar = ui["investigation-sidebar"];
  const toggle = ui["toggle-investigations"];
  const dismiss = ui["close-investigations"];
  const backdrop = ui["investigations-backdrop"];
  const list = ui["investigations-list"];
  const status = ui["investigations-status"];
  const reload = ui["reload-investigations"];
  const newButton = ui["new-investigation"];
  const form = ui["investigation-form"];
  const title = ui["investigation-title"];
  const question = ui["investigation-question"];
  const keywords = ui["investigation-keywords"];
  const save = ui["save-investigation"];
  const cancelForm = ui["cancel-investigation"];
  const createError = ui["investigation-create-error"];
  const deleteDialog = ui["delete-investigation-dialog"];
  const deleteDescription = ui["delete-investigation-description"];
  const deleteError = ui["investigation-delete-error"];
  const deleteSubmit = ui["confirm-delete-investigation"];
  const deleteCancel = ui["cancel-delete-investigation"];
  let catalog;
  let open = false;
  let previousInert = [];
  let creating = false;
  let deleting = false;
  let pendingDelete;
  let createDraft = createWebDraft;

  function openDrawer() {
    if (!drawerLayout.matches || open || sidebar.inert) return;
    open = true;
    sidebar.classList.add("is-open");
    sidebar.setAttribute("role", "dialog");
    sidebar.setAttribute("aria-modal", "true");
    toggle.setAttribute("aria-expanded", "true");
    backdrop.hidden = false;
    document.body.classList.add("investigations-drawer-open");
    previousInert = [ui["skip-link"], ui.topbar, ui.workspace].map((node) => [node, node.inert]);
    for (const [node] of previousInert) node.inert = true;
    dismiss.focus();
  }

  function closeDrawer(restoreFocus = true) {
    if (!open) return;
    open = false;
    sidebar.classList.remove("is-open");
    sidebar.removeAttribute("role");
    sidebar.removeAttribute("aria-modal");
    toggle.setAttribute("aria-expanded", "false");
    backdrop.hidden = true;
    document.body.classList.remove("investigations-drawer-open");
    for (const [node, wasInert] of previousInert) node.inert = wasInert;
    previousInert = [];
    if (restoreFocus) (drawerLayout.matches ? toggle : newButton).focus({preventScroll: true});
  }

  function setForm(visible, focus = true) {
    form.hidden = !visible;
    newButton.setAttribute("aria-expanded", String(visible));
    announce(createError, "");
    if (focus) (visible ? (question.disabled ? title : question) : newButton).focus();
  }

  function confirmDelete(investigation, button) {
    pendingDelete = {investigation, button};
    announce(deleteError, "");
    deleteDescription.textContent = `“${investigation.title}” will be removed from the saved list and access will be disabled. Its audit records and captured evidence stay in workspace storage.`;
    deleteDialog.showModal();
    deleteCancel.focus();
  }

  function savedRow(investigation, activeId) {
    const row = element("li", "investigation-item");
    const link = element("a", "investigation-link");
    link.href = investigationURL(investigation.id);
    link.dataset.project = investigation.id;
    if (investigation.id === activeId) link.setAttribute("aria-current", "page");
    link.append(element("span", "investigation-name", investigation.title));
    const remove = element("button", "investigation-remove");
    remove.type = "button";
    remove.setAttribute("aria-label", `Delete ${investigation.title}`);
    remove.title = "Delete investigation";
    const mark = element("span", "", "×");
    mark.setAttribute("aria-hidden", "true");
    remove.append(mark);
    remove.addEventListener("click", () => confirmDelete(investigation, remove));
    row.append(link, remove);
    return row;
  }

  function renderCatalog() {
    const activeId = projectId || catalog.default_id;
    list.replaceChildren(...catalog.investigations.map((row) => savedRow(row, activeId)));
    if (catalog.investigations.length) {
      announce(status, "");
    } else {
      announce(status, "No saved investigations yet.");
      setForm(true, false);
    }
  }

  async function load() {
    list.setAttribute("aria-busy", "true");
    reload.hidden = true;
    if (!catalog) announce(status, "Loading saved investigations…");
    try {
      const saved = await request("/api/investigations");
      const firstLoad = !catalog;
      if (firstLoad) {
        if (saved.live_available === false) {
          const {configureFixtureForm} = await import("/fixture-investigations.js");
          createDraft = configureFixtureForm(ui, request);
        }
        newButton.disabled = false;
      }
      catalog = saved;
      renderCatalog();
      if (firstLoad) onCatalogReady(catalog);
      return catalog;
    } catch (error) {
      announce(status, errorMessage(error, "Saved investigations could not be loaded."));
      reload.hidden = false;
      return null;
    } finally {
      list.setAttribute("aria-busy", "false");
    }
  }

  function createWebDraft() {
    const draft = question.value.trim();
    return request("/api/live/investigations", "POST", undefined, {
      title: title.value.trim() || Array.from(draft.replace(/\s+/g, " ")).slice(0, title.maxLength).join(""),
      question: draft,
      keywords: splitKeywords(keywords.value),
    });
  }

  async function saveInvestigation(event) {
    event.preventDefault();
    if (creating || !catalog) return;
    const live = catalog.live_available !== false;
    const requiredInput = live ? question : title;
    if (!requiredInput.value.trim()) {
      announce(createError, live ? "Enter a research question." : "Enter a title for the investigation.");
      requiredInput.focus();
      return;
    }
    creating = true;
    save.disabled = true;
    const submitLabel = save.textContent;
    save.textContent = live ? "Opening plan…" : "Saving…";
    newButton.disabled = true;
    cancelForm.disabled = true;
    announce(createError, "");
    try {
      const created = await createDraft();
      if (live && event.submitter === save) requestSearchPlan(created.id);
      window.location.assign(investigationURL(created.id));
    } catch (error) {
      announce(createError, errorMessage(error, "The investigation could not be saved."));
      creating = false;
      save.disabled = false;
      save.textContent = submitLabel;
      newButton.disabled = false;
      cancelForm.disabled = false;
      save.focus();
    }
  }

  async function deleteInvestigation() {
    if (!pendingDelete || deleting) return;
    const {investigation} = pendingDelete;
    const activeId = projectId || catalog.default_id;
    deleting = true;
    deleteSubmit.disabled = true;
    deleteSubmit.textContent = "Deleting…";
    deleteCancel.disabled = true;
    announce(deleteError, "");
    try {
      await request(`/api/investigations/${encodeURIComponent(investigation.id)}`, "DELETE");
      if (investigation.id === activeId) {
        window.location.replace("/");
        return;
      }
      pendingDelete = undefined;
      deleteDialog.close();
      catalog = {...catalog, investigations: catalog.investigations.filter((row) => row.id !== investigation.id)};
      renderCatalog();
      newButton.focus({preventScroll: true});
      await load();
    } catch (error) {
      announce(deleteError, errorMessage(error, "The investigation could not be deleted."));
    } finally {
      deleting = false;
      deleteSubmit.disabled = false;
      deleteSubmit.textContent = "Delete investigation";
      deleteCancel.disabled = false;
    }
  }

  toggle.addEventListener("click", openDrawer);
  dismiss.addEventListener("click", () => closeDrawer());
  backdrop.addEventListener("click", () => closeDrawer());
  drawerLayout.addEventListener("change", () => {
    if (!drawerLayout.matches) closeDrawer();
  });
  sidebar.addEventListener("keydown", (event) => {
    if (!open || deleteDialog.open) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeDrawer();
    } else if (event.key === "Tab") {
      const controls = [...sidebar.querySelectorAll("button, a[href], input, select, textarea")]
        .filter((control) => !control.disabled && control.getClientRects().length);
      const focusIndex = controls.indexOf(document.activeElement);
      if (event.shiftKey ? focusIndex <= 0 : focusIndex === controls.length - 1) {
        event.preventDefault();
        controls.at(event.shiftKey ? -1 : 0)?.focus();
      }
    }
  });
  newButton.addEventListener("click", () => setForm(form.hidden));
  cancelForm.addEventListener("click", () => {
    form.reset();
    setForm(false);
  });
  form.addEventListener("submit", saveInvestigation);
  reload.addEventListener("click", async () => {
    const loaded = await load();
    (loaded ? list.querySelector("a") || newButton : reload).focus();
  });
  deleteSubmit.addEventListener("click", deleteInvestigation);
  deleteCancel.addEventListener("click", () => deleteDialog.close());
  deleteDialog.addEventListener("cancel", (event) => {
    if (deleting) event.preventDefault();
  });
  deleteDialog.addEventListener("close", () => {
    pendingDelete?.button.focus({preventScroll: true});
    pendingDelete = undefined;
  });
  return {load, closeDrawer};
}
