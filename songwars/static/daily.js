/* Songwars - dagens udfordring: uret til midnat, filnavnet i feltet og
   flammerne til de andres numre. Resten er almindelige formularer. */

(function () {
  "use strict";

  var CSRF = (document.querySelector('meta[name="csrf"]') || {}).content || "";

  /* ---------- Uret: tid til midnat, efter serverens ur ---------- */
  var clockNode = document.getElementById("daily-clock");
  if (clockNode) {
    var ends = parseInt(clockNode.dataset.ends, 10);
    var offset = parseInt(clockNode.dataset.now, 10) - Date.now();
    var tick = function () {
      var left = Math.max(0, ends - (Date.now() + offset));
      var h = Math.floor(left / 3600000), m = Math.floor(left / 60000) % 60, s = Math.floor(left / 1000) % 60;
      clockNode.textContent = left > 0
        ? "Slutter om " + (h ? h + " t " : "") + m + " min" + (h ? "" : " " + s + " s")
        : "Dagen er slut. En ny udfordring er klar.";
      clockNode.classList.toggle("is-hot", left > 0 && left < 3600000);
    };
    tick();
    setInterval(tick, 1000);
  }

  /* ---------- Filnavnet i feltet ---------- */
  document.querySelectorAll("input[data-drop]").forEach(function (input) {
    var label = input.parentNode.querySelector("[data-drop-label]");
    input.addEventListener("change", function () {
      if (input.files[0] && label) label.textContent = input.files[0].name;
    });
  });

  /* ---------- Flammer ---------- */
  var list = document.querySelector(".daily-entries");
  if (!list) return;
  var url = list.dataset.voteUrl;

  function paint(group, flames) {
    group.querySelectorAll(".rate__btn").forEach(function (b) {
      var n = parseInt(b.dataset.flames, 10);
      b.classList.toggle("is-lit", !!flames && n <= flames);
      b.setAttribute("aria-checked", flames === n ? "true" : "false");
    });
  }

  list.addEventListener("click", function (event) {
    var b = event.target.closest(".rate__btn");
    if (!b) return;
    var group = b.closest(".rate");
    var status = group.parentNode.querySelector(".track__status");
    var before = parseInt(group.dataset.flames, 10) || null;
    var flames = parseInt(b.dataset.flames, 10);
    paint(group, flames);
    if (window.SW && window.SW.burst) window.SW.burst(b, flames);
    status.textContent = "Gemmer …";
    fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json",
                 "X-CSRF-Token": CSRF, "X-Requested-With": "fetch" },
      body: JSON.stringify({ entry: group.dataset.entry, flames: flames })
    }).then(function (res) {
      return res.json().then(function (d) { return { ok: res.ok, d: d }; },
                             function () { return { ok: false, d: null }; });
    }).then(function (r) {
      if (!r.ok) throw new Error((r.d && r.d.error) || "Flammerne blev ikke gemt.");
      group.dataset.flames = String(flames);
      status.textContent = flames + (flames === 1 ? " flamme" : " flammer") + " · gemt";
    }).catch(function (err) {
      paint(group, before);
      status.textContent = err.message || "Flammerne blev ikke gemt. Prøv igen.";
    });
  });
})();
