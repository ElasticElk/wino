from decimal import Decimal

import pycountry
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.templatetags.static import static
from django.urls import reverse
from django.utils.formats import number_format
from django.utils.translation import gettext_lazy as _

from wine_cellar.apps.user.views import get_user_settings
from wine_cellar.apps.wine.utils import user_directory_path


class UserContentModel(models.Model):
    user = models.ForeignKey(get_user_model(), on_delete=models.CASCADE, null=True)
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class WineType(models.TextChoices):
    WHITE = "WH", _("White")
    RED = "RE", _("Red")
    ROSE = "RO", _("Rose")
    SPARKLING = "SP", _("Sparkling")
    DESSERT = "DE", _("Dessert")
    FORTIFIED = "FO", _("Fortified")
    ORANGE = "OR", _("Orange")


class Category(models.TextChoices):
    DRY = "DR", _("Dry")
    SEMI_DRY = "SD", _("Semi-Dry")
    MEDIUM_SWEET = "MS", _("Medium Sweet")
    SWEET = "SW", _("Sweet")
    FEINHERB = "FH", _("Feinherb")


class ImageType(models.TextChoices):
    FRONT = "FR", _("Front")
    BACK = "BA", _("Back")
    LABEL_FRONT = "LF", _("Label Front")
    LABEL_BACK = "LB", _("Label Back")


class Size(UserContentModel):
    name = models.FloatField(verbose_name=_("Size"))

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "user"],
                name="unique size",
            )
        ]

    def __str__(self):
        return str(number_format(self.name, use_l10n=True))


class Grape(UserContentModel):
    name = models.CharField(max_length=100, verbose_name=_("Grape"))

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "user"],
                name="unique grape",
            )
        ]

    def __str__(self):
        if self.name:
            return self.name
        return ""


class Region(UserContentModel):
    name = models.CharField(max_length=100, verbose_name=_("Region"))

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "user"],
                name="unique region",
            )
        ]

    def __str__(self):
        return self.name


class Appellation(UserContentModel):
    name = models.CharField(max_length=100, verbose_name=_("Appellation"))

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "user"],
                name="unique appellation",
            )
        ]

    def __str__(self):
        return self.name


class Vineyard(UserContentModel):
    name = models.CharField(max_length=100)
    website = models.CharField(max_length=100, null=True)
    region = models.CharField(max_length=250, null=True)
    country = models.CharField(
        max_length=3,
        null=True,
        choices={country.alpha_2: country.name for country in pycountry.countries},
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "country", "region", "user"],
                name="unique vineyard",
            )
        ]

    def __str__(self):
        return self.name


class FoodPairing(UserContentModel):
    name = models.CharField(max_length=100, verbose_name=_("Food"))

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "user"],
                name="unique food pairing",
            )
        ]

    def __str__(self):
        return self.name


class Attribute(UserContentModel):
    name = models.CharField(max_length=100)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "user"],
                name="unique attributes",
            )
        ]

    def __str__(self):
        return self.name


class Source(UserContentModel):
    name = models.CharField(max_length=250)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["name", "user"],
                name="unique source",
            )
        ]

    def __str__(self):
        return self.name


class Wine(UserContentModel):
    user = models.ForeignKey(get_user_model(), on_delete=models.CASCADE, null=True)
    household = models.ForeignKey(
        "scanner.Household", on_delete=models.CASCADE, null=True,
        related_name="wines",
    )
    name = models.CharField(max_length=100)
    # Was packed into `comment` as "Producer: X | tasting notes" and parsed back
    # by prefix match in four places. Any update carrying a producer but no
    # description rebuilt the string and silently destroyed the notes.
    producer = models.CharField(max_length=100, blank=True, default="")
    barcode = models.CharField(max_length=100, null=True)
    wine_type = models.CharField(max_length=2, choices=WineType)
    category = models.CharField(max_length=2, choices=Category, null=True)
    grapes = models.ManyToManyField(Grape)
    attributes = models.ManyToManyField(Attribute)
    food_pairings = models.ManyToManyField(FoodPairing)
    abv = models.FloatField(null=True, blank=True)
    size = models.ForeignKey(Size, on_delete=models.SET_NULL, null=True)
    vintage = models.PositiveIntegerField(
        validators=[MinValueValidator(1900)],
        null=True,
    )
    drink_by = models.DateField(blank=True, null=True)
    drink_by_reminded_on = models.DateField(blank=True, null=True)
    comment = models.CharField(max_length=500, blank=True)
    rating = models.PositiveIntegerField(
        null=True,
        validators=[MinValueValidator(0), MaxValueValidator(10)],
    )
    country = models.CharField(
        max_length=3,
        choices={country.alpha_2: country.name for country in pycountry.countries},
    )
    region = models.ForeignKey(Region, on_delete=models.SET_NULL, null=True)
    appellation = models.ForeignKey(Appellation, on_delete=models.SET_NULL, null=True)
    location = models.JSONField(max_length=500, null=True, blank=True)
    vineyard = models.ManyToManyField(Vineyard)
    source = models.ManyToManyField(Source)
    price = models.DecimalField(max_digits=6, decimal_places=2, null=True)

    # External quality/price reference data — populated by Grok at scan time
    # or via /api/wines/<pk>/refresh-references/. Distinct from `rating` (personal)
    # and `price` (purchase price).
    critic_score = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text=_("Average critic score 0-100 (Parker/WS scale)"),
    )
    vivino_rating = models.DecimalField(
        max_digits=3,
        decimal_places=1,
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(5)],
        help_text=_("Vivino community rating 0.0-5.0"),
    )
    category_rating = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text=_("Weighted blend: 70% critic_score + 30% (vivino_rating x 20)"),
    )
    market_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_("Estimated replacement / market price"),
    )
    market_price_currency = models.CharField(
        max_length=3,
        null=True,
        blank=True,
        choices=settings.CURRENCIES,
    )
    reference_updated = models.DateTimeField(null=True, blank=True)
    reference_confidence = models.CharField(
        max_length=6,
        null=True,
        blank=True,
        choices=[("high", "High"), ("medium", "Medium"), ("low", "Low")],
    )

    def save(self, *args, **kwargs):
        if self.barcode:
            from wine_cellar.apps.wine.barcodes import normalise_barcode
            self.barcode = normalise_barcode(self.barcode) or None
        # Computed category_rating from whatever signals are available:
        #   both → 70/30 weighted blend
        #   critic only → critic directly
        #   Vivino only → Vivino normalised (×20)
        #   neither → cleared (so refreshes that lose both sources don't keep stale)
        if self.critic_score is not None and self.vivino_rating is not None:
            vivino_norm = float(self.vivino_rating) * 20.0
            self.category_rating = round(self.critic_score * 0.7 + vivino_norm * 0.3)
        elif self.critic_score is not None:
            self.category_rating = int(self.critic_score)
        elif self.vivino_rating is not None:
            self.category_rating = round(float(self.vivino_rating) * 20.0)
        else:
            self.category_rating = None
        super().save(*args, **kwargs)

    @property
    def category_label(self) -> str:
        """Word label for category_rating.

        Outstanding / Excellent / Very Good / Good / Average.

        Bands recalibrated for the 70/30 critic+Vivino composite, which tops out
        ~5 points below pure critic scores because Vivino rarely exceeds 4.3-4.5.
        """

        score = self.category_rating
        if score is None:
            return ""
        if score >= 95:
            return "Outstanding"
        if score >= 85:
            return "Excellent"
        if score >= 80:
            return "Very Good"
        if score >= 75:
            return "Good"
        return "Average"

    def market_price_display(self, target_currency: str) -> str:
        """Human-readable market price, converted where we can.

        Prices are stored in whatever currency they were actually found in —
        a real EUR listing for an Italian wine is worth more than nothing at
        all. When there's no conversion rate for that currency, show the
        original rather than hiding a price we do have.
        """
        from wine_cellar.apps.wine.utils import convert_price

        if self.market_price is None or not self.market_price_currency:
            return ""

        amount = convert_price(
            self.market_price, self.market_price_currency, target_currency,
        )
        if amount is None:
            original = settings.CURRENCY_SYMBOLS.get(
                self.market_price_currency, self.market_price_currency + " ",
            )
            return f"{original}{self.market_price:,.0f}"

        symbol = settings.CURRENCY_SYMBOLS.get(target_currency, target_currency)
        if self.market_price_currency != target_currency:
            # Say so — a converted figure shouldn't read as a quoted one.
            original = settings.CURRENCY_SYMBOLS.get(
                self.market_price_currency, self.market_price_currency + " ",
            )
            return f"{symbol}{amount:,.0f} (from {original}{self.market_price:,.0f})"
        return f"{symbol}{amount:,.0f}"

    def get_absolute_url(self):
        return reverse("wine-detail", kwargs={"pk": self.pk})

    @property
    def get_vineyards(self):
        return "\n".join([str(vineyard) for vineyard in self.vineyard.all()])

    @property
    def get_grapes(self):
        return ", ".join([str(grape) for grape in self.grapes.all()])

    @property
    def get_sources(self):
        return ", ".join([str(s) for s in self.source.all()])

    @property
    def get_attributes(self):
        return "\n".join([str(attribute) for attribute in self.attributes.all()])

    @property
    def get_price_with_currency(self):
        user_settings = get_user_settings(self.user)
        currency = settings.CURRENCY_SYMBOLS.get(
            getattr(user_settings, "currency", "EUR"), "€"
        )
        formatted_price = number_format(self.price, use_l10n=True)
        return f"{formatted_price}{currency}"

    @property
    def get_average_price_with_currency(self):
        user_settings = get_user_settings(self.user)
        currency = settings.CURRENCY_SYMBOLS.get(
            getattr(user_settings, "currency", "EUR"), "€"
        )
        avg_price = self.storageitem_set.aggregate(avg_price=models.Avg("price"))[
            "avg_price"
        ]

        if avg_price is None:
            return None
        avg_price = avg_price.quantize(Decimal("0.00"))
        formatted_price = number_format(avg_price, use_l10n=True)
        return f"{formatted_price}{currency}"

    @property
    def get_food_pairings(self):
        return "\n".join([str(pairing) for pairing in self.food_pairings.all()])

    @property
    def get_type(self):
        return WineType(self.wine_type).label

    @property
    def get_category(self):
        if self.category:
            return Category(self.category).label

    @property
    def total_stock(self):
        return self.storageitem_set.filter(deleted=False).count()

    @property
    def get_stock(self):
        return self.storageitem_set.filter(deleted=False).order_by(
            "storage", "row", "column"
        )

    @property
    def image(self):
        i = self.wineimage_set.first()
        if not i:
            return static("images/bottle.svg")
        return i.image.url

    @property
    def image_thumbnail(self):
        i = self.wineimage_set.filter(image_type=ImageType.FRONT)
        if not i:
            return static("images/bottle.svg")
        front = i.first()
        if front.thumbnail:
            return front.thumbnail.url
        # return normal image as fallback
        return front.image.url

    @property
    def image_thumbnails(self):
        images = {img.image_type: img for img in self.wineimage_set.all()}
        order = [
            ImageType.FRONT,
            ImageType.BACK,
            ImageType.LABEL_FRONT,
            ImageType.LABEL_BACK,
        ]
        result = []
        for image_type in order:
            image = images.get(image_type)
            if image:
                src = image.thumbnail.url if image.thumbnail else image.image.url
                result.append(src)
        return result

    @property
    def country_name(self):
        return pycountry.countries.get(alpha_2=self.country).name

    @property
    def country_icon(self):
        return pycountry.countries.get(alpha_2=self.country).flag

    class Meta:
        indexes = [
            models.Index(
                fields=["household", "drink_by"],
                name="wine_household_drink_by_idx",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "name",
                    "wine_type",
                    "abv",
                    "size",
                    "vintage",
                    "country",
                    "household",
                ],
                name="unique wine per household",
            )
        ]


class WineImage(models.Model):
    image = models.ImageField(upload_to=user_directory_path)
    thumbnail = models.ImageField(upload_to=user_directory_path, blank=True, null=True)
    wine = models.ForeignKey(Wine, on_delete=models.CASCADE)
    user = models.ForeignKey(get_user_model(), on_delete=models.SET_NULL, null=True)
    image_type = models.CharField(
        max_length=3, choices=ImageType, default=ImageType.FRONT
    )


class CellarAchievement(models.Model):
    """A badge unlocked for a household. No-ops unless gamification is on."""

    household = models.ForeignKey(
        "scanner.Household",
        on_delete=models.CASCADE,
        related_name="achievements",
    )
    user = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, blank=True,
    )
    slug = models.CharField(max_length=64)
    subject = models.CharField(max_length=120, blank=True, default="")
    emoji = models.CharField(max_length=8, default="🍷")
    title = models.CharField(max_length=120)
    detail = models.CharField(max_length=240, blank=True)
    unlocked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["household", "slug", "subject"],
                name="unique_achievement_per_household",
            ),
        ]
        ordering = ["-unlocked_at"]

    def __str__(self):
        return f"{self.household}: {self.title}"


class HouseholdTasteSnapshot(models.Model):
    """Derived taste of a cellar — counts, not ratings.

    Rebuilt from wines in stock plus recent look/winelist intents.
    One row per household; not a quiz and not a Vivino scoreboard.
    """

    household = models.OneToOneField(
        "scanner.Household",
        on_delete=models.CASCADE,
        related_name="taste_snapshot",
    )
    counts = models.JSONField(default=dict, blank=True)
    summary = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Taste: {self.household}"


class TasteIntent(models.Model):
    """A wine they looked at or a list they photographed, without adding it."""

    LOOK = "look"
    WINELIST = "winelist"
    ASK = "ask"
    KIND_CHOICES = [
        (LOOK, "Just looking"),
        (WINELIST, "Wine list"),
        (ASK, "Asked for a recommendation"),
    ]

    household = models.ForeignKey(
        "scanner.Household",
        on_delete=models.CASCADE,
        related_name="taste_intents",
    )
    user = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, blank=True,
    )
    kind = models.CharField(max_length=16, choices=KIND_CHOICES)
    payload = models.JSONField(default=dict, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created"]
        indexes = [
            models.Index(
                fields=["household", "kind", "-created"],
                name="wine_tastei_househo_kind_idx",
            ),
        ]

    def __str__(self):
        return f"{self.household} {self.kind} {self.created:%Y-%m-%d}"


class WineList(models.Model):
    """A To-drink list. Personal lists are user-scoped (open-q #15).

    Club lists (kind=club, club set, owner null) land in phase 3.
    """

    KIND_PERSONAL = "personal"
    KIND_CLUB = "club"
    KIND_CHOICES = [
        (KIND_PERSONAL, "Personal"),
        (KIND_CLUB, "Club"),
    ]
    DEFAULT_PERSONAL_NAME = "To drink"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="wine_lists",
    )
    name = models.CharField(max_length=40)
    kind = models.CharField(
        max_length=8, choices=KIND_CHOICES, default=KIND_PERSONAL,
    )
    club = models.ForeignKey(
        "club.Club",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="wine_lists",
    )
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "name"],
                condition=models.Q(kind="personal", owner__isnull=False),
                name="unique_personal_winelist_name",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="personal", owner__isnull=False)
                    | models.Q(kind="club", owner__isnull=True)
                ),
                name="winelist_owner_matches_kind",
            ),
            models.UniqueConstraint(
                fields=["club"],
                condition=models.Q(kind="club", club__isnull=False),
                name="unique_club_list_per_club",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="personal", club__isnull=True)
                    | models.Q(kind="club", club__isnull=False)
                ),
                name="winelist_club_matches_kind",
            ),
        ]
        indexes = [
            models.Index(fields=["owner", "kind"], name="winelist_owner_kind_idx"),
        ]

    def __str__(self):
        return f"{self.name} ({self.kind})"


def get_or_create_personal_list(user) -> WineList:
    lst, _ = WineList.objects.get_or_create(
        owner=user,
        kind=WineList.KIND_PERSONAL,
        name=WineList.DEFAULT_PERSONAL_NAME,
    )
    return lst


class WineListItem(models.Model):
    SOURCE_CHOICES = [
        ("label", "Label photo"),
        ("barcode", "Barcode"),
        ("typed", "Typed"),
        ("club_feed", "Club feed"),
    ]

    list = models.ForeignKey(
        WineList, on_delete=models.CASCADE, related_name="items",
    )
    name = models.CharField(max_length=100)
    producer = models.CharField(max_length=100, blank=True, default="")
    vintage = models.PositiveIntegerField(null=True, blank=True)
    wine_type = models.CharField(max_length=2, blank=True, default="")
    country = models.CharField(max_length=3, blank=True, default="")
    grape = models.CharField(max_length=100, blank=True, default="")
    barcode = models.CharField(max_length=100, blank=True, default="")
    payload = models.JSONField(default=dict, blank=True)
    wine = models.ForeignKey(
        "wine.Wine",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="list_items",
    )
    source = models.CharField(
        max_length=12, choices=SOURCE_CHOICES, default="label",
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    created = models.DateTimeField(auto_now_add=True)
    touched_at = models.DateTimeField(auto_now=True)
    moved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["list", "wine"],
                condition=models.Q(wine__isnull=False, moved_at__isnull=True),
                name="unique_open_list_item_per_wine",
            ),
        ]
        indexes = [
            models.Index(
                fields=["list", "moved_at", "-created"],
                name="winelistitem_open_idx",
            ),
        ]
        ordering = ["-created"]

    def __str__(self):
        return self.name


class ReferenceLookupCache(models.Model):
    """Public critic/Vivino/price lookup, keyed by normalised identity.

    Shared across households. Stores only reference fields — never comments,
    cellar notes, prices paid, or wine ids.
    """

    key = models.CharField(max_length=64, unique=True)
    payload = models.JSONField(default=dict)
    empty = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        indexes = [
            models.Index(fields=["expires_at"], name="reflkup_expires_idx"),
        ]

    def __str__(self):
        return self.key
