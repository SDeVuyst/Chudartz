from django.db.models import Case, DateTimeField, F, IntegerField, Value, When
from django.utils import timezone

# Eerst de aankomende en lopende evenementen (dichtste startdatum eerst),
# daarna de voorbije (recentste eerst). Gedeeld door de site en de admin.
SITE_VOLGORDE = (
    "is_voorbij",
    "aankomend_datum",
    F("voorbij_datum").desc(nulls_last=True),
    "volgorde",
    "pk",
)


def annoteer_site_volgorde(queryset, now=None):
    now = now or timezone.now()
    return queryset.annotate(
        is_voorbij=Case(
            When(einde_datum__lt=now, then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        ),
        aankomend_datum=Case(
            When(einde_datum__gte=now, then=F("start_datum")),
            output_field=DateTimeField(),
        ),
        voorbij_datum=Case(
            When(einde_datum__lt=now, then=F("start_datum")),
            output_field=DateTimeField(),
        ),
    )
