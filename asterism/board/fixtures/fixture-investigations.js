// Loaded only by the standalone board test harness.
export function configureFixtureForm(ui, request) {
  const title = ui["investigation-title"];
  const save = ui["save-investigation"];
  const fields = document.createElement("div");
  fields.className = "investigation-fields";
  fields.innerHTML = `
    <label for="investigation-fixture">Test fixture</label>
    <select id="investigation-fixture" name="fixture">
      <option value="announcement">Sample announcement</option>
      <option value="dense">Dense announcement</option>
    </select>
    <label for="investigation-query">Filter findings (optional)</label>
    <input id="investigation-query" name="query" maxlength="160">`;
  title.after(fields);
  ui["investigation-live-fields"].hidden = true;
  ui["investigation-question"].disabled = true;
  ui["investigation-title-optional"].hidden = true;
  ui["investigation-plan-help"].hidden = true;
  title.required = true;
  save.removeAttribute("aria-describedby");
  save.textContent = "Save investigation";
  const {fixture, query} = ui["investigation-form"].elements;
  return () => request("/api/investigations", "POST", undefined, {
    title: title.value.trim(), fixture: fixture.value, query: query.value.trim(),
  });
}
