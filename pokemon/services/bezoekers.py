"""Bezoekers over evenementen heen. Een bezoeker = één e-mailadres (zonder spaties, kleine letters).

Enkel geldige tickets tellen: betaald, of zonder betaling (manueel toegevoegd).
"""

from collections import defaultdict
from decimal import Decimal

from django.db.models import Q
from django.db.models.functions import Lower, Trim
from django.utils import timezone

from pokemon.models import Participant, PaymentStatus, StandhouderInschrijving, StandhouderInschrijvingStatus

GELDIG = Q(payment__isnull=True) | Q(payment__status=PaymentStatus.PAID)


def sleutel(mail):
    return (mail or "").strip().lower()


def ticket_waarde(deelnemer):
    """Wat een manueel toegevoegd ticket (zonder betaling) waard is: de ticketprijs, gratis tickets tellen niet."""
    return Decimal("0") if deelnemer.ticket.is_gratis else deelnemer.ticket.price.amount


def betaald_bedrag(payment):
    """Betaald bedrag van een bestelling; `amount` is al na korting."""
    return payment.amount.amount if payment.amount else Decimal("0")


def met_mail(sleutels):
    return Participant.objects.annotate(_mail=Lower(Trim("mail"))).filter(_mail__in=sleutels)


def geldige_deelnemers():
    return Participant.objects.filter(GELDIG).exclude(mail__isnull=True).exclude(mail="")


def bundel_per_bezoeker(deelnemers, nu=None):
    """Eén samenvatting per bezoeker uit geldige deelnemers (met `payment` en `ticket__event` geladen)."""
    nu = nu or timezone.now()
    per = {}
    for d in deelnemers:
        k = sleutel(d.mail)
        b = per.setdefault(k, {
            "mail": k, "profiel_id": d.pk, "naam": "", "events": {}, "tickets": 0, "aanwezig": 0, "noshows": 0,
            "uitgegeven": Decimal("0"), "_betalingen": set(),
        })
        event = d.ticket.event
        b["events"][event.pk] = event
        b["tickets"] += 1
        b["aanwezig"] += d.attended
        if event.einde_datum < nu and not d.attended:
            b["noshows"] += 1
        if d.payment is None:
            b["uitgegeven"] += ticket_waarde(d)
        elif d.payment_id not in b["_betalingen"]:
            b["_betalingen"].add(d.payment_id)
            b["uitgegeven"] += betaald_bedrag(d.payment)
            b["naam"] = f"{d.payment.first_name or ''} {d.payment.last_name or ''}".strip() or b["naam"]
    for b in per.values():
        events = sorted(b["events"].values(), key=lambda e: e.start_datum)
        b.update(events=events, aantal_events=len(events), eerste=events[0].start_datum, laatste=events[-1].start_datum)
        del b["_betalingen"]
    return per


def standhouder_inschrijvingen():
    """Enkel ingediende en betaalde inschrijvingen tellen: concepten, wachtende en verlopen niet."""
    return StandhouderInschrijving.objects.filter(
        status__in=(StandhouderInschrijvingStatus.INGEDIEND, StandhouderInschrijvingStatus.BETAALD)
    )


def eerdere_bezoeken(evenement):
    """Per bezoeker van dit evenement: aan hoeveel eerdere evenementen die al deelnam."""
    eigen, eerder = set(), defaultdict(set)
    rijen = geldige_deelnemers().filter(ticket__event__start_datum__lte=evenement.start_datum).values_list(
        "mail", "ticket__event_id", "ticket__event__start_datum"
    )
    for mail, event_id, start in rijen:
        k = sleutel(mail)
        if event_id == evenement.pk:
            eigen.add(k)
        elif start < evenement.start_datum:
            eerder[k].add(event_id)
    return {k: len(eerder[k]) for k in eigen}


def terugkerende_mails(evenement=None):
    """Terugkerende bezoekers: met evenement = al eens bij een eerder evenement; zonder = bij 2+ evenementen."""
    if evenement:
        return [k for k, n in eerdere_bezoeken(evenement).items() if n]
    per = defaultdict(set)
    for mail, event_id in geldige_deelnemers().values_list("mail", "ticket__event_id"):
        per[sleutel(mail)].add(event_id)
    return [k for k, events in per.items() if len(events) > 1]


def voeg_bezoekers_toe(groepen):
    """Geef elke bestelling een link naar het bezoekersprofiel en de andere evenementen van die bezoeker."""
    sleutels = {sleutel(g["mail"]) for g in groepen} - {""}
    profiel, events = {}, defaultdict(dict)
    rijen = (
        met_mail(sleutels).filter(GELDIG).select_related("ticket__event").order_by("id")
        if sleutels else []
    )
    for d in rijen:
        k = sleutel(d.mail)
        profiel.setdefault(k, d.pk)
        events[k][d.ticket.event_id] = d.ticket.event
    for g in groepen:
        k = sleutel(g["mail"])
        eigen = {e.pk for e in g["evenementen"]}
        g["profiel_id"] = profiel.get(k) or (g["deelnemers"][0].pk if k else None)
        g["ook_bij"] = sorted(
            (e for pk, e in events[k].items() if pk not in eigen), key=lambda e: e.start_datum, reverse=True
        )
    return groepen

