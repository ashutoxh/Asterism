const storageKey = "asterism.workspace-access";
const launchFragment = /^#access=([\w-]{43})$/;

function openSession() {
  const match = launchFragment.exec(location.hash);
  if (match) history.replaceState(history.state, "", location.pathname + location.search);
  try {
    if (match) sessionStorage.setItem(storageKey, match[1]);
    return sessionStorage.getItem(storageKey);
  } catch {
    // Storage can be disabled. The launch link still works in the current page.
    return match?.[1] || null;
  }
}

let token = openSession();
window.addEventListener("hashchange", () => {
  if (launchFragment.test(location.hash)) location.reload();
});

export async function workspaceFetch(path, options = {}) {
  const url = new URL(path, location.origin);
  if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) {
    throw new Error("Invalid workspace request.");
  }
  const headers = new Headers(options.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(url, {
    ...options, headers, mode: "same-origin", credentials: "omit", redirect: "error",
  });
  if (response.status === 401) {
    token = null;
    try {
      sessionStorage.removeItem(storageKey);
    } catch {
      // Storage may be disabled or inaccessible.
    }
    const dialog = document.querySelector("#workspace-locked");
    if (dialog && !dialog.open) dialog.showModal();
  }
  return response;
}
