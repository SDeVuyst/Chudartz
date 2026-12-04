// Aanbod-editor in het evenementformulier: schrijft de gekozen volgorde naar het verborgen veld.
document.addEventListener("DOMContentLoaded", () => {
  const potlood =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>';

  document.querySelectorAll("[data-aanbod-editor]").forEach((root) => {
    const input = root.querySelector('input[type="hidden"]');
    const boot = JSON.parse(document.getElementById(`${input.id}_boot`).textContent);
    const catalogusEl = root.querySelector("[data-catalogus]");
    const gekozenEl = root.querySelector("[data-gekozen]");
    const aantalEl = root.querySelector("[data-aantal]");
    const perId = new Map(boot.catalogus.map((item) => [item.id, item]));
    let gekozen = input.value.split(",").map(Number).filter((id) => perId.has(id));
    let sortable = null;

    const esc = (tekst) =>
      String(tekst).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
    const icoon = (item) =>
      item.icoon
        ? `<img class="ae-item__icon" src="${esc(item.icoon)}" alt="">`
        : `<span class="ae-item__icon ae-item__icon--fallback" aria-hidden="true">${esc(item.naam.charAt(0))}</span>`;

    const bewaar = () => {
      input.value = gekozen.join(",");
      input.dispatchEvent(new Event("change", { bubbles: true }));
    };

    const render = () => {
      catalogusEl.innerHTML = boot.catalogus.length
        ? boot.catalogus
            .map((item) => {
              const aan = gekozen.includes(item.id);
              return `<div class="ae-item${aan ? " is-selected" : ""}" data-id="${item.id}" role="checkbox" tabindex="0" aria-checked="${aan}">
                <span class="ae-check" aria-hidden="true"></span>${icoon(item)}
                <span class="ae-item__name">${esc(item.naam)}</span>
                <a class="ae-item__edit" href="${esc(item.editUrl)}" target="_blank" rel="noopener" title="Bewerken" aria-label="${esc(item.naam)} bewerken">${potlood}</a></div>`;
            })
            .join("")
        : '<p class="ae-empty">Nog geen catalogusitems. Maak er een aan via Nieuw item.</p>';

      gekozenEl.innerHTML = gekozen.length
        ? gekozen
            .map((id, i) => {
              const item = perId.get(id);
              return `<div class="ae-item" data-id="${item.id}">
                <span class="ae-item__handle" title="Sleep om te ordenen" aria-hidden="true">⠿</span>
                <span class="ae-nr">${i + 1}</span>${icoon(item)}
                <span class="ae-item__name">${esc(item.naam)}</span>
                <button type="button" class="ae-item__remove" title="Verwijderen" aria-label="${esc(item.naam)} verwijderen">×</button></div>`;
            })
            .join("")
        : '<p class="ae-empty">Nog niets gekozen. Zonder items blijft de sectie verborgen op de site.</p>';
      aantalEl.textContent = gekozen.length ? `(${gekozen.length})` : "";

      sortable?.destroy();
      sortable = gekozen.length
        ? Sortable.create(gekozenEl, {
            animation: 150,
            handle: ".ae-item__handle",
            onEnd: () => {
              gekozen = [...gekozenEl.querySelectorAll(".ae-item")].map((el) => Number(el.dataset.id));
              bewaar();
              render();
            },
          })
        : null;
    };

    const wissel = (id) => {
      gekozen = gekozen.includes(id) ? gekozen.filter((g) => g !== id) : [...gekozen, id];
      bewaar();
      render();
    };
    catalogusEl.addEventListener("click", (ev) => {
      const el = ev.target.closest(".ae-item");
      if (el && !ev.target.closest(".ae-item__edit")) wissel(Number(el.dataset.id));
    });
    catalogusEl.addEventListener("keydown", (ev) => {
      const el = ev.target.closest(".ae-item");
      if (el && ev.target === el && (ev.key === "Enter" || ev.key === " ")) {
        ev.preventDefault();
        wissel(Number(el.dataset.id));
        catalogusEl.querySelector(`[data-id="${el.dataset.id}"]`)?.focus();
      }
    });
    gekozenEl.addEventListener("click", (ev) => {
      const knop = ev.target.closest(".ae-item__remove");
      if (knop) wissel(Number(knop.closest(".ae-item").dataset.id));
    });

    render();
  });
});
