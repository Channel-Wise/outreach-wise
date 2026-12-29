/* Shared UI helpers. In-page confirmation instead of window.confirm(), which some embedded
   browsers block (it returns false immediately, so the action silently never happens). */
(() => {
  "use strict";

  let dialog = null;
  function build() {
    dialog = document.createElement("dialog");
    dialog.className = "modal confirm";
    dialog.innerHTML = `
      <form method="dialog">
        <div class="modal-body"><p class="confirm-text"></p></div>
        <div class="modal-foot">
          <button class="btn ghost" value="no">Cancel</button>
          <button class="btn primary" value="yes" data-ok>OK</button>
        </div>
      </form>`;
    document.body.append(dialog);
  }

  /** ask("Delete this?", {ok: "Delete", danger: true}) -> Promise<boolean> */
  window.ask = (message, { ok = "OK", danger = false } = {}) =>
    new Promise((resolve) => {
      if (!dialog) build();
      dialog.querySelector(".confirm-text").textContent = message;
      const okButton = dialog.querySelector("[data-ok]");
      okButton.textContent = ok;
      okButton.className = `btn ${danger ? "danger" : "primary"}`;
      dialog.returnValue = "";
      dialog.addEventListener("close", () => resolve(dialog.returnValue === "yes"), { once: true });
      dialog.showModal();
      okButton.focus();
    });

  // <form data-confirm="..."> and <button data-confirm="..."> ask before submitting.
  document.addEventListener("submit", async (event) => {
    const form = event.target;
    const submitter = event.submitter;
    const message = submitter?.dataset.confirm || form.dataset.confirm;
    if (!message || form.dataset.confirmed) return;
    event.preventDefault();
    const danger = (submitter || form).matches(".danger-text, .danger, [data-danger]") || !!form.querySelector(".danger-text");
    if (await window.ask(message, { ok: submitter?.dataset.ok || form.dataset.ok || "Continue", danger })) {
      form.dataset.confirmed = "1";
      form.requestSubmit(submitter || undefined);
      delete form.dataset.confirmed;
    }
  });
})();

/* Inbox picker (inbox_picker() in _macros.html): says what the current choice amounts to, and
   stops the form when "Only chosen inboxes" has nothing ticked. The server checks that too. */
(() => {
  "use strict";

  function update(picker) {
    const chosen = picker.querySelector("input[value=chosen]");
    const boxes = [...picker.querySelectorAll("input[name=account_id]")];
    const picked = chosen.checked ? boxes.filter((box) => box.checked) : boxes;
    const sending = picked.filter((box) => box.dataset.enabled === "1");
    const paused = picked.length - sending.length;
    const perDay = sending.reduce((sum, box) => sum + Number(box.dataset.limit), 0);
    const none = !picked.length;

    const count = chosen.checked
      ? `${picked.length} of ${boxes.length} chosen`
      : `${boxes.length} inbox${boxes.length === 1 ? "" : "es"}`;
    const parts = [count];
    if (sending.length) parts.push(`up to ${perDay.toLocaleString("en-US")}/day`);
    if (paused) parts.push(sending.length ? `${paused} paused` : "all paused, nothing will be sent");

    const summary = picker.querySelector(".inbox-summary");
    summary.textContent = none ? "Choose at least one inbox." : parts.join(" · ");
    summary.classList.toggle("bad", none);
    summary.classList.toggle("warn", !none && !sending.length);
    summary.hidden = false;
    chosen.setCustomValidity(none ? "Choose at least one inbox, or use all inboxes." : "");
  }

  for (const picker of document.querySelectorAll(".inbox-picker:has(.inbox-list)")) {
    update(picker);
    picker.addEventListener("change", () => {
      picker.classList.add("touched"); // animate only what the user did, not the page load
      update(picker);
    });
  }
})();
