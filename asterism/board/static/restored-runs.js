// A resume decision authorizes the exact plan last displayed for this workspace.
export function createRestoreReview(ui, request, route, onChange, scopeSummary) {
  const section = ui["restore-approval"];
  const review = ui["restore-review"];
  const plans = ui["restore-plans"];
  const error = ui["restore-error"];
  let context;

  function message(text = "") {
    error.textContent = text;
    error.hidden = !text;
  }

  function renderPlan(plan) {
    const item = ui["restore-plan-template"].content.cloneNode(true);
    item.querySelector("[data-scope]").append(scopeSummary(plan.scope, plan.providers));
    const budget = plan.budget;
    const usage = (used, max) => max == null ? `${used} used, uncapped` : `${used} of ${max} used`;
    item.querySelector("[data-budget]").textContent = [
      `Provider calls: ${usage(budget.used_calls, budget.max_calls)}`,
      `HTTP requests: ${usage(budget.used_network_requests, budget.max_network_requests)}`,
      `Workers: ${plan.workers}`,
      `Follow-up suggestions: ${plan.propose_follow_ups ? "enabled" : "disabled"}`,
    ].join(" · ");
    const tasks = item.querySelector("[data-tasks]");
    for (const task of plan.tasks) {
      const line = document.createElement("li");
      line.textContent = `${task.phase} · ${task.status} · ${task.label}`;
      tasks.append(line);
    }
    const approve = item.querySelector("[data-approve]");
    approve.addEventListener("click", async () => {
      const reviewed = context;
      approve.disabled = true;
      message();
      try {
        await request(route(`restored-runs/${encodeURIComponent(plan.run_id)}/approve`), "POST", undefined, {
          review_token: plan.review_token,
        });
        if (context === reviewed) {
          approve.textContent = "Resume approved";
          onChange();
        }
      } catch (err) {
        if (context === reviewed) {
          plans.replaceChildren();
          message(err.message);
        }
      }
    });
    return item;
  }

  review.addEventListener("click", async () => {
    const reviewed = context;
    review.disabled = true;
    plans.replaceChildren();
    message();
    try {
      const {runs} = await request(route("restored-runs"));
      if (context === reviewed) {
        plans.replaceChildren(...runs.map(renderPlan));
        if (!runs.length) onChange();
      }
    } catch (err) {
      if (context === reviewed) message(err.message);
    } finally {
      if (context === reviewed) review.disabled = false;
    }
  });

  return (project, heldRuns) => {
    const key = JSON.stringify([project, heldRuns.map(run => run.id)]);
    if (key === context) return;
    context = key;
    section.hidden = heldRuns.length === 0;
    plans.replaceChildren();
    message();
    review.disabled = false;
  };
}
