/* Songwars - type beats, kun for admin.

   Taeller de afkrydsede beats i bjaelken forneden, og "Vaelg alle i
   <genre>" krydser alle af i den genre. Uden JavaScript virker
   afkrydsningen og knappen stadig - der staar bare intet tal. */

(function () {
  "use strict";

  var count = document.getElementById("pick-count");
  var go = document.getElementById("pick-go");
  if (!count || !go) return;
  var max = 50;

  function picks() { return document.querySelectorAll("[data-pick]"); }

  function update() {
    var n = 0;
    picks().forEach(function (box) { if (box.checked) n++; });
    count.textContent = n === 0 ? "Kryds de beats af, der skal ind i hjulet"
      : n > max ? n + " valgt. Højst " + max + " ad gangen."
      : n === 1 ? "1 beat valgt" : n + " beats valgt";
    go.disabled = n === 0 || n > max;
    document.body.classList.toggle("is-picking", n > 0);
  }

  document.addEventListener("change", function (e) {
    if (e.target.matches && e.target.matches("[data-pick]")) update();
  });

  document.querySelectorAll("[data-pick-all]").forEach(function (btn) {
    var section = btn.closest("section");
    var boxes = section ? section.querySelectorAll("[data-pick]") : [];
    if (!boxes.length) return;
    btn.hidden = false;
    btn.addEventListener("click", function () {
      var all = Array.prototype.every.call(boxes, function (b) { return b.checked; });
      boxes.forEach(function (b) { b.checked = !all; });
      update();
    });
  });

  update();
})();
