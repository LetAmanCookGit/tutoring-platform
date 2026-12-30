// The accessibility menu. The settings are classes on <html> (see the end of style.css) and are
// kept in this browser, because they belong to the person at this screen, also before the login.
const a11y = (function () {
  const names = ["contrast", "grey", "font", "spacing", "links", "cursor", "still", "guide"];
  let settings = {size: 100};
  try { settings = {...settings, ...JSON.parse(localStorage.getItem("accessibility"))}; } catch (e) { /* no storage */ }

  function apply() {
    for (const name of names) document.documentElement.classList.toggle("a11y-" + name, Boolean(settings[name]));
    // All sizes on the site are in rem, so this one number makes everything larger
    document.documentElement.style.fontSize = settings.size === 100 ? "" : settings.size + "%";
  }
  apply();                                        // now, before the page is drawn, so nothing jumps

  document.addEventListener("DOMContentLoaded", function () {
    const panel = document.getElementById("a11y"), opener = document.getElementById("a11y-open");
    const guide = document.getElementById("a11y-guide"), reader = document.getElementById("a11y-read");

    function update() {
      apply();
      try { localStorage.setItem("accessibility", JSON.stringify(settings)); } catch (e) { /* not kept */ }
      document.getElementById("a11y-size").textContent = settings.size + "%";
      for (const button of panel.querySelectorAll("[data-setting]")) {
        button.setAttribute("aria-pressed", Boolean(settings[button.dataset.setting]));
      }
      guide.hidden = !settings.guide;
      window.dispatchEvent(new Event("resize"));  // the calendar measures its columns again
    }
    function toggle(open) {
      panel.hidden = !open;
      opener.setAttribute("aria-expanded", open);
      (open ? document.getElementById("a11y-close") : opener).focus();
    }

    // ---- Read aloud: the page is read line by line, because browsers stop in long texts
    function stopReading() {
      window.speechSynthesis?.cancel();
      reader.setAttribute("aria-pressed", "false");
    }
    function startReading() {
      const chosen = String(window.getSelection()).trim();      // selected text, or else the whole page
      const lines = (chosen || document.querySelector("main").innerText).split("\n").filter(line => line.trim());
      if (!window.speechSynthesis || !lines.length) return;
      speechSynthesis.cancel();
      lines.forEach(function (line, i) {
        const speech = new SpeechSynthesisUtterance(line);
        speech.lang = document.documentElement.lang === "zh-hans" ? "zh-CN" : "en-GB";
        if (i === lines.length - 1) speech.onend = stopReading;
        speechSynthesis.speak(speech);
      });
      reader.setAttribute("aria-pressed", "true");
    }
    reader.addEventListener("mousedown", event => event.preventDefault());    // keeps the selected text
    reader.addEventListener("click", () => reader.getAttribute("aria-pressed") === "true" ? stopReading() : startReading());
    window.addEventListener("pagehide", stopReading);

    opener.addEventListener("click", () => toggle(panel.hidden));
    document.getElementById("a11y-close").addEventListener("click", () => toggle(false));
    document.addEventListener("keydown", event => { if (event.key !== "Escape") return;
      if (!panel.hidden) toggle(false);
      else if (settings.guide) { settings.guide = false; update(); }          // a quick way out of the guide
    });
    // "pointermove" also follows a finger or a pen
    document.addEventListener("pointermove", event => { guide.style.top = event.clientY + "px"; });
    panel.addEventListener("click", function (event) {
      const button = event.target.closest("button");
      if (button?.dataset.setting) settings[button.dataset.setting] = !settings[button.dataset.setting];
      else if (button?.dataset.size) settings.size = Math.min(150, Math.max(80, settings.size + Number(button.dataset.size)));
      else if (button?.id === "a11y-reset") { settings = {size: 100}; stopReading(); }
      else return;
      update();
    });
    update();
  });
})();
