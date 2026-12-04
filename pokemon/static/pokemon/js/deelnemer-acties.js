/**
 * Snelle acties in de dropdown van een bestelling (deelnemerslijst en bezoekersprofiel):
 * aanwezigheid aan/uit zetten en tickets of een hele bestelling verwijderen.
 */
(function () {
  function csrfToken() {
    var cookie = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (cookie) return decodeURIComponent(cookie[1]);
    var veld = document.querySelector("[name=csrfmiddlewaretoken]");
    return veld ? veld.value : "";
  }

  function post(url) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrfToken(), "X-Requested-With": "XMLHttpRequest" },
    }).then(function (antwoord) {
      return antwoord.json().catch(function () { return {}; }).then(function (data) {
        if (!antwoord.ok) throw new Error(data.fout || antwoord.status);
        return data;
      });
    });
  }

  function toonAanwezig(knop, aanwezig) {
    knop.setAttribute("aria-pressed", aanwezig ? "true" : "false");
    knop.classList.toggle("dn-badge--groen", aanwezig);
    knop.classList.toggle("dn-badge--grijs", !aanwezig);
    knop.querySelector("[data-label]").textContent = aanwezig ? knop.dataset.aan : knop.dataset.uit;
    knop.querySelector("[data-icoon]").textContent = aanwezig ? "check_circle" : "radio_button_unchecked";

    var bestelling = knop.closest(".dn-order");
    var teller = bestelling && bestelling.querySelector("[data-aanwezig-teller]");
    if (!teller) return;
    var knoppen = bestelling.querySelectorAll("[data-aanwezig-url]");
    var aantal = Array.prototype.filter.call(knoppen, function (k) {
      return k.getAttribute("aria-pressed") === "true";
    }).length;
    teller.textContent = aantal + "/" + knoppen.length;
    teller.parentElement.classList.toggle("is-alles", aantal === knoppen.length);
  }

  document.addEventListener("click", function (event) {
    var toggle = event.target.closest("[data-aanwezig-url]");
    if (toggle) {
      event.preventDefault();
      toggle.disabled = true;
      post(toggle.dataset.aanwezigUrl)
        .then(function (data) { toonAanwezig(toggle, data.attended); })
        .catch(function () { window.alert(toggle.dataset.fout); })
        .finally(function () { toggle.disabled = false; });
      return;
    }

    var mail = event.target.closest("[data-mail-url]");
    if (mail) {
      event.preventDefault();
      if (!window.confirm(mail.dataset.bevestig)) return;
      mail.disabled = true;
      post(mail.dataset.mailUrl)
        .then(function () {
          mail.querySelector("[data-label]").textContent = mail.dataset.klaar;
          mail.querySelector("[data-icoon]").textContent = "mark_email_read";
        })
        .catch(function (fout) { window.alert(mail.dataset.fout + " " + fout.message); })
        .finally(function () { mail.disabled = false; });
      return;
    }

    var verwijder = event.target.closest("[data-verwijder-url]");
    if (verwijder) {
      event.preventDefault();
      if (!window.confirm(verwijder.dataset.bevestig)) return;
      verwijder.disabled = true;
      post(verwijder.dataset.verwijderUrl)
        .then(function () { window.location.reload(); })
        .catch(function () {
          window.alert(verwijder.dataset.fout);
          verwijder.disabled = false;
        });
    }
  });
})();
