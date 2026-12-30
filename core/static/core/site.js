// Behaviour shared by every page: one account per browser, confirmations and check-in buttons.

// ---- 1. One account per browser -------------------------------------------------------------
// All tabs of a browser share one login. When another account logs in (or this one logs out) in
// another tab, this page would still show the old person's data and its buttons would act for the
// new person. So each page says which account it was made for, and covers itself if that changes.
const pageAccount = document.body.dataset.account;            // the user's id, or "" when logged out
const accountChanged = document.getElementById("account-changed");

function checkAccount() {
  const current = localStorage.getItem("account");
  if (current !== null && current !== pageAccount && !accountChanged.open) accountChanged.showModal();
}
if (performance.getEntriesByType("navigation")[0]?.type !== "back_forward") {
  localStorage.setItem("account", pageAccount);               // a fresh page: the server knows best
}
accountChanged.addEventListener("cancel", event => event.preventDefault());   // Escape must not close it
window.addEventListener("storage", checkAccount);             // sent when another tab changes the value
window.addEventListener("pageshow", checkAccount);            // sent after the browser's Back button
document.addEventListener("visibilitychange", checkAccount);

// ---- 2. "Are you sure you want to ...?" -----------------------------------------------------
// Any form with data-confirm="question" is only sent after the user agrees.
const confirmBox = document.getElementById("confirm");
const confirmReason = document.getElementById("confirm-reason");
let waitingForm = null, waitingButton = null;

document.addEventListener("submit", function (event) {
  const form = event.target;
  if (event.defaultPrevented || !form.dataset.confirm) return;
  if (form.dataset.agreed) { delete form.dataset.agreed; return; }
  event.preventDefault();
  waitingForm = form;
  waitingButton = event.submitter;
  document.getElementById("confirm-question").textContent = form.dataset.confirm;
  confirmReason.hidden = !form.elements.reason;               // cancelling a lesson also asks why
  confirmReason.querySelector("input").value = "";
  confirmBox.showModal();
});
document.getElementById("confirm-no").addEventListener("click", () => confirmBox.close());
document.getElementById("confirm-yes").addEventListener("click", function () {
  if (waitingForm.elements.reason) waitingForm.elements.reason.value = confirmReason.querySelector("input").value;
  waitingForm.dataset.agreed = "yes";
  confirmBox.close();
  waitingForm.requestSubmit(waitingButton);
});

// ---- 3. Check-in buttons that open by themselves --------------------------------------------
// The server decides whether a check-in is allowed; this only saves the user a page refresh.
for (const form of document.querySelectorAll("[data-opens-in]")) {
  const wait = Number(form.dataset.opensIn) * 1000;
  if (wait > 2 ** 31 - 1) continue;                           // longer than a timer can count (24 days)
  setTimeout(function () {
    form.querySelector("button").disabled = false;
    form.querySelector(".opens-at")?.remove();
  }, wait);
}
