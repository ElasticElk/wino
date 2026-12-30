from decimal import Decimal

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.db import connections
from django.db.models import Avg, F, Q, Sum
from django.db.models.functions import Coalesce
from django.forms import model_to_dict
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils.formats import number_format
from django.views.generic import DeleteView, DetailView, FormView, TemplateView
from django_filters.views import FilterView

from wine_cellar.apps.scanner.households import HouseholdScopedMixin
from wine_cellar.apps.storage.models import StorageItem
from wine_cellar.apps.user.views import get_user_settings
from wine_cellar.apps.wine.achievements import month_tally, progress
from wine_cellar.apps.wine.filters import WineFilter
from wine_cellar.apps.wine.forms import WineEditForm, WineForm, image_fields_map
from wine_cellar.apps.wine.models import CellarAchievement, Wine, WineImage


class HomePageView(HouseholdScopedMixin, TemplateView):
    template_name = "homepage.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        household_wines = self.scoped(Wine.objects.all())
        wines = household_wines.count()
        wines_in_stock = (
            household_wines.filter(
                storageitem__isnull=False, storageitem__deleted=False,
            )
            .distinct()
            .count()
        )
        countries = household_wines.values_list("country").distinct().count()
        oldest = "-"
        youngest = "-"
        try:
            dated = household_wines.filter(vintage__isnull=False)
            oldest = dated.earliest("vintage").vintage
            youngest = dated.latest("vintage").vintage
        except Wine.DoesNotExist:
            pass
        total_value = StorageItem.objects.aggregate(
            total=Sum(
                Coalesce("price", "wine__price"),
                filter=Q(deleted=False, wine__household=self.household),
            )
        )["total"] or Decimal("0")
        total_value = total_value.quantize(Decimal("0"))
        user_settings = get_user_settings(self.request.user)
        currency = settings.CURRENCY_SYMBOLS.get(
            getattr(user_settings, "currency", "EUR"), "€"
        )

        formatted_price = number_format(total_value, use_l10n=True)
        total_value = f"{formatted_price}{currency}"

        context.update(
            {
                "wines": wines,
                "wines_in_stock": wines_in_stock,
                "countries": countries,
                "oldest": oldest,
                "youngest": youngest,
                "total_value": total_value,
                "gamification_enabled": bool(
                    getattr(self.household, "gamification_enabled", False)
                ),
                "achievements": [],
                "month_tally": {"standings": []},
                "challenge_progress": {"tracks": [], "missing": [], "close": []},
            }
        )
        if context["gamification_enabled"] and self.household:
            context["achievements"] = list(
                CellarAchievement.objects.filter(household=self.household)[:8]
            )
            context["month_tally"] = month_tally(self.household)
            context["challenge_progress"] = progress(self.household)
        return context


class WineCreateView(HouseholdScopedMixin, FormView):
    template_name = "wine_create.html"
    form_class = WineForm
    success_url = reverse_lazy("wine-list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if "user" not in kwargs:
            kwargs["user"] = self.request.user
        if "code" in self.kwargs:
            kwargs["initial"].update({"barcode": self.kwargs["code"]})
        return kwargs

    def form_valid(self, form):
        form_step = form.cleaned_data.get("form_step", 5)

        # assume form_step is last step if not send
        if form_step is None:
            form_step = 5
        if form_step == 5 or "save_finish" in self.request.POST:
            self.process_form_data(self.request.user, form.cleaned_data, self.household)
            return super().form_valid(form)
        elif form_step < 5:
            # FIXME: hacky workaround to increase form_step field
            form.data = form.data.copy()
            form.data["form_step"] = form.cleaned_data["form_step"] + 1
            return super().form_invalid(form)

        return super().form_invalid(form)

    @staticmethod
    def process_form_data(user, cleaned_data, household=None):
        abv = cleaned_data["abv"]
        size = cleaned_data["size"][0]
        category = cleaned_data["category"]
        barcode = cleaned_data["barcode"]
        comment = cleaned_data["comment"]
        producer = cleaned_data.get("producer", "")
        country = cleaned_data["country"]
        region = cleaned_data["region"]
        appellation = cleaned_data["appellation"]
        food_pairings = cleaned_data["food_pairings"]
        source = cleaned_data["source"]
        price = cleaned_data["price"]
        vineyards = cleaned_data["vineyard"]
        grapes = cleaned_data["grapes"]
        name = cleaned_data["name"]
        rating = cleaned_data["rating"]
        vintage = cleaned_data["vintage"]
        wine_type = cleaned_data["wine_type"]
        attributes = cleaned_data["attributes"]
        drink_by = cleaned_data["drink_by"]
        location = cleaned_data["location"]

        wine = Wine(
            abv=abv,
            size=size,
            category=category,
            country=country,
            region=region[0] if region else None,
            appellation=appellation[0] if appellation else None,
            name=name,
            producer=producer,
            barcode=barcode,
            user=user,
            # Without this the wine is invisible to the API and the bot, which
            # scope by household — the web form used to create orphans.
            household=household,
            vintage=vintage,
            drink_by=drink_by,
            wine_type=wine_type,
            comment=comment,
            rating=rating,
            price=price,
            location=location,
        )
        wine.save()

        wine.vineyard.set(vineyards),
        wine.grapes.set(grapes)
        wine.food_pairings.set(food_pairings)
        wine.source.set(source)
        wine.attributes.set(attributes)

        for form_field, image_type in image_fields_map.items():
            image = cleaned_data.get(form_field)
            if image:
                WineImage.objects.get_or_create(
                    image=image, wine=wine, user=user, image_type=image_type
                )


class WineUpdateView(HouseholdScopedMixin, FormView):
    template_name = "wine_edit.html"
    form_class = WineEditForm
    success_url = reverse_lazy("wine-list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if "user" not in kwargs:
            kwargs["user"] = self.request.user
        return kwargs

    def get_initial(self):
        initial = super().get_initial()
        wine = get_object_or_404(self.scoped(Wine.objects.all()), pk=self.kwargs["pk"])
        initial.update(model_to_dict(wine))
        return initial

    def form_valid(self, form):
        wine = get_object_or_404(self.scoped(Wine.objects.all()), pk=self.kwargs["pk"])
        self.process_form_data(wine, self.request.user, form.cleaned_data)
        self.success_url = reverse_lazy("wine-detail", kwargs={"pk": wine.pk})
        return super().form_valid(form)

    @staticmethod
    def process_form_data(wine, user, cleaned_data):
        abv = cleaned_data["abv"]
        size = cleaned_data["size"][0]
        category = cleaned_data["category"]
        barcode = cleaned_data["barcode"]
        comment = cleaned_data["comment"]
        producer = cleaned_data.get("producer", "")
        country = cleaned_data["country"]
        region = cleaned_data["region"]
        appellation = cleaned_data["appellation"]
        food_pairings = cleaned_data["food_pairings"]
        source = cleaned_data["source"]
        price = cleaned_data["price"]
        vineyards = cleaned_data["vineyard"]
        grapes = cleaned_data["grapes"]
        name = cleaned_data["name"]
        rating = cleaned_data["rating"]
        vintage = cleaned_data["vintage"]
        drink_by = cleaned_data["drink_by"]
        wine_type = cleaned_data["wine_type"]
        attributes = cleaned_data["attributes"]
        location = cleaned_data["location"]

        wine.abv = abv
        wine.size = size
        wine.category = category
        wine.comment = comment
        wine.country = country
        wine.region = region[0] if region else None
        wine.appellation = appellation[0] if appellation else None
        wine.name = name
        wine.producer = producer
        wine.barcode = barcode
        wine.rating = rating
        wine.vintage = vintage
        wine.drink_by = drink_by
        wine.wine_type = wine_type
        wine.price = price
        wine.location = location
        wine.save()

        wine.vineyard.set(vineyards)
        wine.grapes.set(grapes)
        wine.food_pairings.set(food_pairings)
        wine.attributes.set(attributes)
        wine.source.set(source)

        from wine_cellar.apps.club.sync import sync_opened_events_for_wine

        sync_opened_events_for_wine(wine)

        for form_field, image_type in image_fields_map.items():
            image = cleaned_data.get(form_field)
            existing_image = WineImage.objects.filter(
                wine=wine, user=user, image_type=image_type
            )
            if image is False or not hasattr(image, "instance"):
                if existing_image.exists():
                    existing_image.first().image.delete()
                    existing_image.delete()
            if image and not hasattr(image, "instance"):
                WineImage.objects.get_or_create(
                    image=image, wine=wine, user=user, image_type=image_type
                )


class WineDetailView(HouseholdScopedMixin, DetailView):
    template_name = "wine_detail.html"
    model = Wine

    def get_queryset(self):
        return self.scoped(super().get_queryset())

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        currency = "USD"
        if hasattr(self.request.user, "user_settings"):
            currency = self.request.user.user_settings.currency or "USD"
        wine = ctx["wine"]
        ctx["viewer_currency"] = currency
        ctx["market_price_display"] = wine.market_price_display(currency)
        return ctx


class WineListView(HouseholdScopedMixin, FilterView):
    model = Wine
    template_name = "wine_list.html"
    context_object_name = "wines"
    filterset_class = WineFilter
    paginate_by = 10

    def get_queryset(self):
        qs = super().get_queryset().order_by("-created")
        qs = qs.annotate(
            effective_price=Coalesce(
                Avg("storageitem__price"),
                F("price"),
            )
        )
        return self.scoped(qs)


class WineScanView(TemplateView):
    template_name = "scan_wine.html"


class WineScannedView(HouseholdScopedMixin, TemplateView):
    template_name = "scanned_wine.html"

    def dispatch(self, request, *args, **kwargs):
        from wine_cellar.apps.wine.barcodes import (
            barcode_lookup_variants,
            normalise_barcode,
        )

        code = self.kwargs["code"]
        variants = barcode_lookup_variants(code)
        wine = self.scoped(Wine.objects.filter(barcode__in=variants)).first()
        if wine is None:
            wanted = normalise_barcode(code)
            if wanted:
                wine = next(
                    (
                        row
                        for row in self.scoped(
                            Wine.objects.exclude(barcode__isnull=True).exclude(
                                barcode=""
                            )
                        )
                        if normalise_barcode(row.barcode) == wanted
                    ),
                    None,
                )
        if wine:
            return redirect(reverse("wine-detail", kwargs={"pk": wine.pk}))

        return super().dispatch(request, *args, **kwargs)


class WineDeleteView(HouseholdScopedMixin, DeleteView):
    model = Wine
    template_name = "wine_confirm_delete.html"
    success_url = reverse_lazy("wine-list")

    def get_queryset(self):
        return self.scoped(super().get_queryset())


class WineMapView(HouseholdScopedMixin, TemplateView):
    template_name = "wine_map.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        wines = self.scoped(Wine.objects.all())

        context.update(
            {
                "wines": wines,
            }
        )
        return context


@login_not_required
def health_check(request):
    db_ok = all(conn.cursor().execute("SELECT 1") for conn in connections.all())
    status_code = 200 if db_ok else 503
    return JsonResponse({"status": "ok" if db_ok else "unhealthy"}, status=status_code)
