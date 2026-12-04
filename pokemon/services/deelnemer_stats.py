"""Cijfers en grafieken over de deelnemers van één evenement (deelnemerslijst in de admin).

Een ticket telt als "geldig" als de bestelling betaald is of als er geen betaling aan hangt
(gratis/manueel toegevoegd). Open, verlopen of mislukte bestellingen tellen niet mee.
"""

import json
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Min
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _, ngettext
from djmoney.money import Money

from pokemon.models import GateScanLog, Participant, PaymentStatus
from pokemon.services.bestellingen import aankoopmomenten
from pokemon.services.bezoekers import betaald_bedrag, eerdere_bezoeken, ticket_waarde

PER_DAG_TOT = 60  # langere verkoopperiodes tonen we per week
MAX_DAGEN_VOORAF = 90  # verkoopgrafiek toont hoogstens ~3 maanden vóór het evenement

BLAUW, GROEN, GRIJS = "#3b82f6", "#22c55e", "#9ca3af"


def evenement_inzichten(evenement, nu=None):
    nu = nu or timezone.now()
    deelnemers = list(
        Participant.objects.filter(ticket__event=evenement).select_related("payment__kortingscode", "ticket").order_by("id")
    )
    geldig = [d for d in deelnemers if d.payment is None or d.payment.status == PaymentStatus.PAID]
    gekocht = aankoopmomenten(d.pk for d in deelnemers)
    betalingen = {d.payment_id: d.payment for d in deelnemers if d.payment}
    betaald = [p for p in betalingen.values() if p.status == PaymentStatus.PAID]
    gestart = evenement.start_datum <= nu
    # Tickets "aan de deur" worden niet online verkocht en blijven uit de grafieken.
    online = [d for d in geldig if not d.ticket.enkel_inkom]

    return {
        "tickets": len(geldig),
        "bestellingen": len(betaald),
        "kpis": _kpis(evenement, geldig, betaald, gestart),
        "verkoop": _verkoopcurve(evenement, online, gekocht, nu),
        "ticketmix": _ticketmix(evenement, online),
        "aankomst": _aankomst(evenement),
        "noshows": _noshows(geldig, gekocht, evenement) if gestart and geldig else [],
        "kortingscodes": _kortingscodes(betaald, geldig),
        "loyaliteit": _loyaliteit(evenement),
    }


def _pct(deel, totaal):
    return round(100 * deel / totaal) if totaal else 0


def _euro(bedrag):
    return Money(bedrag, "EUR")


def _kpis(evenement, geldig, betaald, gestart):
    online = sum((betaald_bedrag(p) for p in betaald), Decimal("0"))
    manueel = sum((ticket_waarde(d) for d in geldig if d.payment is None), Decimal("0"))
    korting = sum((p.korting_bedrag.amount for p in betaald if p.korting_bedrag), Decimal("0"))
    omzet_sub = _("%(online)s online (%(n)s bestellingen)") % {"online": _euro(online), "n": len(betaald)}
    if manueel:
        omzet_sub += " · " + _("%(m)s manueel") % {"m": _euro(manueel)}
    if korting:
        omzet_sub += " · " + _("%(k)s korting gegeven") % {"k": _euro(korting)}
    met_betaling = sum(1 for d in geldig if d.payment_id)
    aanwezig = sum(d.attended for d in geldig)
    kpis = [
        {"label": _("Tickets"), "waarde": len(geldig),
         "sub": _("van %(max)s (%(pct)s%%)") % {"max": evenement.max_deelnemers, "pct": _pct(len(geldig), evenement.max_deelnemers)}},
        {"label": _("Omzet"), "waarde": _euro(online + manueel), "sub": omzet_sub},
        {"label": _("Tickets per bestelling"),
         "waarde": f"{met_betaling / len(betaald):.1f}".replace(".", ",") if betaald else "–", "sub": _("gemiddeld")},
    ]
    if gestart:
        kpis.append({"label": _("Aanwezig"), "waarde": f"{_pct(aanwezig, len(geldig))}%",
                     "sub": _("%(a)s binnen · %(n)s no-shows") % {"a": aanwezig, "n": len(geldig) - aanwezig}})
    return kpis


def _grafiek(labels, datasets, stacked=False, x_titel=None, assen=None):
    """Data + opties voor Unfolds chart-componenten (Chart.js)."""
    as_x = {"stacked": stacked, "grid": {"display": False}, "ticks": {"color": GRIJS, "maxTicksLimit": 12}}
    if x_titel:
        as_x["title"] = {"display": True, "text": x_titel, "color": GRIJS}
    opties = {
        "maintainAspectRatio": False,
        "interaction": {"mode": "index", "intersect": False},
        "plugins": {
            "legend": {"display": len(datasets) > 1, "align": "end",
                       "labels": {"color": GRIJS, "usePointStyle": True, "boxWidth": 8, "boxHeight": 8}},
            "tooltip": {"enabled": True},
        },
        "scales": {
            "x": as_x,
            "y": {"stacked": stacked, "beginAtZero": True, "grid": {}, "ticks": {"color": GRIJS, "precision": 0}},
            **(assen or {}),
        },
    }
    return {"data": json.dumps({"labels": labels, "datasets": datasets}), "options": json.dumps(opties)}


def _dagen_voor(evenement, moment):
    return max((evenement.start_datum - moment).days, 0)


def _verkoopcurve(evenement, online, gekocht, nu):
    """Verkochte tickets per dag (of per week) als staafjes, met het totaal als lijn.

    De as loopt van de eerste verkoop (hoogstens ~3 maanden vooraf) tot de start van het evenement, of tot
    vandaag als het nog moet komen. Oudere verkopen krijgen geen staafje maar tellen wel mee in de lijn.
    """
    momenten = [gekocht[d.pk] for d in online if d.pk in gekocht]
    if not momenten:
        return None
    eventdag = timezone.localdate(evenement.start_datum)
    dagen = sorted(min(timezone.localdate(m), eventdag) for m in momenten)  # verkoop op of na de start telt op de dag zelf
    eerste = max(dagen[0], eventdag - timedelta(days=MAX_DAGEN_VOORAF))
    laatste = max(dagen[-1], min(eventdag, timezone.localdate(nu)))
    stap = 1 if (laatste - eerste).days <= PER_DAG_TOT else 7
    per_vak = Counter((dag - eerste).days // stap for dag in dagen if dag >= eerste)

    labels, verkocht, totaal_reeks = [], [], []
    totaal = sum(1 for dag in dagen if dag < eerste)  # de lijn start op wat al vóór de as verkocht was
    for vak in range((laatste - eerste).days // stap + 1):
        begin = eerste + timedelta(days=vak * stap)
        voor = (eventdag - begin).days
        totaal += per_vak[vak]
        labels.append([
            date_format(begin, "j M Y"),
            _("(dag zelf)") if voor == 0 else ngettext("(%(n)s dag ervoor)", "(%(n)s dagen ervoor)", voor) % {"n": voor},
        ])
        verkocht.append(per_vak[vak])
        totaal_reeks.append(totaal)

    return _grafiek(
        labels,
        [
            {"type": "line", "label": _("Totaal verkocht"), "data": totaal_reeks, "yAxisID": "totaal", "order": 0,
             "borderColor": BLAUW, "backgroundColor": BLAUW, "borderWidth": 3, "pointRadius": 0, "tension": 0.25},
            {"type": "bar", "label": _("Verkocht per dag") if stap == 1 else _("Verkocht per week"), "data": verkocht,
             "yAxisID": "y", "order": 1, "backgroundColor": "rgba(59,130,246,.35)", "borderRadius": 3},
        ],
        assen={"totaal": {"position": "right", "beginAtZero": True, "grid": {"drawOnChartArea": False},
                          "ticks": {"color": GRIJS, "precision": 0}}},
    )


def _ticketmix(evenement, online):
    tickets = list(evenement.ticket_set.filter(enkel_inkom=False).order_by("titel"))
    if not tickets:
        return None
    verkocht = Counter(d.ticket_id for d in online)
    return _grafiek(
        [t.titel for t in tickets],
        [{"label": _("Verkocht"), "data": [verkocht[t.pk] for t in tickets], "backgroundColor": BLAUW, "borderRadius": 4}],
    )


def _aankomst(evenement):
    """Eerste geslaagde scan per deelnemer, per kwartier."""
    eerste = (
        GateScanLog.objects.filter(success=True, participant__ticket__event=evenement)
        .values("participant_id")
        .annotate(moment=Min("created_at"))
        .values_list("moment", flat=True)
    )
    lokaal = [timezone.localtime(m) for m in eerste]
    kwartieren = Counter(m.replace(minute=m.minute // 15 * 15, second=0, microsecond=0) for m in lokaal)
    if not kwartieren:
        return None
    labels, data, slot = [], [], min(kwartieren)
    while slot <= max(kwartieren):
        labels.append(f"{slot:%H:%M}")
        data.append(kwartieren[slot])
        slot += timedelta(minutes=15)
    return _grafiek(labels, [{"label": _("Binnengekomen"), "data": data, "backgroundColor": GROEN, "borderRadius": 4}])


def _tabelrijen(groepen):
    return [
        {"label": label, "aantal": len(ds), "aanwezig": sum(d.attended for d in ds),
         "noshow_pct": _pct(sum(not d.attended for d in ds), len(ds))}
        for label, ds in groepen if ds
    ]


def _noshows(geldig, gekocht, evenement):
    per_ticket = defaultdict(list)
    for d in geldig:
        per_ticket[d.ticket.titel].append(d)

    vroegte = {_("Meer dan 30 dagen vooraf"): [], _("8 tot 30 dagen vooraf"): [], _("1 tot 7 dagen vooraf"): [],
               _("Op de dag zelf"): []}
    sleutels = list(vroegte)
    for d in geldig:
        if d.pk in gekocht:
            dagen = _dagen_voor(evenement, gekocht[d.pk])
            vroegte[sleutels[0 if dagen > 30 else 1 if dagen > 7 else 2 if dagen >= 1 else 3]].append(d)

    grootte = Counter(d.payment_id for d in geldig if d.payment_id)
    per_grootte = {_("Alleen"): [], _("Met 2"): [], _("Groep van 3–4"): [], _("Groep van 5+"): []}
    groottes = list(per_grootte)
    for d in geldig:
        if d.payment_id:
            n = grootte[d.payment_id]
            per_grootte[groottes[0 if n == 1 else 1 if n == 2 else 2 if n <= 4 else 3]].append(d)

    return [
        {"titel": _("Per tickettype"), "rijen": _tabelrijen(sorted(per_ticket.items()))},
        {"titel": _("Per aankoopmoment"), "rijen": _tabelrijen(vroegte.items())},
        {"titel": _("Per groepsgrootte"), "rijen": _tabelrijen(per_grootte.items())},
    ]


def _kortingscodes(betaald, geldig):
    tickets_per_betaling = Counter(d.payment_id for d in geldig if d.payment_id)
    per_code = defaultdict(lambda: {"bestellingen": 0, "tickets": 0, "korting": Decimal("0")})
    for p in betaald:
        if p.kortingscode_id:
            rij = per_code[p.kortingscode.code]
            rij["bestellingen"] += 1
            rij["tickets"] += tickets_per_betaling[p.pk]
            rij["korting"] += p.korting_bedrag.amount if p.korting_bedrag else Decimal("0")
    return [
        {"code": code, **rij, "korting": Money(rij["korting"], "EUR")}
        for code, rij in sorted(per_code.items(), key=lambda item: -item[1]["tickets"])
    ]


def _loyaliteit(evenement):
    """Bezoekers van dit evenement, verdeeld op hoe vaak ze al naar een vorig evenement kwamen."""
    eerder = eerdere_bezoeken(evenement)
    if not eerder:
        return None
    verdeling = Counter(min(n, 3) for n in eerder.values())
    nieuw = verdeling[0]
    terug = len(eerder) - nieuw
    return {
        "grafiek": _grafiek(
            [_("Nieuw"), _("1 keer eerder"), _("2 keer eerder"), _("3+ keer eerder")],
            [{"label": _("Bezoekers"), "data": [verdeling[i] for i in range(4)],
              "backgroundColor": [BLAUW, GROEN, GROEN, GROEN], "borderRadius": 4}],
        ),
        "nieuw": nieuw,
        "terug": terug,
        "terug_pct": _pct(terug, len(eerder)),
    }
