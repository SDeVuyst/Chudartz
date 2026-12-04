"""Waarschuwingen op de gate monitor voor gates die op een niet-lopend evenement of ticket staan."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from pokemon.models import GateDevice
from pokemon.services.gate import gate_waarschuwingen
from pokemon.tests_evenement_pagina import _maak_evenement, _maak_ticket


def _maak_gate(naam, evenement=None, ticket=None, **extra):
    velden = {
        "name": naam,
        "api_key_hash": "x",
        "last_heartbeat_at": timezone.now(),
        "remote_event": evenement,
        "remote_ticket": ticket,
        "remote_config_at": timezone.now(),
    }
    velden.update(extra)
    return GateDevice.objects.create(**velden)


def _maak_event_vanaf(uren, slug):
    start = timezone.now() + timedelta(hours=uren)
    return _maak_evenement(slug=slug, titel=slug, start_datum=start, einde_datum=start + timedelta(hours=7))


class GateWaarschuwingTests(TestCase):
    def statussen(self):
        return {(w["device_name"], w["soort"]): w["status"] for w in gate_waarschuwingen(GateDevice.objects.all())}

    def test_status_per_evenement(self):
        _maak_gate("bezig", _maak_event_vanaf(-1, "bezig"))
        _maak_gate("voorbij", _maak_event_vanaf(-30, "voorbij"))
        _maak_gate("binnenkort", _maak_event_vanaf(47, "binnenkort"))
        _maak_gate("later", _maak_event_vanaf(49, "later"))

        self.assertEqual(self.statussen(), {
            ("voorbij", "evenement"): "voorbij",
            ("binnenkort", "evenement"): "binnenkort",
            ("later", "evenement"): "later",
        })

    def test_enkel_actieve_online_gates(self):
        evenement = _maak_event_vanaf(-30, "voorbij")
        _maak_gate("uit", evenement, is_active=False)
        _maak_gate("offline", evenement, last_heartbeat_at=timezone.now() - timedelta(hours=1))

        self.assertEqual(self.statussen(), {})

    def test_ticket_met_eigen_toegangsuren(self):
        evenement = _maak_event_vanaf(-1, "bezig")
        eigen = _maak_ticket(evenement, titel="Early", toegang_start=timezone.now() + timedelta(hours=2))
        standaard = _maak_ticket(evenement, titel="Standaard")
        _maak_gate("eigen", evenement, eigen)
        _maak_gate("standaard", evenement, standaard)

        self.assertEqual(self.statussen(), {("eigen", "ticket"): "binnenkort"})

    def test_monitor_status_bevat_waarschuwingen(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", "admin@example.com", "x"))
        _maak_gate("voorbij", _maak_event_vanaf(-30, "voorbij"))

        response = self.client.get(reverse("admin:pokemon_gate_monitor_status"))

        self.assertEqual([w["status"] for w in response.json()["waarschuwingen"]], ["voorbij"])
