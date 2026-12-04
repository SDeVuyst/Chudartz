import re
from decimal import Decimal

from django.contrib import messages
from django.contrib import admin
from django.contrib.admin.utils import unquote
from django import forms
from django.forms.models import BaseInlineFormSet
from django.core.paginator import Paginator
from django.db.models import Count, F, Q, Subquery
from django.core.exceptions import PermissionDenied
from django.db.models.functions import Lower, Trim
from django.http import Http404, HttpResponse, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _, gettext_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_POST
import json
from io import BytesIO
import qrcode
from simple_history.admin import SimpleHistoryAdmin
from unfold.admin import ModelAdmin, TabularInline
from unfold.contrib.filters.admin import RelatedDropdownFilter, DropdownFilter
from unfold.contrib.inlines.admin import StackedInline
from unfold.decorators import action, display
from unfold.widgets import UnfoldAdminDecimalFieldWidget, UnfoldAdminImageFieldWidget, UnfoldAdminSelectWidget, UnfoldAdminTextInputWidget
from djmoney.forms.widgets import MoneyWidget
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from import_export.admin import ImportExportModelAdmin
from unfold.contrib.import_export.forms import ImportForm, SelectableFieldsExportForm


from django.db import models
from .models import *


_COORDINATE_RE = re.compile(r"-?\d+(?:[.,]\d+)?")


def coordinate_numbers(*values):
    """Pull decimal coordinates out of one or more admin inputs.

    Accepts a dot or comma as decimal mark, and a pasted pair such as
    "51.209348, 3.224700" in a single field.
    """
    numbers = []
    for value in values:
        if value is None:
            continue
        for match in _COORDINATE_RE.findall(str(value)):
            numbers.append(Decimal(match.replace(",", ".")))
    return numbers


class EuroMoneyWidget(MoneyWidget):
    """Geldveld in Unfold-stijl, enkel euro."""

    template_name = "unfold/widgets/split_money.html"

    def __init__(self):
        super().__init__(
            amount_widget=UnfoldAdminDecimalFieldWidget(attrs={"step": "0.01"}),
            currency_widget=UnfoldAdminSelectWidget(choices=[("EUR", "Euro")]),
        )


# Unfold stijlt het label enkel als de widgetklasse met "Unfold" begint.
class UnfoldAanbodEditorWidget(forms.Widget):
    """Kies en orden aanbod-items; bewaart de volgorde als komma-gescheiden ids."""

    template_name = "admin/pokemon/widgets/aanbod_editor.html"

    class Media:
        css = {"all": ("pokemon/css/aanbod-editor.css",)}
        js = (
            "https://cdn.jsdelivr.net/npm/sortablejs@1.15.2/Sortable.min.js",
            "pokemon/js/aanbod-editor.js",
        )

    def format_value(self, value):
        if isinstance(value, (list, tuple)):
            return ",".join(str(v) for v in value)
        return value or ""

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        catalogus = [
            {
                "id": item.pk,
                "naam": item.naam,
                "icoon": item.icoon.url if item.icoon else None,
                "editUrl": reverse("admin:pokemon_aanboditem_change", args=[item.pk]),
            }
            for item in AanbodItem.objects.filter(actief=True).order_by("naam")
        ]
        context["widget"]["boot"] = {
            "catalogus": catalogus,
            "addUrl": reverse("admin:pokemon_aanboditem_add"),
        }
        return context


class UnfoldZaalplanKeuzeWidget(forms.RadioSelect):
    """Met of zonder zaalplan als twee keuzekaarten."""

    template_name = "admin/pokemon/widgets/keuze_kaarten.html"
    use_fieldset = False  # gewoon <label>, zodat Unfold het label stijlt zoals de andere velden
    UITLEG = {
        "True": _("Standhouders kiezen zelf hun tafel(s) op de plattegrond. Prijzen en BTW stel je in het zaalplan in."),
        "False": _("Standhouders geven enkel op hoeveel tafels ze willen, tegen een vaste prijs per tafel."),
    }

    def __init__(self):
        super().__init__(choices=[(True, _("Met zaalplan")), (False, _("Zonder zaalplan"))])

    def create_option(self, *args, **kwargs):
        option = super().create_option(*args, **kwargs)
        option["uitleg"] = self.UITLEG.get(str(option["value"]), "")
        return option


class EvenementAdminForm(forms.ModelForm):
    aanbod_volgorde = forms.CharField(
        required=False,
        widget=UnfoldAanbodEditorWidget,
        label=_("Wat kan je vinden"),
        help_text=_("Klik om te selecteren, sleep om te ordenen. Leeg = sectie verborgen op de site."),
    )

    class Meta:
        model = Evenement
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial.setdefault("aanbod_volgorde", list(
                EvenementAanbod.objects.filter(evenement=self.instance, item__actief=True)
                .order_by("volgorde", "pk")
                .values_list("item_id", flat=True)
            ))
        if self.is_bound:
            self._apply_pasted_coordinate_pair()
            # Zonder standhouder-inschrijvingen blijven deze teksten bewerkbaar, maar optioneel.
            if not self.data.get("enable_standhouder"):
                for naam in ("standhouder_inbegrepen", "standhouder_prijzen"):
                    self.fields[naam].required = False

    def _apply_pasted_coordinate_pair(self):
        numbers = coordinate_numbers(self.data.get("latitude"), self.data.get("longitude"))
        if len(numbers) < 2:
            return
        data = self.data.copy()
        data["latitude"] = format(numbers[0].quantize(Decimal("0.000001")), "f")
        data["longitude"] = format(numbers[1].quantize(Decimal("0.000001")), "f")
        self.data = data

    def clean_aanbod_volgorde(self):
        ids = []
        for raw in self.cleaned_data["aanbod_volgorde"].split(","):
            if raw.strip().isdigit() and int(raw) not in ids:
                ids.append(int(raw))
        actief = set(AanbodItem.objects.filter(pk__in=ids, actief=True).values_list("pk", flat=True))
        return [i for i in ids if i in actief]

    def clean(self):
        cleaned = super().clean()
        latitude = cleaned.get("latitude")
        longitude = cleaned.get("longitude")
        if (latitude is None) != (longitude is None):
            self.add_error(
                "longitude" if latitude is not None else "latitude",
                _("Vul zowel latitude als longitude in. Zonder beide coördinaten verschijnt er geen pin op de kaart."),
            )
        return cleaned


from pokemon.event_choices import evenement_admin_lookups, tickets_by_event_options
from pokemon.standhouder_wizard import (
    clear_studio_preview_inschrijving,
    serialize_standhouder_vraag,
    serialize_zaalplan_grid,
)
from pokemon.standhouder_studio import (
    build_preview_step_context,
    handle_preview_post,
    preview_steps_for,
)
from pokemon.services.bestellingen import groepeer_per_bestelling
from pokemon.services.bezoekers import (
    GELDIG,
    bundel_per_bezoeker,
    eerdere_bezoeken,
    met_mail,
    sleutel,
    standhouder_inschrijvingen,
    terugkerende_mails,
    voeg_bezoekers_toe,
)
from pokemon.services.deelnemer_stats import evenement_inzichten
from pokemon.services.evenement_volgorde import SITE_VOLGORDE, annoteer_site_volgorde
from pokemon.services.gate import (
    apply_remote_gate_config,
    device_payload,
    gate_config_options,
    GateConfigError,
    monitor_payload,
    scan_filters_from_params,
)
from pokemon.models import VraagType
from decimal import Decimal, InvalidOperation
from djmoney.money import Money

# INLINES #
class TicketInline(StackedInline):
    model = Ticket
    extra = 0
    tab = True
    verbose_name = _("Ticket")
    verbose_name_plural = _("Tickets")
    template = "admin/pokemon/evenement/tickets_tab.html"
    readonly_fields = ("verkocht",)
    fieldsets = (
        (None, {
            "fields": (
                "verkocht",
                ("titel", "subtitel"),
                ("icon", "max_deelnemers"),
                "disable_ticket",
            ),
        }),
        (_("Prijs & type"), {
            "fields": (("is_gratis", "enkel_inkom"), "price"),
            "description": _(
                "Vink 'Gratis' aan voor een ticket van €0,00. "
                "Vink 'Ticket aan de deur' aan als het ticket niet online te koop is. "
                "Beide samen = gratis deurticket."
            ),
        }),
        (_("Eigenschappen"), {
            "fields": (("voordelen_tekst", "nadelen_tekst"),),
            "description": _("Eén eigenschap per regel. Dit verschijnt op de ticketkaart op de evenementpagina."),
        }),
        (_("Toegang op het ticket"), {
            "fields": (("toegang_start", "toegang_einde"),),
            "classes": ("collapse",),
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _verkocht=Count("participant", filter=Q(participant__payment__status=PaymentStatus.PAID)),
            _in_betaling=Count("participant", filter=Q(participant__payment__status=PaymentStatus.OPEN)),
        )

    @display(description=_("Verkocht"))
    def verkocht(self, obj):
        if not obj or not obj.pk:
            return _("Nog niet opgeslagen")
        if obj.is_gratis or obj.enkel_inkom:
            return _("Niet van toepassing (gratis of ticket aan de deur)")
        tekst = _("%(verkocht)s verkocht") % {"verkocht": obj._verkocht}
        if obj._in_betaling:
            tekst += " · " + _("%(aantal)s in betaling") % {"aantal": obj._in_betaling}
        if obj.disable_ticket:
            tekst += " · " + _("uitgeschakeld")
        # De kop van de ticketkaart toont deze tekst ook (zie evenement-admin.js).
        return format_html('<span data-ticket-verkocht>{}</span>', tekst)


class StandhoudersTab(StackedInline):
    """Tab "Standhouders" met subtabs Algemeen, Tafels en Vragen.

    Algemeen en Tafels tonen de standhouder-fieldsets van het evenementformulier (zie
    standhouders_tab.html); Vragen is de vragen-editor met live voorvertoning, die vragen
    meteen via de studio-API bewaart. De inline zelf toont dus geen formulieren.
    """

    model = StandhouderVraag
    tab = True
    extra = 0
    max_num = 0
    can_delete = False
    fields = ("tekst",)
    verbose_name = _("Standhouders")
    verbose_name_plural = _("Standhouders")
    template = "admin/pokemon/evenement/standhouders_tab.html"

    class Media:
        css = {"all": ("pokemon/css/standhouder-studio.css", "pokemon/css/zaalplan-admin.css")}
        js = (
            "https://cdn.jsdelivr.net/npm/sortablejs@1.15.2/Sortable.min.js",
            "pokemon/js/standhouder-studio.js",
            "pokemon/js/zaalplan-admin.js",
        )

    def get_queryset(self, request):
        return super().get_queryset(request).none()


class EvenementFotoInline(StackedInline):
    model = EvenementFoto
    extra = 1
    tab = True
    verbose_name = _("Foto")
    verbose_name_plural = _("Foto's")
    fields = ("afbeelding", ("omschrijving", "volgorde"))
    # Grote voorvertoning boven het veld i.p.v. Unfolds kleine inline-variant.
    formfield_overrides = {models.ImageField: {"widget": UnfoldAdminImageFieldWidget}}


# FILTERS #
class EvenementFilter(DropdownFilter):
    title = _('Evenement')
    parameter_name = 'evenement'

    def lookups(self, request, model_admin):
        return evenement_admin_lookups()

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(ticket__event__pk=self.value())
        return queryset


class StandhouderEvenementFilter(DropdownFilter):
    title = _('Evenement')
    parameter_name = 'evenement'

    def lookups(self, request, model_admin):
        return evenement_admin_lookups()

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(evenement__pk=self.value())
        return queryset


class TicketVoorEvenementFilter(DropdownFilter):
    title = _('Ticket')
    parameter_name = 'ticket'

    def lookups(self, request, model_admin):
        event_id = request.GET.get('evenement')
        if not event_id:
            return []
        tickets = Ticket.objects.filter(event_id=event_id).order_by('titel')
        return [(ticket.pk, str(ticket)) for ticket in tickets]

    def queryset(self, request, queryset):
        value = self.value()
        if not value:
            return queryset
        event_id = request.GET.get('evenement')
        if not event_id:
            return queryset
        return queryset.filter(ticket_id=value, ticket__event_id=event_id)


# Filters voor de deelnemerslijst, in Unfolds standaard filterpaneel.
class _KeuzeFilter:
    """Mixin voor een filter met vaste keuzes; elke keuze is een Q-voorwaarde op Participant."""
    opties = ()  # (waarde, label, Q)

    def lookups(self, request, model_admin):
        return [(waarde, label) for waarde, label, _q in self.opties]

    def queryset(self, request, queryset):
        voorwaarde = {waarde: q for waarde, _label, q in self.opties}.get(self.value())
        return queryset if voorwaarde is None else queryset.filter(voorwaarde)


class _HorizontaalFilter(admin.SimpleListFilter):
    """Korte keuzelijst naast elkaar, zoals Unfold ja/nee-filters toont (bv. "Toon op site")."""
    template = "admin/pokemon/filters/horizontaal.html"


class BetalingFilter(_KeuzeFilter, DropdownFilter):
    title = gettext_lazy("Betaling")
    parameter_name = "betaling"
    opties = (
        ("betaald", gettext_lazy("Betaald"), Q(payment__status=PaymentStatus.PAID)),
        ("open", gettext_lazy("Open"), Q(payment__status=PaymentStatus.OPEN)),
        ("afgehaakt", gettext_lazy("Verlopen, mislukt of geannuleerd"), Q(payment__status__in=(
            PaymentStatus.EXPIRED, PaymentStatus.FAILED, PaymentStatus.CANCELED))),
        ("teruggestort", gettext_lazy("Teruggestort"), Q(payment__status=PaymentStatus.REFUNDED)),
        ("manueel", gettext_lazy("Manueel (geen betaling)"), Q(payment__isnull=True)),
    )


class AanwezigFilter(_KeuzeFilter, _HorizontaalFilter):
    title = gettext_lazy("Aanwezig")
    parameter_name = "aanwezig"
    opties = (
        ("ja", gettext_lazy("Ja"), Q(attended=True)),
        ("nee", gettext_lazy("Nee"), Q(attended=False)),
    )


def _bestellingen_met(**aantal):
    return Payment.objects.annotate(_n=Count("participant")).filter(**aantal).values("pk")


class GroepsgrootteFilter(_KeuzeFilter, _HorizontaalFilter):
    title = gettext_lazy("Groepsgrootte")
    parameter_name = "groep"
    opties = (
        ("1", gettext_lazy("Alleen"), Q(payment__in=_bestellingen_met(_n=1))),
        ("2", gettext_lazy("Met 2"), Q(payment__in=_bestellingen_met(_n=2))),
        ("3", gettext_lazy("3+"), Q(payment__in=_bestellingen_met(_n__gte=3))),
    )


class BezoekerFilter(DropdownFilter):
    """Nieuw of terugkerend op e-mailadres. Met een evenement gekozen ook hoe vaak al eerder, zoals in de grafiek
    "Nieuw of terugkerend" (een klik op een staaf zet deze filter)."""
    title = gettext_lazy("Bezoeker")
    parameter_name = "bezoeker"
    AANTAL_EERDER = {
        "1": gettext_lazy("1 keer eerder"),
        "2": gettext_lazy("2 keer eerder"),
        "3": gettext_lazy("3+ keer eerder"),
    }

    @staticmethod
    def _evenement(request):
        evenement_id = request.GET.get("evenement", "")
        return Evenement.objects.filter(pk=evenement_id).first() if evenement_id.isdigit() else None

    def lookups(self, request, model_admin):
        keuzes = [("nieuw", gettext_lazy("Nieuw")), ("terug", gettext_lazy("Terugkerend"))]
        if self._evenement(request):
            keuzes += list(self.AANTAL_EERDER.items())
        return keuzes

    def queryset(self, request, queryset):
        waarde = self.value()
        evenement = self._evenement(request)
        if waarde in self.AANTAL_EERDER and evenement:
            aantal = int(waarde)
            mails = [
                mail for mail, eerder in eerdere_bezoeken(evenement).items()
                if (eerder >= aantal if aantal == 3 else eerder == aantal)
            ]
            return queryset.annotate(_mail=Lower(Trim("mail"))).filter(_mail__in=mails)
        if waarde not in ("nieuw", "terug"):
            return queryset
        terug = terugkerende_mails(evenement)
        queryset = queryset.annotate(_mail=Lower(Trim("mail")))
        return queryset.filter(_mail__in=terug) if waarde == "terug" else queryset.exclude(_mail__in=terug)


class KortingscodeFilter(DropdownFilter):
    title = gettext_lazy("Kortingscode")
    parameter_name = "code"

    def lookups(self, request, model_admin):
        gebruikt = Kortingscode.objects.filter(betalingen__participant__isnull=False)
        evenement_id = request.GET.get("evenement", "")
        if evenement_id.isdigit():
            gebruikt = gebruikt.filter(betalingen__participant__ticket__event_id=evenement_id)
        codes = [(str(k.pk), k.code) for k in gebruikt.distinct().order_by("code")]
        return [("geen", gettext_lazy("Zonder code")), *codes] if codes else []

    def queryset(self, request, queryset):
        if self.value() == "geen":
            return queryset.filter(Q(payment__isnull=True) | Q(payment__kortingscode__isnull=True))
        if self.value() and self.value().isdigit():
            return queryset.filter(payment__kortingscode_id=self.value())
        return queryset


_IS_STANDHOUDER = Q(_standhouder_mail__in=Subquery(
    standhouder_inschrijvingen().annotate(m=Lower(Trim("email"))).values("m")))


class OokStandhouderFilter(_KeuzeFilter, _HorizontaalFilter):
    """Ingediende of betaalde standhouder-inschrijving met hetzelfde e-mailadres."""
    title = gettext_lazy("Ook standhouder")
    parameter_name = "standhouder"
    opties = (
        ("ja", gettext_lazy("Ja"), _IS_STANDHOUDER),
        ("nee", gettext_lazy("Nee"), ~_IS_STANDHOUDER),
    )

    def queryset(self, request, queryset):
        if self.value():
            queryset = queryset.annotate(_standhouder_mail=Lower(Trim("mail")))
        return super().queryset(request, queryset)


class StandhouderStatusFilter(DropdownFilter):
    title = _('Status')
    parameter_name = 'status'

    def lookups(self, request, model_admin):
        return [
            ('actief', _('Actieve inschrijvingen')),
            ('concept', _('Concept')),
            ('ingediend', _('Ingediend')),
            ('all', _('Alle statussen')),
        ]

    def queryset(self, request, queryset):
        value = self.value()
        if value == 'concept':
            return queryset.filter(status=StandhouderInschrijvingStatus.CONCEPT)
        if value == 'ingediend':
            return queryset.filter(status=StandhouderInschrijvingStatus.INGEDIEND)
        if value == 'all':
            return queryset
        return queryset.exclude(status=StandhouderInschrijvingStatus.CONCEPT)


class EvenementEinddatumFilter(DropdownFilter):
    title = _('Einddatum')
    parameter_name = 'einddatum'
    # Eigen waarde i.p.v. "": zonder parameter stuurt changelist_view door naar 'future'.
    all_option = ['all', _('Alle')]

    def lookups(self, request, model_admin):
        return [
            ('future', _('In de toekomst')),
            ('past', _('Verlopen')),
        ]

    def queryset(self, request, queryset):
        now = timezone.now()
        value = self.value()

        if value == 'past':
            return queryset.filter(einde_datum__lt=now)
        if value == 'future':
            return queryset.filter(einde_datum__gte=now)
        return queryset
    
# MODELS #
@admin.register(Ticket)
class TicketAdmin(SimpleHistoryAdmin, ModelAdmin):
    list_display = (
        'titel', 'event', 'prijs_weergave', 'is_gratis_display',
        'enkel_inkom_display', 'participants_count', 'remaining_tickets', 'is_sold_out',
    )
    list_filter = ('event', 'is_gratis', 'enkel_inkom', 'disable_ticket')
    list_filter_submit = True
    ordering = ("id",)
    search_fields = ('titel', 'event__titel')
    autocomplete_fields = ('event',)
    fieldsets = (
        (_("Algemeen"), {
            "fields": ("event", "titel", "subtitel", "icon", "max_deelnemers", "disable_ticket"),
        }),
        (_("Prijs & type"), {
            "fields": ("is_gratis", "enkel_inkom", "price"),
            "description": _(
                "Vink 'Gratis' aan voor een ticket van €0,00. "
                "Vink 'Ticket aan de deur' aan als het ticket niet online te koop is. "
                "Beide samen = gratis deurticket."
            ),
        }),
        (_("Eigenschappen"), {
            "fields": ("voordelen_tekst", "nadelen_tekst"),
            "description": _("Eén eigenschap per regel. Dit verschijnt op de ticketkaart op de evenementpagina."),
        }),
        (_("Toegang op het ticket"), {
            "fields": ("toegang_start", "toegang_einde"),
        }),
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        from djmoney.forms.widgets import MoneyWidget

        if db_field.name == "price":
            kwargs["widget"] = MoneyWidget(
                amount_widget=forms.NumberInput(attrs={"step": "0.01"}),
                choices=[("EUR", "Euro")],
            )
        if db_field.name in ("voordelen_tekst", "nadelen_tekst"):
            kwargs["widget"] = forms.Textarea(attrs={"rows": 4})
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    @display(description=_("Prijs"))
    def prijs_weergave(self, obj):
        if obj.is_gratis:
            return _("Gratis")
        return obj.price

    @display(
        description=_("Gratis"),
        label={True: "success", False: "info"},
    )
    def is_gratis_display(self, obj):
        return obj.is_gratis, (_("Ja") if obj.is_gratis else _("Nee"))

    @display(
        description=_("Ticket aan de deur"),
        label={True: "warning", False: "info"},
    )
    def enkel_inkom_display(self, obj):
        return obj.enkel_inkom, (_("Ja") if obj.enkel_inkom else _("Nee"))

    @display(
        description=_("Sold out"),
        label={
            True: "danger",
            False: "success"
        }
    )
    def is_sold_out(self, obj):
        label = _("Sold out!") if obj.is_sold_out else _("Available")
        return obj.is_sold_out, label
    

@admin.register(Partner)
class PartnerAdmin(SimpleHistoryAdmin, ModelAdmin, ImportExportModelAdmin):
    import_form_class = ImportForm
    export_form_class = SelectableFieldsExportForm

    list_display = (
        'display_header',
        'toon_op_pagina_display',
        'toon_knop_display',
        'volgorde',
    )
    list_filter = ('toon_op_pagina', 'toon_knop')
    ordering = ('volgorde', 'name')

    search_fields = ('name', 'info')

    fields = (
        'name',
        'logo',
        'website_url',
        'info',
        'toon_op_pagina',
        'toon_knop',
        'volgorde',
    )

    @display(description=_("Naam"), header=True)
    def display_header(self, instance: Partner):
        return [
            instance.name,
            None,
            instance.name,
            {
                "path": instance.logo.url,
                "height": 24,
                "width": 24,
                "borderless": True,
                "squared": True,
            },
        ]

    @display(
        description=_("Toon op partnerpagina"),
        label={
            True: "success",
            False: "danger",
        },
    )
    def toon_op_pagina_display(self, obj: Partner):
        label = _("Ja") if obj.toon_op_pagina else _("Nee")
        return obj.toon_op_pagina, label

    @display(
        description=_("Toon knop"),
        label={
            True: "success",
            False: "danger",
        },
    )
    def toon_knop_display(self, obj: Partner):
        label = _("Ja") if obj.toon_knop else _("Nee")
        return obj.toon_knop, label


@admin.register(AanbodItem)
class AanbodItemAdmin(ModelAdmin):
    list_display = ("display_header", "actief")
    list_filter = ("actief",)
    search_fields = ("naam",)
    ordering = ("naam",)

    @display(description=_("Naam"), header=True)
    def display_header(self, instance: AanbodItem):
        header = [
            instance.naam,
            None,
            instance.naam,
        ]
        if instance.icoon:
            header.append(
                {
                    "path": instance.icoon.url,
                    "height": 24,
                    "width": 24,
                    "borderless": True,
                    "squared": True,
                }
            )
        return header


@admin.register(Participant)
class ParticipantAdmin(SimpleHistoryAdmin, ModelAdmin, ImportExportModelAdmin):
    import_form_class = ImportForm
    export_form_class = SelectableFieldsExportForm
    
    list_display = ['mail', 'evenement', 'payment_status', 'attendance']
    # Deelnemers van één bestelling moeten na elkaar komen: de lijst toont ze gegroepeerd (nieuwste eerst).
    ordering = (F('payment_id').desc(nulls_last=True), 'id')

    @display(description=_("Evenement"))
    def evenement(self, obj):
        return mark_safe('<a href="{}">{}</a>'.format(
            reverse("admin:pokemon_evenement_change", args=(obj.ticket.event.pk,)),
            obj.ticket.event.titel
        ))

    @display(
        description=_('Status van Betaling'),
        label={
            PaymentStatus.PAID: "success",
            PaymentStatus.OPEN: "warning",
            PaymentStatus.CANCELED: "danger",
            PaymentStatus.EXPIRED: "danger",
            PaymentStatus.FAILED: "danger",
            PaymentStatus.REFUNDED: "warning",
        },
        header=True,
    )
    def payment_status(self, obj):
        if obj.payment is None:
            return PaymentStatus.OPEN
        return obj.payment.status

    @display(
        description=_("Attended"),
        label={
            True: "success",
            False: "danger"
        }
    )
    def attendance(self, obj):
        label = _("Yes") if obj.attended else _("No")
        return obj.attended, label

    search_fields = ('mail', 'payment__first_name', 'payment__last_name')
    list_filter = (
        EvenementFilter,
        TicketVoorEvenementFilter,
        BetalingFilter,
        AanwezigFilter,
        BezoekerFilter,
        GroepsgrootteFilter,
        KortingscodeFilter,
        OokStandhouderFilter,
    )

    list_filter_submit = True
    actions_detail = ["generate_ticket", "send_confirmation_mail"]
    change_list_template = "admin/pokemon/participant_change_list.html"

    class Media:
        js = ("pokemon/js/admin-event-filters.js",)

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context["tickets_by_event_json"] = json.dumps(tickets_by_event_options())
        response = super().changelist_view(request, extra_context=extra_context)
        cl = getattr(response, "context_data", {}).get("cl")
        if cl is not None:
            response.context_data["bestellingen"] = voeg_bezoekers_toe(
                groepeer_per_bestelling(cl.result_list, cl.queryset)
            )
            gekozen = Evenement.objects.filter(pk=request.GET.get("evenement") or None).first()
            response.context_data.update(
                gekozen_evenement=gekozen,
                inzichten=evenement_inzichten(gekozen) if gekozen else None,
                # Volgorde = staven van de grafiek: nieuw, 1, 2, 3+ keer eerder.
                loyaliteit_links=json.dumps([
                    cl.get_query_string({"bezoeker": waarde}, ["p"]) for waarde in ("nieuw", "1", "2", "3")
                ]),
            )
        return response

    def get_urls(self):
        return [
            path(
                "bezoekers/<int:participant_id>/",
                self.admin_site.admin_view(self.bezoeker_view),
                name="pokemon_bezoeker",
            ),
            path(
                "<int:participant_id>/aanwezig/",
                self.admin_site.admin_view(self.aanwezig_view),
                name="pokemon_participant_aanwezig",
            ),
            path(
                "<int:participant_id>/verwijderen/",
                self.admin_site.admin_view(self.verwijder_ticket_view),
                name="pokemon_participant_verwijderen",
            ),
            path(
                "bestelling/<int:payment_id>/verwijderen/",
                self.admin_site.admin_view(self.verwijder_bestelling_view),
                name="pokemon_bestelling_verwijderen",
            ),
            path(
                "bestelling/<int:payment_id>/bevestiging/",
                self.admin_site.admin_view(self.bevestiging_view),
                name="pokemon_bestelling_bevestiging",
            ),
        ] + super().get_urls()

    # Snelle acties vanuit de dropdown van een bestelling (deelnemer-acties.js).
    @method_decorator(require_POST)
    def aanwezig_view(self, request, participant_id):
        deelnemer = get_object_or_404(Participant, pk=participant_id)
        if not self.has_change_permission(request, deelnemer):
            raise PermissionDenied
        deelnemer.attended = not deelnemer.attended
        deelnemer.save(update_fields=["attended"])
        return JsonResponse({"attended": deelnemer.attended})

    @method_decorator(require_POST)
    def verwijder_ticket_view(self, request, participant_id):
        deelnemer = get_object_or_404(Participant, pk=participant_id)
        if not self.has_delete_permission(request, deelnemer):
            raise PermissionDenied
        deelnemer.delete()
        return JsonResponse({"verwijderd": 1})

    @method_decorator(require_POST)
    def verwijder_bestelling_view(self, request, payment_id):
        """Verwijdert de tickets van een bestelling; de betaling zelf blijft bewaard (Mollie-historiek)."""
        deelnemers = list(Participant.objects.filter(payment_id=payment_id))
        if not deelnemers:
            raise Http404
        if not all(self.has_delete_permission(request, d) for d in deelnemers):
            raise PermissionDenied
        for deelnemer in deelnemers:
            deelnemer.delete()  # één per één, zodat de geschiedenis elke verwijdering bijhoudt
        return JsonResponse({"verwijderd": len(deelnemers)})

    @method_decorator(require_POST)
    def bevestiging_view(self, request, payment_id):
        """Stuurt de bevestigingsmail met alle tickets van een betaalde bestelling opnieuw."""
        betaling = get_object_or_404(
            Payment.objects.filter(status=PaymentStatus.PAID, participant__isnull=False).distinct(), pk=payment_id
        )
        if not self.has_change_permission(request):
            raise PermissionDenied
        try:
            betaling.send_mail()
        except Exception as fout:  # mailserver of PDF: toon de fout aan de beheerder i.p.v. een 500
            return JsonResponse({"fout": str(fout)}, status=502)
        return JsonResponse({"verstuurd": True})

    def bezoeker_view(self, request, participant_id):
        if not self.has_view_permission(request):
            raise PermissionDenied
        deelnemer = get_object_or_404(Participant, pk=participant_id)
        mail = sleutel(deelnemer.mail)
        alle = (met_mail([mail]) if mail else Participant.objects.filter(pk=deelnemer.pk)).order_by("id")
        groepen = groepeer_per_bestelling(alle, alle)
        groepen.sort(key=lambda g: g["evenementen"][0].start_datum, reverse=True)
        geldig = alle.filter(GELDIG).select_related("payment", "ticket__event")
        profiel = bundel_per_bezoeker(geldig).get(mail) if mail else None
        standen = (
            standhouder_inschrijvingen().annotate(_mail=Lower(Trim("email"))).filter(_mail=mail)
            .select_related("evenement").order_by("-evenement__start_datum") if mail else []
        )
        return render(request, "admin/pokemon/participant/bezoeker.html", {
            **self.admin_site.each_context(request),
            "title": profiel["naam"] if profiel and profiel["naam"] else (mail or _("Bezoeker")),
            "opts": self.model._meta,
            "mail": mail,
            "profiel": profiel,
            "bestellingen": groepen,
            "standen": standen,
        })

    @action(description=_("Genereer Ticket"))
    def generate_ticket(modeladmin, request, object_id: int):
        participant = get_object_or_404(Participant, pk=object_id)

        return participant.generate_ticket()

    @action(description=_("Stuur bevestiging mail"))
    def send_confirmation_mail(modeladmin, request, object_id: int):
        participant = get_object_or_404(Participant, pk=object_id)

        try:
            participant.payment.send_mail()
            messages.success(request, _("Bevestigings mail is verstuurd!"))
        
        except Exception as e:
            messages.error(request, _("Bevestigings mail versturen mislukt. Error: ") + str(e))
        

        return redirect(reverse('admin:pokemon_participant_change', args=[participant.pk]))


@admin.register(Kortingscode)
class KortingscodeAdmin(SimpleHistoryAdmin, ModelAdmin):
    list_display = (
        "code",
        "toepassingsgebied",
        "discount_type",
        "amount",
        "actief",
        "aantal_gebruikt",
        "max_gebruik",
        "geldig_tot",
    )
    list_filter = ("actief", "toepassingsgebied", "discount_type")
    search_fields = ("code",)
    filter_horizontal = ("evenementen", "tickets")
    fieldsets = (
        (None, {
            "fields": ("code", "toepassingsgebied", "discount_type", "amount", "actief"),
            "description": _(
                "Zelfde code-string mag twee keer: één voor tickets en één voor standhouders."
            ),
        }),
        (_("Geldigheid"), {
            "fields": ("geldig_van", "geldig_tot", "max_gebruik", "aantal_gebruikt"),
        }),
        (_("Voorwaarden"), {
            "fields": ("min_bedrag", "evenementen", "tickets"),
        }),
    )
    readonly_fields = ("aantal_gebruikt",)


@admin.register(Payment)
class PaymentAdmin(SimpleHistoryAdmin, ModelAdmin):
    list_display = ("mollie_id", "mail", "amount", "korting_bedrag", "kortingscode", "payment_status")
    list_filter = ("status",)
    actions_detail = ["generate_ticket",]

    @display(
        description=_("Status van Betaling"),
        label={
            PaymentStatus.PAID: "success",
            PaymentStatus.OPEN: "warning",
            PaymentStatus.CANCELED: "danger",
            PaymentStatus.EXPIRED: "danger",
            PaymentStatus.FAILED: "danger",
            PaymentStatus.REFUNDED: "warning",
        },
        header=True,
    )
    def payment_status(self, obj):
        return obj.status

    @action(description=_("Generate Ticket"))
    def generate_ticket(modeladmin, request, object_id: int):
        p = get_object_or_404(Payment, pk=object_id)

        return p.generate_ticket()


@admin.register(Evenement)
class EvenementAdmin(SimpleHistoryAdmin, ModelAdmin):
    form = EvenementAdminForm
    list_display = ('display_header', 'participants_count', 'remaining_tickets', 'is_sold_out')
    change_form_template = "admin/pokemon/evenement/change_form.html"
    change_list_template = "admin/pokemon/evenement/change_list.html"
    inlines = [
        TicketInline,
        StandhoudersTab,
        EvenementFotoInline,
    ]
    actions_detail = ["deelnemers_inzichten", "generate_qr_code"]
    list_filter = (
        EvenementEinddatumFilter,
        'toon_op_site',
        'highlight_event',
        'enable_inschrijvingen',
        'enable_standhouder',
    )
    list_filter_submit = True

    search_fields = ('titel', 'start_datum', 'einde_datum', 'locatie_lang')

    readonly_fields = ("zaalplan_overzicht",)

    fieldsets = (
        (_("Pagina"), {
            "classes": ["tab"],
            "fields": (
                ("titel", "slug"),
                "afbeelding",
                "intro_op_index",
                "titel_sectie_a",
                "tekst_sectie_a",
            ),
        }),
        (_("Weergave"), {
            "classes": ["tab"],
            "fields": ("toon_op_site", "highlight_event", "volgorde", "partners"),
        }),
        (_("Aanbod"), {
            "classes": ["tab"],
            "fields": ("aanbod_volgorde", "aanbod_beschrijving"),
        }),
        (_("Datum & locatie"), {
            "classes": ["tab"],
            "fields": (
                ("start_datum", "einde_datum"),
                "locatie_kort",
                "locatie_lang",
                ("latitude", "longitude"),
            ),
        }),
        # Klasse "elders": niet in de Algemeen-tab maar in een andere tab bovenaan
        # (Tickets: tickets_tab.html, Standhouders: standhouders_tab.html).
        (None, {
            "classes": ["elders", "tickets"],
            "fields": ("enable_inschrijvingen", "max_deelnemers"),
            "description": _("Ticketverkoop voor bezoekers. De tickets zelf beheer je hieronder."),
        }),
        (None, {
            "classes": ["elders", "standhouders", "algemeen"],
            "fields": (
                ("enable_standhouder", "standhouder_betaling_verplicht"),
                ("standhouder_inbegrepen", "standhouder_prijzen"),
            ),
        }),
        (None, {
            "classes": ["elders", "standhouders", "tafels"],
            "fields": (
                "standhouder_max_tafels",
                "standhouder_zaalplan_actief",
                "zaalplan_overzicht",
                "standhouder_prijs_per_tafel",
                "standhouder_borg_per_tafel",
                ("standhouder_prijs_excl_btw", "standhouder_prijs_btw_percentage"),
            ),
        }),
    )

    @display(description=_("Zaalplan"))
    def zaalplan_overzicht(self, obj):
        if not obj or not obj.pk:
            return _("Sla het evenement eerst op; daarna kan je het zaalplan tekenen in de subtab Zaalplan.")
        # evenement-admin.js houdt het aantal tafels live bij terwijl je het zaalplan bewerkt.
        return format_html(
            '<div class="ev-zaalplan"><span data-zaalplan-samenvatting>{}</span>'
            '<button type="button" class="ev-zaalplan__knop" data-open-subtab="zaalplan">{} <span aria-hidden="true">→</span></button>'
            '<span class="ev-zaalplan__uitleg">{}</span></div>',
            _("Nog geen zaalplan getekend."),
            _("Open de zaalplan-editor"),
            _("De editor staat in de subtab Zaalplan, bovenaan deze tab."),
        )

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        # De voorvertoning hergebruikt een test-inschrijving; na opslaan moet die de nieuwe instellingen tonen.
        clear_studio_preview_inschrijving(request, form.instance)
        if "aanbod_volgorde" in form.cleaned_data:
            EvenementAanbod.objects.filter(evenement=form.instance).delete()
            EvenementAanbod.objects.bulk_create([
                EvenementAanbod(evenement=form.instance, item_id=item_id, volgorde=index)
                for index, item_id in enumerate(form.cleaned_data["aanbod_volgorde"])
            ])

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name in ("standhouder_prijs_per_tafel", "standhouder_borg_per_tafel"):
            kwargs["widget"] = EuroMoneyWidget()
        if db_field.name == "standhouder_zaalplan_actief":
            kwargs.update(widget=UnfoldZaalplanKeuzeWidget(), label=_("Tafelkeuze"), help_text="")
        if db_field.name in ("latitude", "longitude"):
            kwargs["widget"] = UnfoldAdminTextInputWidget(attrs={"inputmode": "decimal"})
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                '<int:object_id>/zaalplan/settings/',
                self.admin_site.admin_view(self.zaalplan_settings_view),
                name='pokemon_zaalplan_settings',
            ),
            path(
                '<int:object_id>/zaalplan/generate/',
                self.admin_site.admin_view(self.zaalplan_generate_view),
                name='pokemon_zaalplan_generate',
            ),
            path(
                '<int:object_id>/zaalplan/cel/',
                self.admin_site.admin_view(self.zaalplan_save_cel_view),
                name='pokemon_zaalplan_save_cel',
            ),
            path(
                '<int:object_id>/zaalplan/merge/',
                self.admin_site.admin_view(self.zaalplan_merge_view),
                name='pokemon_zaalplan_merge',
            ),
            path(
                '<int:object_id>/zaalplan/split/',
                self.admin_site.admin_view(self.zaalplan_split_view),
                name='pokemon_zaalplan_split',
            ),
            path(
                '<int:object_id>/standhouder-studio/preview/',
                self.admin_site.admin_view(self.standhouder_studio_preview_view),
                name='pokemon_standhouder_studio_preview',
            ),
            path(
                '<int:object_id>/standhouder-studio/vragen/',
                self.admin_site.admin_view(self.standhouder_studio_vragen_list_view),
                name='pokemon_standhouder_studio_vragen',
            ),
            path(
                '<int:object_id>/standhouder-studio/vragen/save/',
                self.admin_site.admin_view(self.standhouder_studio_vraag_save_view),
                name='pokemon_standhouder_studio_vraag_save',
            ),
            path(
                '<int:object_id>/standhouder-studio/vragen/delete/',
                self.admin_site.admin_view(self.standhouder_studio_vraag_delete_view),
                name='pokemon_standhouder_studio_vraag_delete',
            ),
            path(
                '<int:object_id>/standhouder-studio/vragen/reorder/',
                self.admin_site.admin_view(self.standhouder_studio_vragen_reorder_view),
                name='pokemon_standhouder_studio_vragen_reorder',
            ),
        ]
        return custom_urls + urls

    def _get_or_create_zaalplan(self, evenement):
        zaalplan, _ = Zaalplan.objects.get_or_create(evenement=evenement)
        return zaalplan

    def zaalplan_settings_view(self, request, object_id):
        if request.method != 'POST':
            return JsonResponse({'success': False, 'error': 'POST required'}, status=405)
        evenement = get_object_or_404(Evenement, pk=object_id)
        zaalplan = self._get_or_create_zaalplan(evenement)
        try:
            data = json.loads(request.body)
            zaalplan.rijen = int(data.get('rijen', zaalplan.rijen))
            zaalplan.kolommen = int(data.get('kolommen', zaalplan.kolommen))
            zaalplan.standaard_prijs = data.get('standaard_prijs', zaalplan.standaard_prijs.amount)
            if 'prijs_excl_btw' in data:
                zaalplan.prijs_excl_btw = bool(data['prijs_excl_btw'])
            if data.get('btw_percentage') is not None and data.get('btw_percentage') != '':
                zaalplan.btw_percentage = data['btw_percentage']
            zaalplan.save()
            zaalplan.genereer_rooster()
            return JsonResponse({'success': True, 'grid': serialize_zaalplan_grid(zaalplan)})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

    def zaalplan_generate_view(self, request, object_id):
        if request.method != 'POST':
            return JsonResponse({'success': False, 'error': 'POST required'}, status=405)
        evenement = get_object_or_404(Evenement, pk=object_id)
        zaalplan = self._get_or_create_zaalplan(evenement)
        try:
            data = json.loads(request.body)
            zaalplan.rijen = int(data.get('rijen', zaalplan.rijen))
            zaalplan.kolommen = int(data.get('kolommen', zaalplan.kolommen))
            if data.get('standaard_prijs') is not None:
                zaalplan.standaard_prijs = data['standaard_prijs']
            if 'prijs_excl_btw' in data:
                zaalplan.prijs_excl_btw = bool(data['prijs_excl_btw'])
            if data.get('btw_percentage') is not None and data.get('btw_percentage') != '':
                zaalplan.btw_percentage = data['btw_percentage']
            zaalplan.save()
            zaalplan.genereer_rooster()
            return JsonResponse({'success': True, 'grid': serialize_zaalplan_grid(zaalplan)})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

    def zaalplan_save_cel_view(self, request, object_id):
        if request.method != 'POST':
            return JsonResponse({'success': False, 'error': 'POST required'}, status=405)
        evenement = get_object_or_404(Evenement, pk=object_id)
        zaalplan = self._get_or_create_zaalplan(evenement)
        try:
            data = json.loads(request.body)
            cel = get_object_or_404(ZaalplanCel, pk=data['cel_id'], zaalplan=zaalplan)

            if cel.is_bezet():
                return JsonResponse({'success': False, 'error': _('Deze cel heeft een echte boeking en kan niet gewijzigd worden.')}, status=400)

            # Rechtermuisklik: cel volledig leegmaken (ontgroepen, type leeg, reset)
            if data.get('leegmaken'):
                if cel.groep:
                    cel.ontgroepeer()
                cel.refresh_from_db()
                cel.cel_type = CelType.LEEG
                cel.label = ''
                cel.prijs = None
                cel.borg = None
                cel.gereserveerd = False
                cel.telt_als_tafels = 1
                cel.save()
                return JsonResponse({'success': True, 'grid': serialize_zaalplan_grid(zaalplan)})

            primary = cel.primary_cel()

            # Type toepassen op de hele groep zodat een samengevoegde entiteit consistent blijft
            if 'cel_type' in data:
                cel.groepsleden().update(cel_type=data['cel_type'])

            # Reservatie geldt voor de hele entiteit (hoofdcel)
            if 'gereserveerd' in data:
                primary.refresh_from_db()
                primary.gereserveerd = bool(data['gereserveerd'])
                primary.save(update_fields=['gereserveerd'])

            # Label/prijs/borg/tafelgewicht horen bij de hoofdcel van de groep
            primary.refresh_from_db()
            if 'label' in data:
                primary.label = data['label']
            if 'prijs' in data:
                primary.prijs = data['prijs'] if data['prijs'] not in (None, '') else None
            if 'borg' in data:
                primary.borg = data['borg'] if data['borg'] not in (None, '') else None
            if 'telt_als_tafels' in data:
                try:
                    telt_als = int(data['telt_als_tafels'] or 1)
                except (TypeError, ValueError):
                    raise ValueError(_('Geef een geldig aantal tafels op.'))
                if telt_als < 1:
                    raise ValueError(_('Een tafel moet voor minstens 1 tafel meetellen.'))
                primary.telt_als_tafels = telt_als
            primary.save()

            return JsonResponse({'success': True, 'grid': serialize_zaalplan_grid(zaalplan)})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

    def zaalplan_merge_view(self, request, object_id):
        if request.method != 'POST':
            return JsonResponse({'success': False, 'error': 'POST required'}, status=405)
        evenement = get_object_or_404(Evenement, pk=object_id)
        zaalplan = self._get_or_create_zaalplan(evenement)
        try:
            data = json.loads(request.body)
            cel_ids = data.get('cel_ids', [])
            geselecteerd = list(ZaalplanCel.objects.filter(pk__in=cel_ids, zaalplan=zaalplan))
            if len(geselecteerd) < 2:
                return JsonResponse({'success': False, 'error': _('Selecteer minstens twee cellen om samen te voegen.')}, status=400)

            # Bestaande groepen die geraakt worden, volledig meenemen
            geraakte_groepen = {c.groep for c in geselecteerd if c.groep}
            cellen = list(geselecteerd)
            if geraakte_groepen:
                cellen += list(ZaalplanCel.objects.filter(zaalplan=zaalplan, groep__in=geraakte_groepen))
            cellen = {c.pk: c for c in cellen}.values()

            for cel in cellen:
                if cel.is_bezet():
                    return JsonResponse({'success': False, 'error': _('Een van de cellen is al bezet en kan niet samengevoegd worden.')}, status=400)

            # Nieuw groep-id
            hoogste = zaalplan.cellen.exclude(groep=None).order_by('-groep').values_list('groep', flat=True).first()
            nieuw_groep_id = (hoogste or 0) + 1

            cellen = sorted(cellen, key=lambda c: (c.rij, c.kolom))
            primary = cellen[0]
            # Houd het bestaande type aan; als alles leeg is, blijft het leeg (geen automatische tafel)
            bestaand_type = next((c.cel_type for c in cellen if c.cel_type != CelType.LEEG), CelType.LEEG)

            pks = [c.pk for c in cellen]
            ZaalplanCel.objects.filter(pk__in=pks).update(
                groep=nieuw_groep_id,
                cel_type=bestaand_type,
            )
            # Label van bestaande primary behouden, andere labels wissen
            ZaalplanCel.objects.filter(pk__in=pks).exclude(pk=primary.pk).update(
                label='', prijs=None, borg=None, telt_als_tafels=1,
            )

            return JsonResponse({'success': True, 'grid': serialize_zaalplan_grid(zaalplan)})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

    def zaalplan_split_view(self, request, object_id):
        if request.method != 'POST':
            return JsonResponse({'success': False, 'error': 'POST required'}, status=405)
        evenement = get_object_or_404(Evenement, pk=object_id)
        zaalplan = self._get_or_create_zaalplan(evenement)
        try:
            data = json.loads(request.body)
            cel = get_object_or_404(ZaalplanCel, pk=data['cel_id'], zaalplan=zaalplan)
            if cel.is_bezet():
                return JsonResponse({'success': False, 'error': _('Deze cel is bezet en kan niet gewijzigd worden.')}, status=400)
            cel.ontgroepeer()
            return JsonResponse({'success': True, 'grid': serialize_zaalplan_grid(zaalplan)})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

    def _standhouder_studio_boot(self, request, evenement):
        """Data voor de vragen-editor en voorvertoning in de Standhouders-tab."""
        from django.middleware.csrf import get_token

        object_id = evenement.pk
        return {
            'previewUrl': reverse('admin:pokemon_standhouder_studio_preview', args=[object_id]),
            'previewSteps': preview_steps_for(evenement),
            'vragen': [
                serialize_standhouder_vraag(v)
                for v in StandhouderVraag.objects.filter(evenement=evenement).order_by("volgorde", "id")
            ],
            'vraagTypes': [{"value": c[0], "label": str(c[1])} for c in VraagType.CHOICES],
            'zaalplanActief': evenement.standhouder_zaalplan_actief,
            'csrfToken': get_token(request),
            'api': {
                'vragen': reverse('admin:pokemon_standhouder_studio_vragen', args=[object_id]),
                'vraagSave': reverse('admin:pokemon_standhouder_studio_vraag_save', args=[object_id]),
                'vraagDelete': reverse('admin:pokemon_standhouder_studio_vraag_delete', args=[object_id]),
                'vragenReorder': reverse('admin:pokemon_standhouder_studio_vragen_reorder', args=[object_id]),
            },
        }

    def change_view(self, request, object_id, form_url="", extra_context=None):
        evenement = self.get_object(request, unquote(object_id))
        if evenement is not None:
            # Geen get_or_create: een zaalplan ontstaat pas bij de eerste wijziging in de editor.
            zaalplan = Zaalplan.objects.filter(evenement=evenement).first()
            extra_context = {
                **(extra_context or {}),
                "standhouder_studio_boot": self._standhouder_studio_boot(request, evenement),
                "zaalplan_editor": {
                    "zaalplan": zaalplan or Zaalplan(evenement=evenement),
                    "grid": serialize_zaalplan_grid(zaalplan) if zaalplan else None,
                },
            }
        return super().change_view(request, object_id, form_url, extra_context)

    @xframe_options_sameorigin
    def standhouder_studio_preview_view(self, request, object_id):
        # Same-origin iframe in de Standhouders-tab; override default X-Frame-Options: DENY.
        evenement = get_object_or_404(Evenement, pk=object_id)
        step = request.GET.get('step') or request.POST.get('step') or ''

        if request.method == 'POST':
            from pokemon.standhouder_wizard import get_or_create_studio_preview_inschrijving
            inschrijving = get_or_create_studio_preview_inschrijving(request, evenement)
            next_step, err = handle_preview_post(request, evenement, step, inschrijving)
            if err is None:
                return redirect(
                    reverse('admin:pokemon_standhouder_studio_preview', args=[object_id])
                    + f'?step={next_step}'
                )
            context, template = build_preview_step_context(request, evenement, step)
            if hasattr(err, 'is_bound'):
                context['form'] = err
            else:
                context['error'] = str(err)
            return render(request, template, context)

        context, template = build_preview_step_context(request, evenement, step)
        return render(request, template, context)

    def standhouder_studio_vragen_list_view(self, request, object_id):
        evenement = get_object_or_404(Evenement, pk=object_id)
        vragen = [
            serialize_standhouder_vraag(v)
            for v in StandhouderVraag.objects.filter(evenement=evenement).order_by("volgorde", "id")
        ]
        return JsonResponse({'success': True, 'vragen': vragen})

    def _parse_vraag_payload(self, data, evenement, vraag=None):
        tekst = (data.get('tekst') or '').strip()
        if not tekst:
            raise ValueError(_('Vraagtekst is verplicht.'))
        vraag_type = data.get('vraag_type') or VraagType.BOOLEAN
        valid_types = {c[0] for c in VraagType.CHOICES}
        if vraag_type not in valid_types:
            raise ValueError(_('Ongeldig vraagtype.'))

        toeslag_raw = data.get('prijs_toeslag')
        toeslag = None
        if vraag_type != VraagType.MULTISELECT and toeslag_raw not in (None, ''):
            try:
                toeslag = Money(Decimal(str(toeslag_raw)), 'EUR')
            except (InvalidOperation, ValueError) as exc:
                raise ValueError(_('Ongeldige toeslag.')) from exc

        btw_pct = data.get('prijs_toeslag_btw_percentage')
        if btw_pct in (None, ''):
            btw_pct = Decimal('21.00')
        else:
            btw_pct = Decimal(str(btw_pct))

        def opt_int(key):
            val = data.get(key)
            if val in (None, ''):
                return None
            return int(val)

        opties_raw = data.get('opties') or ''
        min_selecties = None
        max_selecties = None

        if vraag_type == VraagType.MULTISELECT:
            if isinstance(opties_raw, list):
                opties_list = opties_raw
            else:
                try:
                    opties_list = json.loads(opties_raw)
                except (json.JSONDecodeError, TypeError) as exc:
                    raise ValueError(_('Ongeldige multiselect-opties.')) from exc
            if not isinstance(opties_list, list) or not opties_list:
                raise ValueError(_('Voeg minstens één optie toe.'))

            seen = set()
            normalized = []
            for item in opties_list:
                if isinstance(item, str):
                    label = item.strip()
                    prijs = None
                elif isinstance(item, dict):
                    label = str(item.get('label') or '').strip()
                    prijs_raw = item.get('prijs')
                    if prijs_raw in (None, ''):
                        prijs = None
                    else:
                        try:
                            prijs = str(Decimal(str(prijs_raw)).quantize(Decimal('0.01')))
                        except (InvalidOperation, ValueError) as exc:
                            raise ValueError(_('Ongeldige optieprijs.')) from exc
                else:
                    raise ValueError(_('Ongeldige multiselect-opties.'))
                if not label:
                    raise ValueError(_('Elke optie heeft een label nodig.'))
                if label in seen:
                    raise ValueError(_('Optielabels moeten uniek zijn.'))
                seen.add(label)
                normalized.append({'label': label, 'prijs': prijs})

            opties_raw = json.dumps(normalized, ensure_ascii=False)
            min_selecties = opt_int('min_selecties')
            max_selecties = opt_int('max_selecties')
            if min_selecties is not None and max_selecties is not None:
                if min_selecties > max_selecties:
                    raise ValueError(_('Min. selecties mag niet groter zijn dan max. selecties.'))
            if max_selecties is not None and max_selecties < 1:
                raise ValueError(_('Max. selecties moet minstens 1 zijn.'))
            toeslag = None
        elif vraag_type == VraagType.SELECT:
            if not str(opties_raw).strip():
                raise ValueError(_('Keuzelijst vereist minstens één optie.'))

        fields = {
            'evenement': evenement,
            'tekst': tekst[:200],
            'vraag_type': vraag_type,
            'opties': opties_raw,
            'verplicht': bool(data.get('verplicht')),
            'volgorde': int(data.get('volgorde') or (vraag.volgorde if vraag else 0)),
            'prijs_toeslag': toeslag,
            'prijs_toeslag_excl_btw': bool(data.get('prijs_toeslag_excl_btw')),
            'prijs_toeslag_btw_percentage': btw_pct,
            'is_borg': bool(data.get('is_borg')),
            'min_selecties': min_selecties,
            'max_selecties': max_selecties,
            'min_tafels': opt_int('min_tafels'),
            'max_tafels': opt_int('max_tafels'),
        }
        return fields

    def standhouder_studio_vraag_save_view(self, request, object_id):
        if request.method != 'POST':
            return JsonResponse({'success': False, 'error': 'POST required'}, status=405)
        evenement = get_object_or_404(Evenement, pk=object_id)
        try:
            data = json.loads(request.body)
            vraag_id = data.get('id')
            vraag = None
            if vraag_id:
                vraag = get_object_or_404(StandhouderVraag, pk=vraag_id, evenement=evenement)
            fields = self._parse_vraag_payload(data, evenement, vraag)
            if vraag:
                for key, value in fields.items():
                    if key == 'evenement':
                        continue
                    setattr(vraag, key, value)
                vraag.save()
            else:
                max_volgorde = (
                    StandhouderVraag.objects.filter(evenement=evenement)
                    .order_by('-volgorde')
                    .values_list('volgorde', flat=True)
                    .first()
                )
                if data.get('volgorde') in (None, ''):
                    fields['volgorde'] = (max_volgorde or 0) + 1
                vraag = StandhouderVraag.objects.create(**fields)
            return JsonResponse({'success': True, 'vraag': serialize_standhouder_vraag(vraag)})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

    def standhouder_studio_vraag_delete_view(self, request, object_id):
        if request.method != 'POST':
            return JsonResponse({'success': False, 'error': 'POST required'}, status=405)
        evenement = get_object_or_404(Evenement, pk=object_id)
        try:
            data = json.loads(request.body)
            vraag = get_object_or_404(StandhouderVraag, pk=data['id'], evenement=evenement)
            vraag.delete()
            return JsonResponse({'success': True})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

    def standhouder_studio_vragen_reorder_view(self, request, object_id):
        if request.method != 'POST':
            return JsonResponse({'success': False, 'error': 'POST required'}, status=405)
        evenement = get_object_or_404(Evenement, pk=object_id)
        try:
            data = json.loads(request.body)
            order = data.get('order') or []
            for index, vraag_id in enumerate(order):
                StandhouderVraag.objects.filter(pk=vraag_id, evenement=evenement).update(volgorde=index)
            vragen = [
                serialize_standhouder_vraag(v)
                for v in StandhouderVraag.objects.filter(evenement=evenement).order_by("volgorde", "id")
            ]
            return JsonResponse({'success': True, 'vragen': vragen})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

    def get_queryset(self, request):
        # Niet via super(): die sorteert al op get_ordering vóór de annotaties bestaan.
        qs = annoteer_site_volgorde(self.model._default_manager.get_queryset())
        return qs.order_by(*self.get_ordering(request))

    def get_ordering(self, request):
        # Zelfde volgorde als de evenementenpagina op de site.
        return SITE_VOLGORDE

    def changelist_view(self, request, extra_context=None):
        # Default list to future events; filtering stays on EvenementEinddatumFilter
        # only so change/delete lookup is not restricted to future rows.
        if 'einddatum' not in request.GET and not request.GET.get('q'):
            query = request.GET.copy()
            query['einddatum'] = 'future'
            return redirect(f'{request.path}?{query.urlencode()}')
        return super().changelist_view(request, extra_context)

    @display(description=_("Titel"), header=True)
    def display_header(self, instance: Evenement):
        return [
            instance.titel,
            None,
            instance.titel,
            {
                "path": instance.afbeelding.url,
                "height": 24,
                "width": 24,
                "borderless": True,
                "squared": True,
            },
        ]
    
    @display(
        description=_("Uitverkocht"),
        label={
            True: "danger",
            False: "success"
        }
    )
    def is_sold_out(self, obj):
        label = _("Sold out!") if obj.is_sold_out else _("Available")
        return obj.is_sold_out, label

    def view_on_site(self, obj):
        return obj.get_absolute_url()
    
    @action(description=_("Deelnemers & inzichten"))
    def deelnemers_inzichten(modeladmin, request, object_id: int):
        return redirect(f"{reverse('admin:pokemon_participant_changelist')}?evenement={int(object_id)}")

    @action(description=_("Genereer QR Code"))
    def generate_qr_code(modeladmin, request, object_id: int):
        evenement = get_object_or_404(Evenement, pk=object_id)

        url = request.build_absolute_uri(evenement.get_absolute_url())
        qr = qrcode.make(url)

        # Save the QR code to an in-memory file
        buffer = BytesIO()
        qr.save(buffer, format="PNG")
        buffer.seek(0)

        # Create an HTTP response with the image
        response = HttpResponse(buffer, content_type="image/png")
        response['Content-Disposition'] = f'attachment; filename=qr_{evenement.titel}.png'
        return response      
    

@admin.register(IndexFoto)
class IndexFotoAdmin(ModelAdmin):
    list_display = ('display_header', 'category', 'is_active')
    search_fields = ('titel',)
    list_filter = (
        ('category', admin.ChoicesFieldListFilter),
    )

    @display(description=_("Titel"), header=True)
    def display_header(self, instance: IndexFoto):
        return [
            instance.titel,
            None,
            instance.titel,
            {
                "path": instance.afbeelding.url,
                "height": 72,
                "width": 72,
                "borderless": True,
                "squared": True,
            },
        ]

    @display(
        description=_("Actief"),
        label={
            True: "success",
            False: "danger",
        },
    )
    def is_active(self, obj):
        label = _("Ja") if obj.active else _("Nee")
        return obj.active, label


@admin.register(Sponsor)
class SponsorAdmin(SimpleHistoryAdmin, ModelAdmin, ImportExportModelAdmin):
    import_form_class = ImportForm
    export_form_class = SelectableFieldsExportForm

    list_display = ('display_header', 'toon_op_voorpagina', 'toon_in_footer_display', 'toon_op_sponsor_pg_display')
    ordering = ('id',)

    search_fields = ('naam', 'info', )

    @display(description=_("Naam"), header=True)
    def display_header(self, instance: Sponsor):
        return [
            instance.naam,
            None,
            instance.naam,
            {
                "path": instance.logo.url,
                "height": 24,
                "width": 24,
                "borderless": True,
                "squared": True,
            },
        ]
    
    @display(
        description=_("Toon op voorpagina"),
        label={
            True: "success",
            False: "danger"
        }
    )
    def toon_op_voorpagina(self, obj: Sponsor):
        label = _("Ja") if obj.toon_op_index else _("Nee")
        return obj.toon_op_index, label
    
    @display(
        description=_("Toon in footer"),
        label={
            True: "success",
            False: "danger"
        }
    )
    def toon_in_footer_display(self, obj: Sponsor):
        label = _("Ja") if obj.toon_in_footer else _("Nee")
        return obj.toon_in_footer, label
    
    @display(
        description=_("Toon op sponsors pagina"),
        label={
            True: "success",
            False: "danger"
        }
    )
    def toon_op_sponsor_pg_display(self, obj: Sponsor):
        label = _("Ja") if obj.toon_op_sponsors_pagina else _("Nee")
        return obj.toon_op_sponsors_pagina, label


@admin.register(TicketEigenschap)
class TicketEigenschapAdmin(SimpleHistoryAdmin, ModelAdmin):
    list_display = ('tekst', 'is_voordeel', 'volgorde')
    list_editable = ('is_voordeel', 'volgorde')
    search_fields = ('tekst',)

    def has_module_permission(self, request):
        return False


@admin.register(StandhouderInschrijving)
class StandhouderInschrijvingAdmin(SimpleHistoryAdmin, ModelAdmin):
    list_display = (
        'bedrijfsnaam', 'naam', 'evenement_link', 'status', 'payment_status',
        'totaal_bedrag_display', 'tafels_display', 'aangemaakt_op',
    )
    list_filter = (StandhouderStatusFilter, StandhouderEvenementFilter)
    list_filter_submit = True

    search_fields = (
        'bedrijfsnaam', 'naam', 'email', 'telefoon',
        'btw_of_kvk_nummer', 'bedrijfsnummer',
    )
    readonly_fields = ('aangemaakt_op', 'bijgewerkt_op')

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if "status" not in request.GET:
            return qs.exclude(status=StandhouderInschrijvingStatus.CONCEPT)
        return qs

    @display(description=_("Evenement"))
    def evenement_link(self, obj):
        return mark_safe('<a href="{}">{}</a>'.format(
            reverse("admin:pokemon_evenement_change", args=(obj.evenement.pk,)),
            obj.evenement.titel,
        ))

    @display(
        description=_("Status van Betaling"),
        label={
            PaymentStatus.PAID: "success",
            PaymentStatus.OPEN: "warning",
            PaymentStatus.CANCELED: "danger",
            PaymentStatus.EXPIRED: "danger",
            PaymentStatus.FAILED: "danger",
            PaymentStatus.REFUNDED: "warning",
        },
        header=True,
    )
    def payment_status(self, obj):
        if obj.payment is None:
            return PaymentStatus.OPEN
        return obj.payment.status

    @display(description=_("Totaalbedrag"))
    def totaal_bedrag_display(self, obj):
        # Vermijd django-money + nl locale double-formatting (€ 127,05,00).
        if obj.totaal_bedrag is None:
            return "—"
        return f"€{obj.totaal_bedrag.amount:.2f}"

    @display(description=_("Tafels"))
    def tafels_display(self, obj):
        if obj.zaalplan_actief:
            labels = ', '.join(c.display_label for c in obj.gekozen_tafels)
            if not labels:
                return _("Zaalplan: —")
            return _("Zaalplan: %(labels)s") % {"labels": labels}
        return _("Aantal: %(n)s") % {"n": obj.aantal_tafels_manueel or 0}


@admin.register(GateDevice)
class GateDeviceAdmin(ModelAdmin):
    list_display = (
        "name",
        "online_badge",
        "status_badge",
        "scans_today",
        "api_key_prefix",
        "is_active",
        "last_used_at",
    )
    list_filter = ("is_active",)
    search_fields = ("name", "api_key_prefix")
    readonly_fields = (
        "api_key_prefix",
        "created_at",
        "last_used_at",
        "last_heartbeat_at",
        "last_status",
        "reported_config",
    )
    actions_list = ["open_monitor"]
    actions_detail = ["open_gate_dashboard"]

    def get_fields(self, request, obj=None):
        if obj is None:
            return ("name", "is_active")
        return (
            "name",
            "is_active",
            "api_key_prefix",
            "created_at",
            "last_used_at",
            "last_heartbeat_at",
            "last_status",
            "reported_config",
        )

    def get_queryset(self, request):
        today_start = timezone.localtime().replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return super().get_queryset(request).annotate(
            today_scans=Count(
                "scan_logs", filter=Q(scan_logs__created_at__gte=today_start)
            )
        )

    @display(description=_("Verbinding"), label=True)
    def online_badge(self, obj):
        return _("Online") if obj.is_online else _("Offline")

    @display(description=_("Status"))
    def status_badge(self, obj):
        return obj.get_last_status_display()

    @display(description=_("Scans vandaag"), ordering="today_scans")
    def scans_today(self, obj):
        return obj.today_scans

    def save_model(self, request, obj, form, change):
        if not change:
            raw_key = GateDevice.generate_api_key()
            obj.set_api_key(raw_key)
            messages.warning(
                request,
                _(
                    "API key (copy now — it will not be shown again): %(key)s"
                )
                % {"key": raw_key},
            )
        super().save_model(request, obj, form, change)

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                'monitor/',
                self.admin_site.admin_view(self.gate_monitor_view),
                name='pokemon_gate_monitor',
            ),
            path(
                'monitor/status/',
                self.admin_site.admin_view(self.gate_monitor_status_view),
                name='pokemon_gate_monitor_status',
            ),
            path(
                '<int:object_id>/dashboard/',
                self.admin_site.admin_view(self.gate_dashboard_view),
                name='pokemon_gate_dashboard',
            ),
            path(
                '<int:object_id>/dashboard/status/',
                self.admin_site.admin_view(self.gate_dashboard_status_view),
                name='pokemon_gate_dashboard_status',
            ),
            path(
                '<int:object_id>/dashboard/config/',
                self.admin_site.admin_view(self.gate_dashboard_config_view),
                name='pokemon_gate_dashboard_config',
            ),
            path(
                '<int:object_id>/dashboard/config-options/',
                self.admin_site.admin_view(self.gate_dashboard_config_options_view),
                name='pokemon_gate_dashboard_config_options',
            ),
        ]
        return custom_urls + urls

    @action(description=_("Gate monitor"))
    def open_monitor(self, request):
        return redirect(reverse('admin:pokemon_gate_monitor'))

    @action(description=_("Live dashboard"))
    def open_gate_dashboard(self, request, object_id: int):
        return redirect(reverse('admin:pokemon_gate_dashboard', args=[object_id]))

    def gate_monitor_view(self, request):
        payload = monitor_payload()
        return render(request, 'admin/pokemon/gate_monitor.html', {
            **self.admin_site.each_context(request),
            'title': _('Gate monitor'),
            'boot_json': json.dumps({
                'statusUrl': reverse('admin:pokemon_gate_monitor_status'),
                'detailUrlTemplate': reverse(
                    'admin:pokemon_gate_dashboard', args=[0]
                ).replace('/0/', '/__ID__/'),
                'pollMs': 2000,
                **payload,
            }),
        })

    def gate_monitor_status_view(self, request):
        filters = scan_filters_from_params(request.GET)
        device_id = request.GET.get('device_id')
        if device_id:
            try:
                device_id = int(device_id)
            except (TypeError, ValueError):
                device_id = None
        else:
            device_id = None
        return JsonResponse(
            monitor_payload(
                request.GET.get('since_scan_id'),
                filters=filters,
                device_id=device_id,
            )
        )

    def gate_dashboard_view(self, request, object_id):
        device = get_object_or_404(
            GateDevice.objects.select_related("remote_event", "remote_ticket"),
            pk=object_id,
        )
        filters = scan_filters_from_params(request.GET)
        payload = device_payload(device, filters=filters)
        config_options = gate_config_options()
        return render(request, 'admin/pokemon/gate_dashboard.html', {
            **self.admin_site.each_context(request),
            'title': _('Gate dashboard'),
            'device': device,
            'monitor_url': reverse('admin:pokemon_gate_monitor'),
            'boot_json': json.dumps({
                'statusUrl': reverse(
                    'admin:pokemon_gate_dashboard_status', args=[object_id]
                ),
                'configUrl': reverse(
                    'admin:pokemon_gate_dashboard_config', args=[object_id]
                ),
                'configOptionsUrl': reverse(
                    'admin:pokemon_gate_dashboard_config_options', args=[object_id]
                ),
                'pollMs': 2000,
                'configOptions': config_options,
                **payload,
            }),
        })

    def gate_dashboard_status_view(self, request, object_id):
        device = get_object_or_404(
            GateDevice.objects.select_related("remote_event", "remote_ticket"),
            pk=object_id,
        )
        filters = scan_filters_from_params(request.GET)
        return JsonResponse(
            device_payload(
                device,
                request.GET.get('since_scan_id'),
                filters=filters,
            )
        )

    def gate_dashboard_config_view(self, request, object_id):
        if request.method != 'POST':
            return JsonResponse(
                {'success': False, 'message': 'Onbekend verzoek.'},
                status=400,
            )
        device = get_object_or_404(GateDevice, pk=object_id)
        try:
            data = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse(
                {'success': False, 'message': 'Ongeldige JSON.'},
                status=400,
            )

        event_id = data.get('event_id')
        ticket_id = data.get('ticket_id')
        debug = bool(data.get('debug'))
        if event_id is not None:
            try:
                event_id = int(event_id)
            except (TypeError, ValueError):
                return JsonResponse(
                    {'success': False, 'message': 'Ongeldig evenement-ID.'},
                    status=400,
                )
        else:
            event_id = None
        if ticket_id is not None:
            try:
                ticket_id = int(ticket_id)
            except (TypeError, ValueError):
                return JsonResponse(
                    {'success': False, 'message': 'Ongeldig ticket-ID.'},
                    status=400,
                )
        else:
            ticket_id = None

        try:
            device = apply_remote_gate_config(device, event_id, ticket_id, debug=debug)
        except GateConfigError as exc:
            return JsonResponse(
                {'success': False, 'message': exc.message},
                status=400,
            )

        device = GateDevice.objects.select_related(
            "remote_event", "remote_ticket"
        ).get(pk=device.pk)
        return JsonResponse({
            'success': True,
            'config': device_payload(device)['device']['config'],
        })

    def gate_dashboard_config_options_view(self, request, object_id):
        get_object_or_404(GateDevice, pk=object_id)
        return JsonResponse(gate_config_options())


@admin.register(GateScanLog)
class GateScanLogAdmin(ModelAdmin):
    list_display = ("created_at", "device", "outcome", "message", "participant_id_raw")
    list_filter = ("success", ("device", RelatedDropdownFilter))
    search_fields = ("message", "participant_id_raw")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @display(description=_("Resultaat"), label=True)
    def outcome(self, obj):
        return _("Toegelaten") if obj.success else _("Geweigerd")


class EnergyCostWidget(forms.TextInput):
    template_name = "admin/pokemon/widgets/energy_cost.html"

    def __init__(self, attrs=None):
        super().__init__(attrs)
        self.attrs.setdefault("class", "te-energy-value")
        self.attrs.setdefault("tabindex", "-1")
        self.attrs.setdefault("aria-hidden", "true")

    ENERGY_ICONS = {
        "dart": "bi-bullseye",
        "electric": "bi-lightning-charge-fill",
        "fire": "bi-fire",
        "water": "bi-droplet-fill",
        "grass": "bi-tree-fill",
        "psychic": "bi-eye-fill",
        "fighting": "bi-hammer",
        "darkness": "bi-moon-fill",
        "metal": "bi-gem",
        "colorless": "bi-star-fill",
    }

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        selected = [s.strip() for s in str(value or "").split(",") if s.strip()]
        context["widget"]["selected"] = [
            {"value": item, "icon": self.ENERGY_ICONS.get(item, "bi-star-fill")}
            for item in selected
        ]
        context["widget"]["types"] = [
            {"value": value, "label": label, "icon": self.ENERGY_ICONS.get(value, "bi-star-fill")}
            for value, label in TeamKaartType.choices
        ]
        return context


class TeamLidAanvalForm(forms.ModelForm):
    class Meta:
        model = TeamLidAanval
        fields = "__all__"
        widgets = {
            "kost": EnergyCostWidget(),
            "tekst": forms.Textarea(attrs={"rows": 2}),
        }


class _PrefixedInlineFormSet(BaseInlineFormSet):
    prefix_name = ""

    @classmethod
    def get_default_prefix(cls):
        return cls.prefix_name or super().get_default_prefix()


class AanvalFormSet(_PrefixedInlineFormSet):
    prefix_name = "aanvallen"


class WeetjeFormSet(_PrefixedInlineFormSet):
    prefix_name = "weetjes"


class SocialFormSet(_PrefixedInlineFormSet):
    prefix_name = "socials"


class TeamLidAanvalInline(StackedInline):
    model = TeamLidAanval
    form = TeamLidAanvalForm
    formset = AanvalFormSet
    extra = 1
    ordering = ("volgorde", "pk")
    fields = ("naam", "kost", "schade", "tekst", "volgorde")
    verbose_name = "Aanval"
    verbose_name_plural = "Aanvallen"


class TeamLidWeetjeInline(TabularInline):
    model = TeamLidWeetje
    formset = WeetjeFormSet
    extra = 1
    ordering = ("volgorde", "pk")
    fields = ("label", "waarde", "volgorde")
    verbose_name = "Kaartgegeven"
    verbose_name_plural = "Kaartgegevens"


class TeamLidSocialInline(TabularInline):
    model = TeamLidSocial
    formset = SocialFormSet
    extra = 0
    ordering = ("volgorde", "pk")
    fields = ("platform", "url", "volgorde")
    verbose_name = "Social link"
    verbose_name_plural = "Social links"


class TeamLidVolgordeInline(TabularInline):
    model = TeamLid
    extra = 0
    ordering = ("volgorde", "pk")
    fields = ("naam", "rol", "volgorde", "zichtbaar")
    readonly_fields = ("naam", "rol")
    show_change_link = True
    verbose_name = "Teamlid"
    verbose_name_plural = "Teamleden in deze groep"

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(TeamGroep)
class TeamGroepAdmin(ModelAdmin):
    list_display = ("naam", "zichtbaar", "volgorde", "leden_count")
    list_editable = ("zichtbaar", "volgorde")
    list_display_links = ("naam",)
    search_fields = ("naam",)
    ordering = ("volgorde", "pk")
    inlines = [TeamLidVolgordeInline]
    fields = ("naam", "beschrijving", "zichtbaar", "volgorde")

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_leden=Count("leden"))

    @display(description="Leden")
    def leden_count(self, obj):
        return obj._leden


@admin.register(TeamLid)
class TeamLidAdmin(ModelAdmin):
    change_form_template = "admin/pokemon/teamlid/change_form.html"
    list_display = ("display_header", "groep", "volgorde", "zichtbaar", "kaart_type")
    list_editable = ("volgorde", "zichtbaar")
    list_display_links = ("display_header",)
    list_filter = ("groep", "zichtbaar", "kaart_type")
    list_filter_submit = True
    search_fields = ("naam", "rol", "slug")
    ordering = ("groep__volgorde", "groep_id", "volgorde", "pk")
    prepopulated_fields = {"slug": ("naam",)}
    inlines = [TeamLidAanvalInline, TeamLidWeetjeInline, TeamLidSocialInline]
    fieldsets = (
        ("1. Lid", {
            "classes": ["tab"],
            "fields": ("groep", "volgorde", "zichtbaar", "naam", "slug", "rol", "bio"),
        }),
        ("2. Kaart", {
            "classes": ["tab"],
            "fields": (
                "kaart_type",
                "hp",
                "fase",
                "foto",
                "soort",
                "ability_naam",
                "ability_tekst",
                "flavor",
                "illustrator",
            ),
        }),
        ("3. Stats", {
            "classes": ["tab"],
            "fields": (
                "zwakte",
                "zwakte_waarde",
                "resistentie",
                "resistentie_waarde",
                "terugtrek",
            ),
        }),
        ("4. Slab", {
            "classes": ["tab"],
            "fields": ("slab_label", "slab_grade"),
        }),
        ("5. Detail", {
            "classes": ["tab"],
            "fields": ("over", "quote"),
        }),
    )

    class Media:
        css = {"all": (
            "vendor/bootstrap-icons/bootstrap-icons.css",
            "pokemon/css/team-admin.css",
        )}

    def get_urls(self):
        urls = super().get_urls()
        extra = [
            path(
                "preview/",
                self.admin_site.admin_view(self.preview_view),
                name="pokemon_teamlid_preview",
            ),
        ]
        return extra + urls

    def preview_view(self, request):
        from pokemon.team import kaart_van_preview, lid_to_kaart

        lid = None
        object_id = request.POST.get("object_id") or request.GET.get("object_id")
        if object_id:
            lid = TeamLid.objects.filter(pk=object_id).prefetch_related(
                "aanvallen", "weetjes", "socials"
            ).first()

        if request.method == "POST":
            person = kaart_van_preview(request.POST, request.FILES, lid)
            totaal = person.pop("team_totaal")
        elif lid:
            zichtbaar = list(
                TeamLid.objects.filter(zichtbaar=True, groep__zichtbaar=True)
                .values_list("pk", flat=True)
            )
            if lid.pk in zichtbaar:
                nummer = f"{zichtbaar.index(lid.pk) + 1:03d}"
                totaal = f"{len(zichtbaar):03d}"
            else:
                nummer = f"{len(zichtbaar) + 1:03d}"
                totaal = f"{len(zichtbaar) + 1:03d}"
            person = lid_to_kaart(lid, nummer=nummer, totaal=totaal)
        else:
            person = kaart_van_preview({}, None, None)
            totaal = person.pop("team_totaal")

        return render(request, "admin/pokemon/teamlid/preview.html", {
            "person": person,
            "team_totaal": totaal,
            "verborgen": request.method == "POST" and not person.get("zichtbaar", True),
        })

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name in ("bio", "flavor", "ability_tekst"):
            kwargs["widget"] = forms.Textarea(attrs={"rows": 3})
        if db_field.name == "over":
            kwargs["widget"] = forms.Textarea(attrs={"rows": 6})
        if db_field.name == "beschrijving":
            kwargs["widget"] = forms.Textarea(attrs={"rows": 3})
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    @display(description="Naam", header=True)
    def display_header(self, instance: TeamLid):
        header = [instance.naam, instance.rol or None, instance.naam]
        if instance.foto:
            header.append(
                {
                    "path": instance.foto.url,
                    "height": 24,
                    "width": 24,
                    "borderless": True,
                    "squared": True,
                }
            )
        return header
