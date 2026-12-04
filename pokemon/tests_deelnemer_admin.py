"""Tests voor de deelnemerslijst in de admin: deelnemers gegroepeerd per bestelling."""

import json
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.formats import date_format
from djmoney.money import Money

from pokemon.admin import ParticipantAdmin
from pokemon.models import (
    Participant,
    Payment,
    PaymentStatus,
    StandhouderInschrijving,
    StandhouderInschrijvingStatus,
)
from pokemon.services.bestellingen import groepeer_per_bestelling
from pokemon.services.bezoekers import GELDIG, bundel_per_bezoeker, met_mail
from pokemon.services.deelnemer_stats import evenement_inzichten
from pokemon.tests_evenement_pagina import BRUSSELS, _maak_evenement, _maak_ticket


class DeelnemerLijstTests(TestCase):
    def setUp(self):
        self.client.force_login(
            get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        )
        self.evenement = _maak_evenement()
        self.ticket = _maak_ticket(self.evenement)
        self.betaling = Payment.objects.create(
            first_name="Ash", last_name="Ketchum", mail="ash@example.com",
            status=PaymentStatus.PAID, amount=Money(24, "EUR"),
        )
        self.groep = [
            Participant.objects.create(mail="ash@example.com", ticket=self.ticket, payment=self.betaling, attended=i == 0)
            for i in range(3)
        ]
        self.los = Participant.objects.create(mail="gratis@example.com", ticket=self.ticket)

    def _queryset(self):
        return Participant.objects.order_by(*ParticipantAdmin.ordering)

    def test_bestelling_wordt_een_groep_en_losse_deelnemer_een_eigen_groep(self):
        groepen = groepeer_per_bestelling(self._queryset(), self._queryset())

        self.assertEqual(len(groepen), 2)
        bestelling, los = groepen
        self.assertEqual([d.pk for d in bestelling["deelnemers"]], [d.pk for d in self.groep])
        self.assertEqual(bestelling["naam"], "Ash Ketchum")
        self.assertEqual(bestelling["aanwezig"], 1)
        self.assertEqual(bestelling["ticket_mix"], [("Standaard", 3)])
        self.assertEqual(bestelling["status_kleur"], "groen")
        self.assertEqual([d.pk for d in los["deelnemers"]], [self.los.pk])
        self.assertEqual(los["status_kleur"], "grijs")

    def test_bestelling_over_paginagrens_staat_enkel_op_eerste_pagina(self):
        qs = self._queryset()
        pagina_1 = groepeer_per_bestelling(qs[:2], qs)
        pagina_2 = groepeer_per_bestelling(qs[2:4], qs)

        self.assertEqual([len(g["deelnemers"]) for g in pagina_1], [3])
        self.assertEqual([g["deelnemers"][0].pk for g in pagina_2], [self.los.pk])

    def test_changelist_toont_groepen_en_evenementkiezer(self):
        url = reverse("admin:pokemon_participant_changelist")
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="dn-order"', count=2)
        self.assertContains(response, "Ash Ketchum")
        # Standaard Unfold-filterpaneel: evenement als keuzelijst, korte filters naast elkaar.
        self.assertContains(response, 'id="changelist-filter"')
        self.assertContains(response, 'id="participant-tickets-by-event"')
        self.assertContains(response, '<select name="evenement"', html=False)
        self.assertContains(response, 'class="border-l-4 border-gray-200 flex pl-4 py-2', count=3)

        self.assertContains(response, "Manueel")  # bestelling zonder betaling toont toch iets als prijs
        self.assertContains(response, reverse("admin:pokemon_payment_generate_ticket", args=[self.betaling.pk]))

        gefilterd = self.client.get(url, {"evenement": self.evenement.pk, "q": "Ketchum"})
        self.assertContains(gefilterd, 'class="dn-order"', count=1)
        self.assertContains(gefilterd, 'class="dn-gekozen"')
        self.assertContains(gefilterd, 'class="dn-gekozen__cijfers"')
        self.assertContains(gefilterd, 'class="dn-kpis dn-kpis--analyse"')  # KPI's binnen "Grafieken en analyses"

    def test_knop_op_evenement_opent_deelnemers_van_dat_evenement(self):
        response = self.client.get(
            reverse("admin:pokemon_evenement_deelnemers_inzichten", args=[self.evenement.pk])
        )
        self.assertRedirects(
            response, f'{reverse("admin:pokemon_participant_changelist")}?evenement={self.evenement.pk}',
            fetch_redirect_response=False,
        )


class EvenementInzichtenTests(TestCase):
    def setUp(self):
        self.client.force_login(
            get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        )
        self.vorig = _maak_evenement(
            slug="vorig", titel="Vorige beurs",
            start_datum=BRUSSELS.localize(datetime(2029, 7, 6, 10, 0)),
            einde_datum=BRUSSELS.localize(datetime(2029, 7, 6, 17, 0)),
        )
        self.evenement = _maak_evenement()
        self.ticket = _maak_ticket(self.evenement)
        self.deur = _maak_ticket(self.evenement, titel="Aan de deur", enkel_inkom=True)
        vorig_ticket = _maak_ticket(self.vorig)
        self.terug = self._bestelling("Fan@Example.com", 2, PaymentStatus.PAID, attended=True)
        self._bestelling("nieuw@example.com", 1, PaymentStatus.PAID, korting=2)
        self._bestelling("weg@example.com", 3, PaymentStatus.EXPIRED)
        self._bestelling("open@example.com", 1, PaymentStatus.OPEN)
        Participant.objects.create(mail="manueel@example.com", ticket=self.deur)  # manueel, € 8
        Participant.objects.create(mail="fan@example.com", ticket=vorig_ticket)

    def _bestelling(self, mail, n, status, attended=False, korting=0):
        betaling = Payment.objects.create(
            mail=mail, status=status, amount=Money(8 * n - korting, "EUR"), korting_bedrag=Money(korting, "EUR"),
        )
        for _ in range(n):
            Participant.objects.create(mail=mail, ticket=self.ticket, payment=betaling, attended=attended)
        return betaling

    def test_kpis_omzet_met_korting_en_manuele_tickets(self):
        inzichten = evenement_inzichten(self.evenement, nu=self.evenement.einde_datum)
        kpis = {k["label"]: k for k in inzichten["kpis"]}

        self.assertEqual(kpis["Tickets"]["waarde"], 4)  # open en verlopen tellen niet mee
        self.assertEqual((inzichten["tickets"], inzichten["bestellingen"]), (4, 2))  # kop: geldige tickets, betaalde bestellingen
        self.assertEqual(kpis["Omzet"]["waarde"], Money(16 + 6 + 8, "EUR"))
        self.assertIn("korting", kpis["Omzet"]["sub"])
        self.assertEqual(kpis["Aanwezig"]["waarde"], "50%")
        self.assertNotIn("Open betalingen", kpis)
        self.assertNotIn("Afgehaakt", kpis)
        self.assertEqual(len(inzichten["noshows"]), 3)

    def test_grafieken_per_evenement_zonder_deurtickets(self):
        inzichten = evenement_inzichten(self.evenement, nu=self.evenement.einde_datum)

        lijn, staafjes = json.loads(inzichten["verkoop"]["data"])["datasets"]
        self.assertEqual((lijn["type"], staafjes["type"]), ("line", "bar"))
        self.assertEqual(lijn["data"][-1], 3)  # deurticket telt niet mee
        # Testverkopen liggen jaren vóór het evenement: geen staafjes, de lijn start meteen op 3.
        self.assertEqual((sum(staafjes["data"]), lijn["data"][0]), (0, 3))
        mix = json.loads(inzichten["ticketmix"]["data"])
        self.assertEqual(mix["labels"], ["Standaard"])
        self.assertNotIn("afgehaakt", inzichten)

    def test_verkoop_as_start_bij_eerste_verkoop_met_datums(self):
        start = self.evenement.start_datum
        online = Participant.objects.filter(ticket=self.ticket, payment__status=PaymentStatus.PAID).order_by("id")
        for deelnemer, dagen in zip(online, (14, 14, 3)):
            Participant.history.filter(id=deelnemer.pk, history_type="+").update(history_date=start - timedelta(days=dagen))

        verkoop = json.loads(evenement_inzichten(self.evenement, nu=self.evenement.einde_datum)["verkoop"]["data"])

        self.assertEqual(len(verkoop["labels"]), 15)  # per dag, van 14 dagen ervoor tot de dag zelf
        eerste_dag = timezone.localdate(start - timedelta(days=14))
        self.assertEqual(verkoop["labels"][0], [date_format(eerste_dag, "j M Y"), "(14 dagen ervoor)"])
        self.assertEqual(verkoop["labels"][-1][1], "(dag zelf)")
        lijn, staafjes = verkoop["datasets"]
        self.assertEqual((staafjes["data"][0], staafjes["data"][11]), (2, 1))
        self.assertEqual(lijn["data"][-1], 3)

    def test_verkoop_hoogstens_drie_maanden_vooraf(self):
        start = self.evenement.start_datum
        online = Participant.objects.filter(ticket=self.ticket, payment__status=PaymentStatus.PAID).order_by("id")
        for deelnemer, dagen in zip(online, (200, 120, 3)):
            Participant.history.filter(id=deelnemer.pk, history_type="+").update(history_date=start - timedelta(days=dagen))

        verkoop = json.loads(evenement_inzichten(self.evenement, nu=self.evenement.einde_datum)["verkoop"]["data"])

        self.assertEqual(verkoop["labels"][0][1], "(90 dagen ervoor)")
        lijn, staafjes = verkoop["datasets"]
        self.assertEqual(sum(staafjes["data"]), 1)  # enkel de verkoop van 3 dagen vooraf krijgt een staafje
        self.assertEqual((lijn["data"][0], lijn["data"][-1]), (2, 3))  # lijn start op de 2 oudere verkopen

    def test_loyaliteit_telt_eerdere_bezoeken_op_email(self):
        loyaliteit = evenement_inzichten(self.evenement, nu=self.evenement.einde_datum)["loyaliteit"]
        # fan@ kwam al naar de vorige beurs (andere hoofdletters); nieuw@ en manueel@ zijn nieuw.
        self.assertEqual((loyaliteit["nieuw"], loyaliteit["terug"]), (2, 1))
        self.assertEqual(json.loads(loyaliteit["grafiek"]["data"])["datasets"][0]["data"], [2, 1, 0, 0])

    def test_voor_de_start_geen_aanwezigheid(self):
        inzichten = evenement_inzichten(self.evenement, nu=self.evenement.start_datum - timedelta(days=3))
        self.assertNotIn("Aanwezig", [k["label"] for k in inzichten["kpis"]])
        self.assertEqual(inzichten["noshows"], [])

    def _profiel_id(self):
        return Participant.objects.filter(mail__iexact="fan@example.com").order_by("id").first().pk

    def test_bezoeker_over_evenementen_heen(self):
        deelnemers = met_mail(["fan@example.com"]).filter(GELDIG).select_related("payment", "ticket__event")
        fan = bundel_per_bezoeker(deelnemers, nu=self.evenement.einde_datum)["fan@example.com"]

        self.assertEqual(fan["aantal_events"], 2)
        self.assertEqual(fan["uitgegeven"], Decimal("24"))  # € 16 betaald + manueel ticket van € 8
        self.assertEqual(fan["noshows"], 1)  # vorige beurs niet gescand

    def test_profiel_en_ook_bij(self):
        with self.assertRaises(NoReverseMatch):  # de aparte bezoekerslijst bestaat niet meer
            reverse("admin:pokemon_bezoekers")

        profiel = self.client.get(reverse("admin:pokemon_bezoeker", args=[self._profiel_id()]))
        self.assertContains(profiel, "Vorige beurs")
        self.assertContains(profiel, 'class="dn-order"', count=2)

        deelnemers = self.client.get(reverse("admin:pokemon_participant_changelist"), {"evenement": self.evenement.pk})
        self.assertContains(deelnemers, 'class="dn-ookbij"', count=1)
        self.assertContains(deelnemers, reverse("admin:pokemon_bezoeker", args=[self._profiel_id()]))

    def test_profiel_toont_enkel_ingediende_of_betaalde_standen(self):
        for status, naam in [(StandhouderInschrijvingStatus.CONCEPT, "Concept BV"),
                             (StandhouderInschrijvingStatus.VERLOPEN, "Verlopen BV"),
                             (StandhouderInschrijvingStatus.BETAALD, "Fan Cards BV")]:
            StandhouderInschrijving.objects.create(
                evenement=self.vorig, status=status, bedrijfsnaam=naam, naam="X", email="FAN@example.com",
                telefoon="+32470000000",
            )
        profiel = self.client.get(reverse("admin:pokemon_bezoeker", args=[self._profiel_id()]))
        self.assertContains(profiel, 'class="dn-events"')
        self.assertContains(profiel, "Fan Cards BV")
        self.assertNotContains(profiel, "Concept BV")
        self.assertNotContains(profiel, "Verlopen BV")

    def _orders(self, **params):
        response = self.client.get(
            reverse("admin:pokemon_participant_changelist"), {"evenement": self.evenement.pk, **params}
        )
        self.assertEqual(response.status_code, 200)
        return response.content.decode().count('class="dn-order"'), response

    def test_zijbalkfilters(self):
        self.assertEqual(self._orders()[0], 5)
        aantal, response = self._orders(betaling="afgehaakt")
        self.assertEqual(aantal, 1)
        self.assertContains(response, "dn-order__bedrag-weg")  # verlopen: bedrag doorgestreept
        self.assertEqual(self._orders(betaling="manueel")[0], 1)
        self.assertEqual(self._orders(aanwezig="ja")[0], 1)
        self.assertEqual(self._orders(bezoeker="terug")[0], 1)  # enkel fan@ kwam al eerder
        self.assertEqual(self._orders(bezoeker="nieuw")[0], 4)
        # Zelfde groepen als de staven van "Nieuw of terugkerend": fan@ kwam 1 keer eerder.
        aantal, response = self._orders(bezoeker="1")
        self.assertEqual(aantal, 1)
        self.assertContains(response, "Fan@Example.com")
        self.assertEqual(self._orders(bezoeker="2")[0], 0)
        self.assertContains(response, "data-staaf-links=")
        self.assertContains(response, "bezoeker=3")  # link achter de staaf "3+ keer eerder"
        self.assertEqual(self._orders(groep="1")[0], 2)  # nieuw@ en open@
        self.assertEqual(self._orders(groep="3")[0], 1)  # weg@ (3 tickets)

        StandhouderInschrijving.objects.create(
            evenement=self.evenement, status=StandhouderInschrijvingStatus.INGEDIEND, bedrijfsnaam="Stand",
            naam="X", email=" NIEUW@example.com", telefoon="+32470000000",
        )
        self.assertEqual(self._orders(standhouder="ja")[0], 1)

    def test_aanwezig_wisselen_en_tickets_verwijderen(self):
        deelnemer = Participant.objects.filter(payment=self.terug).first()
        url = reverse("admin:pokemon_participant_aanwezig", args=[deelnemer.pk])

        self.assertEqual(self.client.get(url).status_code, 405)  # enkel POST
        self.assertEqual(self.client.post(url).json(), {"attended": False})
        self.assertEqual(self.client.post(url).json(), {"attended": True})

        weg = Payment.objects.get(mail="weg@example.com")
        ticket = Participant.objects.filter(payment=weg).first()
        self.client.post(reverse("admin:pokemon_participant_verwijderen", args=[ticket.pk]))
        self.assertEqual(Participant.objects.filter(payment=weg).count(), 2)

        antwoord = self.client.post(reverse("admin:pokemon_bestelling_verwijderen", args=[weg.pk]))
        self.assertEqual(antwoord.json(), {"verwijderd": 2})
        self.assertFalse(Participant.objects.filter(payment=weg).exists())
        self.assertTrue(Payment.objects.filter(pk=weg.pk).exists())  # betaling blijft bewaard
        self.assertEqual(self.client.post(reverse("admin:pokemon_bestelling_verwijderen", args=[weg.pk])).status_code, 404)

    def test_bevestigingsmail_opnieuw_sturen(self):
        url = reverse("admin:pokemon_bestelling_bevestiging", args=[self.terug.pk])
        with patch.object(Payment, "send_mail") as send_mail:
            self.assertEqual(self.client.post(url).json(), {"verstuurd": True})
            send_mail.assert_called_once()

            weg = Payment.objects.get(mail="weg@example.com")  # niet betaald: geen mail
            self.assertEqual(self.client.post(reverse("admin:pokemon_bestelling_bevestiging", args=[weg.pk])).status_code, 404)

            send_mail.side_effect = OSError("SMTP down")
            antwoord = self.client.post(url)
            self.assertEqual((antwoord.status_code, antwoord.json()), (502, {"fout": "SMTP down"}))

    def test_acties_vragen_rechten(self):
        staff = get_user_model().objects.create_user("kijker", "k@example.com", "x", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="view_participant", content_type__app_label="pokemon"))
        self.client.force_login(staff)
        deelnemer = Participant.objects.filter(payment=self.terug).first()

        self.assertEqual(self.client.post(reverse("admin:pokemon_participant_aanwezig", args=[deelnemer.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin:pokemon_participant_verwijderen", args=[deelnemer.pk])).status_code, 403)
        self.assertTrue(Participant.objects.filter(pk=deelnemer.pk).exists())
