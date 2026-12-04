"""Deelnemers groeperen per bestelling (Payment) voor de deelnemerslijst in de admin."""

from collections import Counter, defaultdict

from django.utils.translation import gettext as _

from pokemon.models import Participant, PaymentStatus

STATUS_KLEUR = {
    PaymentStatus.PAID: "groen",
    PaymentStatus.OPEN: "oranje",
    PaymentStatus.REFUNDED: "oranje",
}


def groepeer_per_bestelling(pagina, queryset):
    """Groepeer de deelnemers van één changelist-pagina per bestelling.

    `pagina` zijn de deelnemers op deze pagina, `queryset` de gefilterde changelist-queryset.
    Een bestelling krijgt al haar (gefilterde) deelnemers, ook die op een andere pagina staan, en
    verschijnt enkel op de pagina met haar eerste deelnemer, zodat ze nooit twee keer getoond wordt.
    """
    pagina = list(pagina)
    betaling_ids = {p.payment_id for p in pagina if p.payment_id}
    leden = defaultdict(list)
    for deelnemer in (
        queryset.filter(payment_id__in=betaling_ids)
        .select_related("ticket__event", "payment")
        .order_by("id")
    ):
        leden[deelnemer.payment_id].append(deelnemer)

    ids = [p.pk for p in pagina] + [d.pk for groep in leden.values() for d in groep]
    aangemaakt = aankoopmomenten(ids)
    for deelnemer in pagina:
        deelnemer.besteld_op = aangemaakt.get(deelnemer.pk)
    for groep in leden.values():
        for deelnemer in groep:
            deelnemer.besteld_op = aangemaakt.get(deelnemer.pk)

    groepen, gezien = [], set()
    for deelnemer in pagina:
        if deelnemer.payment_id is None:
            groepen.append(_groep(None, [deelnemer]))
            continue
        if deelnemer.payment_id in gezien:
            continue
        gezien.add(deelnemer.payment_id)
        deelnemers = leden[deelnemer.payment_id]
        if deelnemers[0].pk == deelnemer.pk:
            groepen.append(_groep(deelnemers[0].payment, deelnemers))
    return groepen


def aankoopmomenten(participant_ids):
    """Wanneer elke deelnemer aangemaakt werd (= gekocht), uit de geschiedenis: Participant heeft geen datumveld.

    shortcut: geïmporteerde deelnemers krijgen de importdatum; voeg een created_at-veld toe als dat stoort.
    """
    return dict(
        Participant.history.filter(history_type="+", id__in=set(participant_ids)).values_list("id", "history_date")
    )


def _groep(payment, deelnemers):
    naam = f"{payment.first_name or ''} {payment.last_name or ''}".strip() if payment else ""
    evenementen = list({d.ticket.event_id: d.ticket.event for d in deelnemers}.values())
    return {
        "payment": payment,
        "deelnemers": deelnemers,
        "naam": naam or deelnemers[0].mail or _("Onbekend"),
        "mail": (payment and payment.mail) or deelnemers[0].mail,
        "evenementen": evenementen,
        "ticket_mix": sorted(Counter(d.ticket.titel for d in deelnemers).items()),
        "aanwezig": sum(d.attended for d in deelnemers),
        "besteld_op": min((d.besteld_op for d in deelnemers if d.besteld_op), default=None),
        "status_label": payment.get_status_display() if payment else _("Geen betaling"),
        "status_kleur": STATUS_KLEUR.get(payment.status, "rood") if payment else "grijs",
    }
