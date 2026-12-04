"""Tests voor de Evenement-wijzigpagina in de admin (tabs)."""

from django.contrib.auth import get_user_model
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from django.urls import reverse

from pokemon.models import AanbodItem, EvenementAanbod, EvenementFoto, Participant, Payment, PaymentStatus, Zaalplan
from pokemon.tests_evenement_pagina import _maak_evenement, _maak_ticket


class EvenementAdminTabsTests(TestCase):
    def setUp(self):
        self.client.force_login(
            get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        )
        self.evenement = _maak_evenement()

    def test_wijzigpagina_toont_tabs_zonder_legacy_vragen(self):
        response = self.client.get(reverse("admin:pokemon_evenement_change", args=[self.evenement.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "pokemon/js/evenement-admin.js")
        self.assertContains(response, "activeTab = 'ticket'")
        self.assertRegex(response.content.decode(), r"activeTab = 'general'[^>]*>\s*Algemeen\s*<")
        self.assertContains(response, "fieldset-3-datum-locatie")
        self.assertContains(response, 'data-top-tab="ticket"')
        self.assertContains(response, 'data-top-tab="standhouders"')
        # Velden die naar een andere tab verhuisd zijn, mogen maar één keer in het formulier staan.
        for naam in ("max_deelnemers", "standhouder_inbegrepen", "standhouder_max_tafels"):
            self.assertContains(response, f'name="{naam}"', count=1)
        self.assertContains(response, "data-aanbod-editor")
        self.assertContains(response, 'class="ev-keuze"')
        self.assertContains(response, 'id="sh-studio-boot"')
        html = response.content.decode()
        # De vraag-dialoog bevat een <form> en mag dus niet binnen het admin-formulier staan.
        self.assertGreater(html.index('id="sh-vraag-dialog"'), html.index("</form>"))
        self.assertNotContains(response, "standhoudervraag_set-TOTAL_FORMS")
        self.assertNotContains(response, "standhouder_studio/")  # oude studio-pagina is verwijderd
        # Zaalplan-editor staat in de Standhouders-tab; de pagina openen maakt geen zaalplan aan.
        self.assertContains(response, 'id="zaalplan-grid"')
        self.assertContains(response, 'data-open-subtab="zaalplan"')
        self.assertNotContains(response, "beheer_zaalplan/")
        self.assertFalse(Zaalplan.objects.filter(evenement=self.evenement).exists())


def _formdata(**extra):
    return {
        "titel": "Beurs",
        "slug": "beurs",
        "intro_op_index": "Intro",
        "titel_sectie_a": "Over",
        "tekst_sectie_a": "<p>Tekst</p>",
        "start_datum_0": "2030-07-06",
        "start_datum_1": "10:00",
        "einde_datum_0": "2030-07-06",
        "einde_datum_1": "17:00",
        "max_deelnemers": "100",
        "locatie_kort": "Gent",
        "locatie_lang": "Expo Gent",
        "volgorde": "0",
        "standhouder_max_tafels": "3",
        "standhouder_prijs_per_tafel_0": "0",
        "standhouder_prijs_per_tafel_1": "EUR",
        "standhouder_borg_per_tafel_0": "0",
        "standhouder_borg_per_tafel_1": "EUR",
        "standhouder_prijs_btw_percentage": "21",
        "standhouder_inbegrepen": "",
        "standhouder_prijzen": "",
        **extra,
    }


class EvenementAdminFormTests(TestCase):
    def test_standhouder_teksten_enkel_verplicht_met_standhouders(self):
        from pokemon.admin import EvenementAdminForm

        zonder = EvenementAdminForm(data=_formdata())
        met = EvenementAdminForm(data=_formdata(enable_standhouder="on"))

        self.assertNotIn("standhouder_inbegrepen", zonder.errors)
        self.assertNotIn("standhouder_prijzen", zonder.errors)
        self.assertIn("standhouder_inbegrepen", met.errors)
        self.assertIn("standhouder_prijzen", met.errors)


class EvenementAdminAanbodTests(TestCase):
    def test_aanbod_wordt_opgeslagen_in_gekozen_volgorde(self):
        self.client.force_login(
            get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        )
        evenement = _maak_evenement()
        kaarten, sealed, inactief = (
            AanbodItem.objects.create(naam="Kaarten"),
            AanbodItem.objects.create(naam="Sealed"),
            AanbodItem.objects.create(naam="Oud", actief=False),
        )
        data = _formdata(
            slug=evenement.slug,
            standhouder_zaalplan_actief="False",
            aanbod_volgorde=f"{sealed.pk},{inactief.pk},{kaarten.pk},{sealed.pk}",
            _save="Opslaan",
        )
        for prefix in ("ticket_set", "fotos_evenement", "standhouder_vragen"):
            data.update({f"{prefix}-TOTAL_FORMS": "0", f"{prefix}-INITIAL_FORMS": "0"})

        response = self.client.post(
            reverse("admin:pokemon_evenement_change", args=[evenement.pk]), data
        )

        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["adminform"].form.errors)
        self.assertEqual(
            list(EvenementAanbod.objects.filter(evenement=evenement).order_by("volgorde").values_list("item_id", flat=True)),
            [sealed.pk, kaarten.pk],
        )
        evenement.refresh_from_db()
        self.assertFalse(evenement.standhouder_zaalplan_actief)


class TicketInlineVerkochtTests(TestCase):
    def test_teller_toont_betaalde_en_openstaande_deelnemers(self):
        self.client.force_login(
            get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        )
        evenement = _maak_evenement()
        ticket = _maak_ticket(evenement)
        for status in (PaymentStatus.PAID, PaymentStatus.PAID, PaymentStatus.OPEN, PaymentStatus.CANCELED):
            Participant.objects.create(ticket=ticket, payment=Payment.objects.create(status=status))
        _maak_ticket(evenement, titel="Deur", enkel_inkom=True)

        response = self.client.get(reverse("admin:pokemon_evenement_change", args=[evenement.pk]))

        self.assertContains(response, "<span data-ticket-verkocht>2 verkocht · 1 in betaling</span>", html=False)
        self.assertContains(response, "data-ticket-verkocht", count=1)


class EvenementAdminLijstTests(TestCase):
    def setUp(self):
        self.client.force_login(
            get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        )

    def test_lijst_volgt_volgorde_van_de_site(self):
        nu = timezone.now()

        def maak(titel, dagen, **extra):
            start = nu + timedelta(days=dagen)
            return _maak_evenement(titel=titel, slug=titel, start_datum=start, einde_datum=start + timedelta(hours=7), **extra)

        maak("later", 60)
        maak("eerstvolgende", 10, highlight_event=True)
        maak("lang-geleden", -60)
        maak("net-voorbij", -10)

        response = self.client.get(reverse("admin:pokemon_evenement_changelist"), {"einddatum": "all"})

        self.assertEqual(
            [e.titel for e in response.context["cl"].result_list],
            ["eerstvolgende", "later", "net-voorbij", "lang-geleden"],
        )
        self.assertContains(response, 'class="ev-ster"', count=1)


class EvenementFotoInlineTests(TestCase):
    def test_foto_toont_grote_voorvertoning(self):
        self.client.force_login(
            get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        )
        evenement = _maak_evenement()
        EvenementFoto.objects.create(evenement=evenement, afbeelding="evenement_fotos/sfeer.jpg")

        response = self.client.get(reverse("admin:pokemon_evenement_change", args=[evenement.pk]))

        # Grote Unfold-widget (foto boven het veld) voor de evenementafbeelding én de foto,
        # niet de kleine inline-variant met een vierkantje naast het veld.
        self.assertContains(response, '<div class="mb-4 max-w-48">', count=2)
        self.assertNotContains(response, "h-9.5 ml-3 relative w-9.5")
