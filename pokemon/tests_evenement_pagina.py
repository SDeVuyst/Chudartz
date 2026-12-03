"""Tests for the event detail page: agenda (.ics), JSON-LD and 'tickets vanaf'."""

import json
from datetime import datetime, timedelta

import pytz
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import translation
from djmoney.money import Money

from pokemon.models import (
    AanbodItem,
    CelType,
    Evenement,
    EvenementAanbod,
    StandhouderInschrijving,
    StandhouderInschrijvingStatus,
    StandhouderTafelKeuze,
    Ticket,
    Zaalplan,
    ZaalplanCel,
)
from pokemon.services.calendar import agenda_context, build_ics, google_calendar_url
from pokemon.services.evenement_seo import build_event_jsonld
from pokemon.views import _sectie_achtergronden, _ticket_prijs_vanaf

BRUSSELS = pytz.timezone("Europe/Brussels")


def _maak_evenement(**overrides):
    velden = {
        "titel": "Pokébeurs Gent, editie 2",
        "slug": "pokebeurs-gent",
        "intro_op_index": "Kopen; verkopen, ruilen",
        "titel_sectie_a": "Over",
        "tekst_sectie_a": "<p>Tekst</p>",
        "start_datum": BRUSSELS.localize(datetime(2030, 7, 6, 10, 0)),
        "einde_datum": BRUSSELS.localize(datetime(2030, 7, 6, 17, 0)),
        "max_deelnemers": 100,
        "locatie_kort": "Gent",
        "locatie_lang": "Expo Gent\nMaaltekouter 1, 9051 Gent",
        "afbeelding": "darts/test.png",
        "enable_inschrijvingen": True,
        "toon_op_site": True,
    }
    velden.update(overrides)
    return Evenement.objects.create(**velden)


def _maak_ticket(evenement, **overrides):
    velden = {
        "event": evenement,
        "titel": "Standaard",
        "price": Money(8, "EUR"),
        "icon": "ticket",
        "max_deelnemers": 50,
        "disable_ticket": False,
    }
    velden.update(overrides)
    return Ticket.objects.create(**velden)


@override_settings(ROOT_URLCONF="pokemon.urls")
class AgendaTests(TestCase):
    def setUp(self):
        self.evenement = _maak_evenement()

    def test_ics_gebruikt_belgische_tijdzone_en_escaped_tekst(self):
        ics = build_ics(self.evenement)

        self.assertIn("BEGIN:VEVENT", ics)
        self.assertIn("BEGIN:VTIMEZONE\r\nTZID:Europe/Brussels", ics)
        self.assertIn("DTSTART;TZID=Europe/Brussels:20300706T100000", ics)
        self.assertIn("DTEND;TZID=Europe/Brussels:20300706T170000", ics)
        self.assertIn("SUMMARY:Pokébeurs Gent\\, editie 2", ics)
        self.assertIn("DESCRIPTION:Kopen\\; verkopen\\, ruilen", ics)
        self.assertIn("LOCATION:Expo Gent\\nMaaltekouter 1\\, 9051 Gent", ics)
        self.assertTrue(ics.endswith("\r\n"))

    def test_ics_regels_zijn_gevouwen(self):
        self.evenement.intro_op_index = "x" * 200
        ics = build_ics(self.evenement)

        for regel in ics.split("\r\n"):
            self.assertLessEqual(len(regel.encode("utf-8")), 75)

    def test_google_url_bevat_datums(self):
        url = google_calendar_url(self.evenement)

        self.assertTrue(url.startswith("https://calendar.google.com/calendar/render?"))
        self.assertIn("dates=20300706T100000%2F20300706T170000", url)
        self.assertIn("ctz=Europe%2FBrussels", url)

    def test_agenda_context_voor_email(self):
        context = agenda_context(self.evenement)

        self.assertIn("agenda_google_url", context)
        self.assertTrue(context["agenda_ics_url"].endswith("/evenement/pokebeurs-gent/agenda.ics"))

    def test_agenda_view(self):
        response = self.client.get(reverse("evenement_agenda", kwargs={"slug": self.evenement.slug}))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/calendar"))
        self.assertIn('filename="pokebeurs-gent.ics"', response["Content-Disposition"])

    def test_agenda_view_verborgen_evenement(self):
        self.evenement.toon_op_site = False
        self.evenement.save()

        response = self.client.get(reverse("evenement_agenda", kwargs={"slug": self.evenement.slug}))

        self.assertEqual(response.status_code, 404)


class PrijsVanafTests(TestCase):
    def setUp(self):
        self.evenement = _maak_evenement()

    def test_laagste_prijs_van_beschikbare_tickets(self):
        tickets = [
            _maak_ticket(self.evenement, price=Money(12, "EUR")),
            _maak_ticket(self.evenement, price=Money(8, "EUR")),
            _maak_ticket(self.evenement, price=Money(2, "EUR"), disable_ticket=True),
        ]

        self.assertEqual(_ticket_prijs_vanaf(tickets), (False, Money(8, "EUR")))

    def test_gratis_ticket(self):
        tickets = [
            _maak_ticket(self.evenement, price=Money(12, "EUR")),
            _maak_ticket(self.evenement, is_gratis=True),
        ]

        self.assertEqual(_ticket_prijs_vanaf(tickets), (True, None))

    def test_geen_tickets(self):
        self.assertEqual(_ticket_prijs_vanaf([]), (False, None))


class EventJsonLdTests(TestCase):
    def setUp(self):
        self.evenement = _maak_evenement(latitude="51.024500", longitude="3.694600")
        self.request = RequestFactory().get("/")

    def test_event_met_offers(self):
        tickets = [
            _maak_ticket(self.evenement, titel="Online", price=Money(8, "EUR")),
            _maak_ticket(self.evenement, titel="Deur", enkel_inkom=True, price=Money(10, "EUR")),
            _maak_ticket(self.evenement, titel="Uit", disable_ticket=True),
        ]

        data = json.loads(build_event_jsonld(self.evenement, tickets, self.request))

        self.assertEqual(data["@type"], "Event")
        self.assertEqual(data["startDate"], "2030-07-06T10:00:00+02:00")
        self.assertEqual(data["location"]["geo"]["latitude"], 51.0245)
        offers = {offer["name"]: offer for offer in data["offers"]}
        self.assertEqual(set(offers), {"Online", "Deur"})
        self.assertEqual(offers["Online"]["price"], "8.00")
        self.assertEqual(offers["Online"]["availability"], "https://schema.org/InStock")
        self.assertEqual(offers["Deur"]["availability"], "https://schema.org/InStoreOnly")

    def test_uitverkocht_ticket(self):
        ticket = _maak_ticket(self.evenement, max_deelnemers=0)

        data = json.loads(build_event_jsonld(self.evenement, [ticket], self.request))

        self.assertEqual(data["offers"][0]["availability"], "https://schema.org/SoldOut")

    def test_script_tag_wordt_ge_escaped(self):
        self.evenement.titel = "Beurs</script><script>alert(1)</script>"

        output = build_event_jsonld(self.evenement, [], self.request)

        self.assertNotIn("</script>", output)
        self.assertNotIn("<", output)
        self.assertEqual(json.loads(output)["name"], self.evenement.titel)


class StandhouderUitverkochtTests(TestCase):
    def setUp(self):
        self.evenement = _maak_evenement(standhouder_zaalplan_actief=True)
        zaalplan = Zaalplan.objects.create(evenement=self.evenement, rijen=1, kolommen=3)
        self.tafels = [
            ZaalplanCel.objects.create(zaalplan=zaalplan, rij=0, kolom=kolom, cel_type=CelType.TAFEL)
            for kolom in range(2)
        ]
        ZaalplanCel.objects.create(zaalplan=zaalplan, rij=0, kolom=2, cel_type=CelType.LEEG)

    def _boek(self, cel, status=StandhouderInschrijvingStatus.BETAALD):
        inschrijving = StandhouderInschrijving.objects.create(
            evenement=self.evenement,
            status=status,
            bedrijfsnaam="Stand BV",
            naam="Tester",
            email="stand@example.com",
            telefoon="+32470000000",
        )
        StandhouderTafelKeuze.objects.create(inschrijving=inschrijving, cel=cel)

    def test_vrije_tafel(self):
        self._boek(self.tafels[0])

        self.assertFalse(self.evenement.standhouder_tafels_uitverkocht)

    def test_alle_tafels_bezet(self):
        self._boek(self.tafels[0])
        self._boek(self.tafels[1], status=StandhouderInschrijvingStatus.INGEDIEND)

        self.assertTrue(self.evenement.standhouder_tafels_uitverkocht)

    def test_concept_telt_niet_als_bezet(self):
        self._boek(self.tafels[0])
        self._boek(self.tafels[1], status=StandhouderInschrijvingStatus.CONCEPT)

        self.assertFalse(self.evenement.standhouder_tafels_uitverkocht)

    def test_zonder_zaalplan_nooit_uitverkocht(self):
        self._boek(self.tafels[0])
        self._boek(self.tafels[1])
        self.evenement.standhouder_zaalplan_actief = False

        self.assertFalse(self.evenement.standhouder_tafels_uitverkocht)


@override_settings(ROOT_URLCONF="pokemon.urls")
class EvenementPaginaTests(TestCase):
    def test_pagina_rendert(self):
        evenement = _maak_evenement(
            standhouder_prijzen="Tafel: €50\n",
            standhouder_inbegrepen="Stoelen\r\nStroom",
        )
        online = _maak_ticket(evenement)
        deur = _maak_ticket(evenement, titel="Deur", enkel_inkom=True, price=Money(10, "EUR"))

        response = self.client.get(reverse("evenement", kwargs={"slug": evenement.slug}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "application/ld+json")
        self.assertContains(response, 'id="standhouder"')
        self.assertContains(response, "Tickets vanaf")
        self.assertContains(response, 'class="ticket-deur')
        self.assertEqual(response.context["prijs_vanaf"], Money(8, "EUR"))
        self.assertEqual(response.context["online_tickets"], [online])
        self.assertEqual(response.context["deur_tickets"], [deur])
        self.assertContains(response, "Liever ter plaatse betalen?")
        self.assertEqual(response.context["achtergrond"], {"standhouder": ""})

    def test_gratis_deurticket_vraagt_niet_om_te_betalen(self):
        evenement = _maak_evenement()
        _maak_ticket(evenement)
        _maak_ticket(evenement, titel="Kids", enkel_inkom=True, is_gratis=True)

        response = self.client.get(reverse("evenement", kwargs={"slug": evenement.slug}))

        self.assertNotContains(response, "Liever ter plaatse betalen?")
        self.assertContains(response, "Of kom gewoon langs")


class SectieAchtergrondTests(TestCase):
    def test_wisselt_af_over_zichtbare_secties(self):
        self.assertEqual(
            _sectie_achtergronden(standhouder=True, fotos=False, partners=True, andere_evenementen=True),
            {"standhouder": "", "partners": "light-background", "andere_evenementen": ""},
        )


@override_settings(ROOT_URLCONF="pokemon.urls")
class EvenementenFilterTests(TestCase):
    def setUp(self):
        self.gent = _maak_evenement()
        self.brugge = _maak_evenement(
            titel="Bruges TCG", slug="bruges-tcg", locatie_kort="Brugge", locatie_lang="Kinepolis Brugge",
        )
        self.oud = _maak_evenement(
            titel="Oude beurs", slug="oude-beurs", locatie_kort="Brugge",
            start_datum=BRUSSELS.localize(datetime(2020, 1, 1, 10, 0)),
            einde_datum=BRUSSELS.localize(datetime(2020, 1, 1, 17, 0)),
        )

    def _slugs(self, **params):
        response = self.client.get(reverse("evenementen"), params)
        self.assertEqual(response.status_code, 200)
        return {e.slug for e in response.context["evenementen"]}

    def test_filters(self):
        self.assertEqual(self._slugs(), {"pokebeurs-gent", "bruges-tcg", "oude-beurs"})
        self.assertEqual(self._slugs(q="kinepolis"), {"bruges-tcg"})
        self.assertEqual(self._slugs(status="voorbij"), {"oude-beurs"})
        self.assertEqual(self._slugs(status="aankomend", locatie="Brugge"), {"bruges-tcg"})
        # Onbekende waarden worden genegeerd in plaats van alles weg te filteren.
        self.assertEqual(len(self._slugs(status="x", locatie="Nergens")), 3)

    def test_paginatie_behoudt_filters(self):
        response = self.client.get(reverse("evenementen"), {"q": "beurs", "page": 1})
        self.assertEqual(response.context["pagination_query"], "q=beurs")

    def test_aanbod_multiselect(self):
        pokemon = AanbodItem.objects.create(naam="Pokémon")
        lego = AanbodItem.objects.create(naam="Lego")
        AanbodItem.objects.create(naam="Ongebruikt")
        EvenementAanbod.objects.create(evenement=self.gent, item=pokemon)
        EvenementAanbod.objects.create(evenement=self.gent, item=lego)
        EvenementAanbod.objects.create(evenement=self.brugge, item=lego)

        response = self.client.get(reverse("evenementen"))
        # Only items that a visible event uses are offered.
        self.assertEqual({i.naam for i in response.context["alle_aanbod"]}, {"Pokémon", "Lego"})

        self.assertEqual(self._slugs(aanbod=[pokemon.pk]), {"pokebeurs-gent"})
        # Multiple items match any of them, without duplicate rows; events without aanbod drop out.
        response = self.client.get(reverse("evenementen"), {"aanbod": [pokemon.pk, lego.pk]})
        self.assertEqual([e.slug for e in response.context["evenementen"]], ["pokebeurs-gent", "bruges-tcg"])
        self.assertEqual(len(self._slugs(aanbod=["999", "x"])), 3)

    def test_verborgen_en_inactieve_aanbod_items(self):
        actief = AanbodItem.objects.create(naam="Pokémon")
        inactief = AanbodItem.objects.create(naam="Oud", actief=False)
        enkel_verborgen = AanbodItem.objects.create(naam="Geheim")
        verborgen = _maak_evenement(titel="Verborgen", slug="verborgen", toon_op_site=False)
        EvenementAanbod.objects.create(evenement=self.gent, item=actief)
        EvenementAanbod.objects.create(evenement=self.gent, item=inactief)
        EvenementAanbod.objects.create(evenement=verborgen, item=enkel_verborgen)
        EvenementAanbod.objects.create(evenement=verborgen, item=actief)

        response = self.client.get(reverse("evenementen"))
        self.assertEqual([i.naam for i in response.context["alle_aanbod"]], ["Pokémon"])
        # A hidden event never shows up, even when it matches.
        self.assertEqual(self._slugs(aanbod=[actief.pk]), {"pokebeurs-gent"})
        # Inactive items are ignored rather than filtering on them.
        self.assertEqual(len(self._slugs(aanbod=[inactief.pk])), 3)

    def test_filters_combineren(self):
        lego = AanbodItem.objects.create(naam="Lego")
        EvenementAanbod.objects.create(evenement=self.brugge, item=lego)
        EvenementAanbod.objects.create(evenement=self.oud, item=lego)
        self.assertEqual(self._slugs(aanbod=[lego.pk], status="voorbij"), {"oude-beurs"})
        self.assertEqual(self._slugs(aanbod=[lego.pk], q="  bruges  "), {"bruges-tcg"})
        self.assertEqual(self._slugs(aanbod=[lego.pk], locatie="Gent"), set())

    def test_locaties_enkel_van_zichtbare_evenementen(self):
        _maak_evenement(titel="X", slug="x", locatie_kort="Antwerpen", toon_op_site=False)
        response = self.client.get(reverse("evenementen"))
        self.assertEqual(response.context["alle_locaties"], ["Brugge", "Gent"])
        self.assertEqual(len(self._slugs(locatie="Antwerpen")), 3)

    def test_html_toont_actieve_filters(self):
        lego = AanbodItem.objects.create(naam="Lego")
        AanbodItem.objects.create(naam="Pokémon")
        EvenementAanbod.objects.create(evenement=self.brugge, item=lego)

        response = self.client.get(reverse("evenementen"))
        self.assertContains(response, '<details class="event-filters__aanbod"')
        self.assertContains(response, 'name="aanbod" value="%s"' % lego.pk)
        self.assertNotContains(response, "Wis filters")
        self.assertNotContains(response, "event-filters__badge")

        response = self.client.get(reverse("evenementen"), {"aanbod": lego.pk, "status": "aankomend"})
        self.assertContains(response, 'value="%s" checked' % lego.pk)
        self.assertContains(response, '<span class="event-filters__badge">1</span>', html=True)
        self.assertContains(response, 'value="aankomend" checked')
        self.assertContains(response, "Wis filters")

    def test_geen_aanbod_verbergt_dropdown(self):
        response = self.client.get(reverse("evenementen"))
        self.assertNotContains(response, '<details class="event-filters__aanbod"')

    def test_lege_resultaten(self):
        response = self.client.get(reverse("evenementen"), {"q": "bestaat-niet"})
        self.assertContains(response, "Geen evenementen gevonden")
        self.assertNotContains(response, "Er zijn nog geen evenementen beschikbaar")
        self.assertEqual(response.context["aantal_resultaten"], 0)

    def test_paginatie_met_filters(self):
        lego = AanbodItem.objects.create(naam="Lego")
        for i in range(13):
            e = _maak_evenement(titel=f"Lego {i}", slug=f"lego-{i}")
            EvenementAanbod.objects.create(evenement=e, item=lego)

        response = self.client.get(reverse("evenementen"), {"aanbod": lego.pk, "q": "lego", "page": 2})
        self.assertEqual(response.context["aantal_resultaten"], 13)
        self.assertEqual(len(response.context["evenementen"]), 1)
        self.assertEqual(response.context["pagination_query"], "aanbod=%s&q=lego" % lego.pk)
        self.assertContains(response, "?aanbod=%s&amp;q=lego&amp;page=1" % lego.pk)

    def test_vertalingen(self):
        lego = AanbodItem.objects.create(naam="Lego")
        EvenementAanbod.objects.create(evenement=self.brugge, item=lego)
        verwacht = {
            "en": ["What are you looking for?", "Clear filters", "1 event<", "Search by name or location"],
            "fr": ["Que recherchez-vous ?", "Effacer les filtres", "1 événement<", "Rechercher par nom ou lieu"],
        }
        for taal, teksten in verwacht.items():
            with translation.override(taal):
                url = reverse("evenementen")
            response = self.client.get(url, {"aanbod": lego.pk})
            for tekst in teksten:
                self.assertContains(response, tekst, msg_prefix=taal)

    def test_kaart_volgt_filters(self):
        for e in (self.gent, self.brugge, self.oud):
            e.latitude, e.longitude = "51.05", "3.72"
            e.save()
        _maak_evenement(titel="Zonder coördinaten", slug="zonder", locatie_kort="Brugge")

        def pins(**params):
            response = self.client.get(reverse("evenementen"), params)
            return {p["titel"] for p in response.context["map_pins"]}

        # Default: upcoming events only, all of them (not just the current page).
        self.assertEqual(pins(), {"Pokébeurs Gent, editie 2", "Bruges TCG"})
        self.assertEqual(pins(q="bruges"), {"Bruges TCG"})
        self.assertEqual(pins(locatie="Gent"), {"Pokébeurs Gent, editie 2"})
        self.assertEqual(pins(status="voorbij"), {"Oude beurs"})
        lego = AanbodItem.objects.create(naam="Lego")
        EvenementAanbod.objects.create(evenement=self.gent, item=lego)
        self.assertEqual(pins(aanbod=lego.pk), {"Pokébeurs Gent, editie 2"})
        # No matching pins: the map toggle is not rendered.
        response = self.client.get(reverse("evenementen"), {"q": "zonder"})
        self.assertNotContains(response, 'id="event-map"')

    def test_aanbod_populairste_eerst(self):
        lego, magic, pokemon = (AanbodItem.objects.create(naam=n) for n in ("Lego", "Magic", "Pokémon"))
        verborgen = _maak_evenement(titel="Verborgen", slug="verborgen", toon_op_site=False)
        for evenement in (self.gent, self.brugge, self.oud):
            EvenementAanbod.objects.create(evenement=evenement, item=pokemon)
        for evenement in (self.gent, verborgen):
            EvenementAanbod.objects.create(evenement=evenement, item=magic)
        EvenementAanbod.objects.create(evenement=self.brugge, item=lego)

        response = self.client.get(reverse("evenementen"))
        # Pokémon 3x; Lego and Magic 1x each (the hidden event doesn't count), ties reverse alphabetical.
        self.assertEqual([i.naam for i in response.context["alle_aanbod"]], ["Pokémon", "Magic", "Lego"])

    def test_sectietitels(self):
        # Upcoming and past together: only the past title, as a divider.
        response = self.client.get(reverse("evenementen"))
        self.assertNotContains(response, "Aankomende Evenementen")
        self.assertContains(response, "Voorbije Evenementen")
        # Only past events on the page: no title at all.
        response = self.client.get(reverse("evenementen"), {"status": "voorbij"})
        self.assertNotContains(response, "Voorbije Evenementen")
        self.assertContains(response, "Oude beurs")
