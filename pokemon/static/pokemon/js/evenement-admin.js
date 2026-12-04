// Evenement-admin: schakelt niet-relevante velden uit, toont enkel de velden van de gekozen
// zaalplan-optie, zet een vinkje per tab en opent de tab met een validatiefout.
document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("evenement_form");
  if (!form) return;

  // MoneyWidget rendert <naam>_0 (bedrag) en <naam>_1 (munt).
  const inputs = (names) =>
    names.flatMap((n) => [n, `${n}_0`, `${n}_1`]).flatMap((n) => [...form.querySelectorAll(`[name="${n}"]`)]);
  const checked = (name) => !!form.querySelector(`[name="${name}"]`)?.checked;
  const zaalplanAan = () => form.querySelector('[name="standhouder_zaalplan_actief"]:checked')?.value === "True";
  const rij = (name) => form.querySelector(`.form-row.field-${name}`);

  const rules = [
    {
      fields: inputs(["standhouder_prijs_btw_percentage"]),
      off: () => !checked("standhouder_prijs_excl_btw"),
    },
  ];

  // Met of zonder zaalplan is een exclusieve keuze: enkel de velden van die keuze zijn zichtbaar.
  const metZaalplan = ["zaalplan_overzicht"].map(rij).filter(Boolean);
  const zonderZaalplan = [
    "standhouder_prijs_per_tafel",
    "standhouder_borg_per_tafel",
    "standhouder_prijs_excl_btw",
    "standhouder_prijs_btw_percentage",
  ]
    .map(rij)
    .filter(Boolean);
  // De velden van elke keuze staan in het paneel van die keuze (zie keuze_kaarten.html).
  form.querySelector('.ev-keuze__paneel[data-keuze="True"] [data-keuze-body]')?.append(...metZaalplan);
  form.querySelector('.ev-keuze__paneel[data-keuze="False"] [data-keuze-body]')?.append(...zonderZaalplan);
  const toon = (el, zichtbaar) => el.classList.toggle("ev-verborgen", !zichtbaar);

  const apply = () => {
    rules.forEach((r) => r.fields.forEach((el) => (el.disabled = r.off())));
    const aan = zaalplanAan();
    metZaalplan.forEach((el) => toon(el, aan));
    zonderZaalplan.forEach((el) => toon(el, !aan));
    form.querySelectorAll(".ev-keuze__paneel").forEach((paneel) => {
      paneel.classList.toggle("is-gekozen", paneel.querySelector("input").checked);
    });
    form.querySelector("[data-subtab-zaalplan]")?.toggleAttribute("hidden", !aan);
  };
  apply();
  form.addEventListener("change", apply);

  // Knoppen die een subtab openen, bv. "Zaalplan bewerken" in de Tafels-subtab.
  form.addEventListener("click", (ev) => {
    const knop = ev.target.closest("[data-open-subtab]");
    if (!knop) return;
    const lijst = knop.closest("[x-data]");
    [...lijst.querySelectorAll(":scope > ul a")]
      .find((a) => a.getAttribute("x-on:click").startsWith(`openTab = '${knop.dataset.openSubtab}'`))
      ?.click();
    window.scrollTo({ top: lijst.getBoundingClientRect().top + window.scrollY - 80 });
  });

  // Samenvatting van het zaalplan in de Tafels-subtab, live bijgewerkt door zaalplan-admin.js.
  const werkZaalplanBij = (grid) => {
    const samenvatting = form.querySelector("[data-zaalplan-samenvatting]");
    if (!samenvatting || !grid) return;
    const tafels = new Set((grid.cellen || []).filter((c) => c.type === "tafel").map((c) => c.groep || c.id));
    if (!tafels.size) {
      samenvatting.textContent = "Nog geen tafels in het zaalplan.";
      return;
    }
    const prijs = Number(grid.standaard_prijs || 0).toFixed(2).replace(".", ",");
    const btw = grid.prijs_excl_btw ? `excl. ${Number(grid.btw_percentage)}% BTW` : "incl. BTW";
    samenvatting.textContent = `${tafels.size} verkoopbare tafels · standaardprijs € ${prijs} ${btw}`;
  };
  // Beginstand uit de data; zaalplan-admin.js kan al getekend hebben voor dit script luisterde.
  const zaalplanData = document.getElementById("zaalplan-data");
  werkZaalplanBij(zaalplanData && JSON.parse(zaalplanData.textContent));
  document.addEventListener("zaalplan:gewijzigd", ({ detail }) => werkZaalplanBij(detail));

  // Uitgeschakelde velden worden niet meegestuurd; zonder dit zou opslaan hun waarde wissen.
  form.addEventListener("submit", () => rules.forEach((r) => r.fields.forEach((el) => (el.disabled = false))));

  // Vinkje of uitroepteken per tab.
  const extraVerplicht = ["tekst_sectie_a"]; // CKEditor-veld krijgt geen required-attribuut
  // Zonder standhouder-inschrijvingen zijn deze teksten optioneel (zie EvenementAdminForm).
  const optioneel = () => (checked("enable_standhouder") ? [] : ["standhouder_inbegrepen", "standhouder_prijzen"]);
  const ingevuld = (el) => {
    if (el.type === "file") return el.files.length > 0;
    const editor = window.CKEDITOR?.instances[el.id];
    const waarde = editor ? editor.getData().replace(/<[^>]*>|&nbsp;/g, "") : el.value;
    return waarde.trim() !== "";
  };
  const markeer = (link, leeg, uitleg) => {
    if (!link) return;
    let teken = link.querySelector(".ev-tab-status");
    if (!teken) {
      teken = document.createElement("span");
      teken.setAttribute("role", "img");
      link.append(teken);
    }
    teken.className = `ev-tab-status ${leeg ? "leeg" : "ok"}`;
    teken.textContent = leeg ? "!" : "✓";
    teken.title = leeg ? uitleg || `${leeg} verplicht(e) veld(en) nog leeg` : "Alles ingevuld";
    teken.setAttribute("aria-label", teken.title);
  };
  const topLink = (slug) =>
    [...document.querySelectorAll("a[x-on\\:click]")].find((a) => a.getAttribute("x-on:click") === `activeTab = '${slug}'`);
  // Bovenste tab van een element: "general", of de slug uit data-top-tab / x-show van een inline-tab.
  const bovensteTab = (el) => {
    const tab = el.closest("[data-top-tab]");
    if (tab) return tab.dataset.topTab;
    return el.closest(".inline-group[x-show]")?.getAttribute("x-show").match(/'([^']+)'/)?.[1] || "general";
  };
  // Subtab-link die bij een .tab-wrapper hoort (zelfde volgorde als de wrappers in die lijst).
  const subtabLink = (wrapper) => {
    const index = [...wrapper.parentElement.querySelectorAll(":scope > .tab-wrapper")].indexOf(wrapper);
    return wrapper.parentElement.querySelectorAll(":scope > ul a")[index];
  };
  const legeVelden = (sectie) =>
    [...sectie.querySelectorAll("input, select, textarea")].filter(
      (el) =>
        !el.disabled &&
        !el.closest(".ev-verborgen") &&
        !optioneel().includes(el.name) &&
        (el.required || extraVerplicht.includes(el.name)) &&
        !ingevuld(el)
    ).length;
  const TICKETS = "ticket";

  const aantalTickets = () =>
    [...form.querySelectorAll("#ticket_set-group .inline-related:not(.empty-form)")].filter(
      (ticket) =>
        !ticket.querySelector('input[name$="-DELETE"]')?.checked &&
        (ticket.classList.contains("has_original") || ticket.querySelector('input[name$="-titel"]')?.value.trim())
    ).length;

  const status = () => {
    const totalen = { general: 0, [TICKETS]: 0, standhouders: 0 };
    form.querySelectorAll(".tab-wrapper:not(.ev-geen-status)").forEach((wrapper) => {
      const leeg = legeVelden(wrapper);
      totalen[bovensteTab(wrapper)] = (totalen[bovensteTab(wrapper)] || 0) + leeg;
      markeer(subtabLink(wrapper), leeg);
    });
    // Secties zonder eigen subtab (bezoekers in de Tickets-tab).
    form.querySelectorAll(".ev-status-sectie").forEach((sectie) => {
      totalen[bovensteTab(sectie)] = (totalen[bovensteTab(sectie)] || 0) + legeVelden(sectie);
    });
    const geenTicket = aantalTickets() ? 0 : 1;
    Object.entries(totalen).forEach(([slug, leeg]) => {
      const uitleg = slug === TICKETS && geenTicket ? "Nog geen ticket toegevoegd" : undefined;
      markeer(topLink(slug), slug === TICKETS ? leeg + geenTicket : leeg, uitleg);
    });
  };
  // Tickets als inklapbare kaarten: bestaande tickets starten dicht, nieuwe en foutieve open.
  const initTicket = (ticket) => {
    if (ticket.dataset.inklapbaar) return;
    ticket.dataset.inklapbaar = "1";
    const kop = ticket.querySelector(":scope > h3");
    if (!kop) return;
    const verkocht = ticket.querySelector("[data-ticket-verkocht]");
    if (verkocht) {
      const teller = document.createElement("span");
      teller.className = "ev-ticket-verkocht";
      teller.textContent = `· ${verkocht.textContent}`;
      kop.querySelector(".inline_label")?.after(teller);
    }
    const pijl = document.createElement("span");
    pijl.className = "ev-ticket-pijl";
    pijl.setAttribute("aria-hidden", "true");
    kop.prepend(pijl);
    kop.setAttribute("role", "button");
    kop.tabIndex = 0;
    const zet = (open) => {
      ticket.classList.toggle("is-dicht", !open);
      kop.setAttribute("aria-expanded", String(open));
    };
    zet(!ticket.classList.contains("has_original") || !!ticket.querySelector(".errors, .errorlist"));
    const wissel = (ev) => {
      if (ev.target.closest(".delete, a, input, label")) return;
      zet(ticket.classList.contains("is-dicht"));
    };
    kop.addEventListener("click", wissel);
    kop.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        wissel(ev);
      }
    });
  };
  // Foto's: de voorvertoning staat bij Unfold boven het veld; zet ze links naast de velden.
  form.querySelectorAll("#fotos_evenement-group .inline-related").forEach((kaart) => {
    const voorbeeld = kaart.querySelector(".mb-4.max-w-48");
    const velden = kaart.querySelector("fieldset > .aligned");
    if (!voorbeeld || !velden) return;
    const raster = document.createElement("div");
    raster.className = "ev-foto";
    velden.before(raster);
    raster.append(voorbeeld, velden);
  });

  const initTickets = () =>
    form.querySelectorAll("#ticket_set-group .inline-related:not(.empty-form)").forEach(initTicket);
  initTickets();

  status();
  form.addEventListener("input", status);
  form.addEventListener("change", status);
  // Een nieuw of verwijderd ticket-formulier triggert geen input-event.
  const ticketGroep = form.querySelector("#ticket_set-group");
  if (ticketGroep) {
    new MutationObserver(() => {
      initTickets();
      status();
    }).observe(ticketGroep, { childList: true, subtree: true });
  }

  window.addEventListener("load", () => {
    Object.values(window.CKEDITOR?.instances ?? {}).forEach((editor) => {
      editor.on("change", status);
      editor.on("instanceReady", status);
    });
    status();

    const fout = form.querySelector(".errors, .errorlist");
    if (!fout) return;

    topLink(bovensteTab(fout))?.click();
    const wrapper = fout.closest(".tab-wrapper");
    if (wrapper) subtabLink(wrapper)?.click();
    fout.scrollIntoView({ block: "center" });
  });
});
