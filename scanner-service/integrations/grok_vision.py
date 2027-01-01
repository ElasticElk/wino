"""Grok Vision API integration for wine label recognition and photo triage."""

import base64
import json
import logging
import re
import time
import unicodedata
from datetime import datetime
from io import BytesIO

import requests

from integrations.chat_models import _obj, _responses_text, _trailing_json

logger = logging.getLogger(__name__)

GROK_MODEL = "grok-4.3"
# Text-only pick after a list read. Same non-reasoning model as chat
# recommend: ~1-2s, so the extra call stays inside the old ~21s budget
# (vision is still the ~17s part).
WINELIST_RECOMMEND_MODEL = "grok-4.20-0309-non-reasoning"
WINELIST_RECOMMEND_TIMEOUT = 12
WINELIST_PICK_WHY_TIMEOUT = 8
# Long menus include visible_text per row; 4096 truncated those.
WINELIST_VISION_MAX_TOKENS = 8192
TRIAGE_TIMEOUT = 60
IDENTITY_TIMEOUT = 20
WINELIST_LEGIBILITIES = ("readable", "partial", "unreadable")
# Applied only when visible_text is missing or does not strongly support
# the name (identifying words + grape aliases). A matching transcription
# keeps the row readable even below this — 0.4 on a clearly printed
# Chenin must not hide the bottle.
WINELIST_READABLE_CONFIDENCE = 0.45
# Missing visible_text: not readable unless producer + name came back
# with at least this confidence. Documented conservative default: without
# a transcription we cannot check invention, so only a high-confidence
# producer+name pair stays readable.
WINELIST_MISSING_VISIBLE_CONFIDENCE = 0.75

WINELIST_PICK_SCHEMA = _obj({
    "recommendation": _obj({
        "index": {"type": "integer"},
        "name": {"type": "string"},
        "why": {"type": "string"},
    }),
    "alternates": {"type": "array", "items": {"type": "integer"}},
})

_NULLABLE_STR = {"type": ["string", "null"]}
WINELIST_WINE_SCHEMA = _obj({
    "visible_text": {"type": "string"},
    "legibility": {"type": "string", "enum": list(WINELIST_LEGIBILITIES)},
    "confidence": {"type": "number"},
    "name": _NULLABLE_STR,
    "producer": _NULLABLE_STR,
    "grape": _NULLABLE_STR,
    "vintage": {"type": ["integer", "string", "null"]},
    "wine_type": _NULLABLE_STR,
    "region": _NULLABLE_STR,
    "country": _NULLABLE_STR,
    "appellation": _NULLABLE_STR,
    "note": _NULLABLE_STR,
    "detail": _NULLABLE_STR,
    "list_price": {"type": ["number", "null"]},
    "retail_price": {"type": ["number", "null"]},
    "already_owned": {"type": "boolean"},
})
WINELIST_READ_SCHEMA = _obj({
    "type": {"type": "string"},
    "scene": {"type": "string", "enum": ["menu", "shelf", "bottles"]},
    "wines": {"type": "array", "items": WINELIST_WINE_SCHEMA},
    "unreadable_count": {"type": "integer"},
    "currency": {"type": "string"},
    "retail_currency": {"type": "string"},
})

# Italian and Australian labels are often set in capitals. A cellar entry is not.
NAME_STYLE = (
    "Write name and producer the way a merchant would, in ordinary title case. "
    "Never copy the label's ALL CAPS. The name is the cuvée "
    "(Bin 311 Chardonnay, Contino Reserva), not the grape or appellation alone "
    "unless that is genuinely all that is printed. Producer is a proper name "
    "(Penfolds, Terre da Vino), not PENFOLDS or TERREDAVINO."
)

DESCRIPTION_STYLE = (
    "For description: 3-4 short sentences, about 250-350 characters. "
    "Tasting notes first (aromas, flavour, body), then one line on what makes "
    "this grape, style or region different, then one line on when to drink it "
    "or what to pair it with as an occasion or serving suggestion. "
    "Plain, friendly wording. General knowledge about the grape, style or "
    "region is fine; never invent facts about this particular wine, producer, "
    "awards or vintage. Do not list dishes in description — food_pairings is "
    "a separate field. "
    "Tone example (not this bottle): \"Elegant Cabernet Franc from McGregor, "
    "with red berries, herbal notes and fine tannins. Cab Franc is usually "
    "lighter and more herbal than Cabernet Sauvignon, so it's a good pick if "
    "big reds feel heavy. Try it with roast lamb, or slightly chilled on a "
    "warm evening.\""
)


def normalise_label_case(text: str) -> str:
    """If a field is mostly capitals, title-case it. Leave mixed case alone."""
    if not text or not isinstance(text, str):
        return text
    s = text.strip()
    letters = [c for c in s if c.isalpha()]
    if len(letters) < 3:
        return s
    if sum(c.isupper() for c in letters) / len(letters) < 0.8:
        return s
    return s.title()


def polish_extracted_fields(data: dict | None) -> dict | None:
    if not data:
        return data
    for field in ("name", "producer"):
        value = data.get(field)
        if isinstance(value, str):
            data[field] = normalise_label_case(value)
    from integrations.barcodes import accepted_barcode
    digits = accepted_barcode(data.get("barcode"))
    if digits:
        data["barcode"] = digits
    elif "barcode" in data:
        data["barcode"] = None
    return data

try:
    from PIL import Image, ImageOps
    HAS_PIL = True
except ImportError:
    HAS_PIL = False
    Image = None
    ImageOps = None

try:
    import zxingcpp
    HAS_ZXING = True
except ImportError:
    HAS_ZXING = False
    zxingcpp = None

try:
    from pyzbar.pyzbar import decode as pyzbar_decode
    HAS_PYZBAR = True
except ImportError:
    HAS_PYZBAR = False
    pyzbar_decode = None


def log_barcode_engines(log=None):
    """Log whether zxing-cpp and pyzbar imported. Call after logging is configured."""
    log = log or logger
    if HAS_ZXING:
        log.info("zxing-cpp imported successfully")
    else:
        log.info("zxing-cpp not available — barcode reading will try pyzbar")
    if HAS_PYZBAR:
        log.info("pyzbar imported successfully")
    else:
        log.info("pyzbar not available — barcode reading will try zxing-cpp")


def _zxing_formats():
    fmt = zxingcpp.BarcodeFormat
    try:
        return (fmt.EAN13, fmt.EAN8, fmt.UPCA, fmt.UPCE, fmt.ITF)
    except Exception:
        return None


def _accept_digits(raw) -> str | None:
    from integrations.barcodes import accepted_barcode
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="ignore")
    return accepted_barcode(str(raw).strip())


def _try_zxing(image) -> str | None:
    if not HAS_ZXING:
        return None
    try:
        src = image
        if image.mode not in ("RGB", "L"):
            src = image.convert("RGB")
        kwargs = {"try_rotate": True, "try_downscale": True}
        formats = _zxing_formats()
        if formats:
            kwargs["formats"] = formats
        results = zxingcpp.read_barcodes(src, **kwargs)
    except Exception as e:
        logger.warning("[PHOTO] zxing decode failed: %s", e)
        return None
    for result in results or []:
        digits = _accept_digits(getattr(result, "text", None))
        if digits:
            return digits
    return None


def _try_pyzbar(image) -> str | None:
    if not HAS_PYZBAR:
        return None
    try:
        results = pyzbar_decode(image)
    except Exception as e:
        logger.warning("[PHOTO] pyzbar decode failed: %s", e)
        return None
    for result in results or []:
        digits = _accept_digits(getattr(result, "data", None))
        if digits:
            return digits
    return None


def _barcode_retry_images(image):
    """Grayscale + autocontrast 2x, plus centre and lower-half crops."""
    gray = ImageOps.grayscale(image)
    contrast = ImageOps.autocontrast(gray)
    w, h = contrast.size
    yield contrast.resize((max(1, w * 2), max(1, h * 2)), Image.Resampling.LANCZOS)
    yield contrast.crop((w // 4, h // 4, max(w // 4 + 1, (w * 3) // 4), max(h // 4 + 1, (h * 3) // 4)))
    yield contrast.crop((0, h // 2, w, h))


def read_barcode_local(photo_bytes: bytes) -> str | None:
    """Read an EAN/UPC from photo bytes. zxing-cpp, then pyzbar, then retries."""
    started = time.monotonic()
    engine = "none"
    width = height = 0
    found = None
    try:
        if not HAS_PIL:
            logger.warning("[PHOTO] barcode decode failed: Pillow is not installed")
        else:
            image = Image.open(BytesIO(photo_bytes))
            image.load()
            width, height = image.size
            found = _try_zxing(image)
            if found:
                engine = "zxing"
            else:
                found = _try_pyzbar(image)
                if found:
                    engine = "pyzbar"
                else:
                    for variant in _barcode_retry_images(image):
                        found = _try_zxing(variant)
                        if found:
                            engine = "zxing"
                            break
                        found = _try_pyzbar(variant)
                        if found:
                            engine = "pyzbar"
                            break
    except Exception as e:
        logger.warning("[PHOTO] barcode decode failed: %s", e)
        found = None
        engine = "none"
    ms = int((time.monotonic() - started) * 1000)
    logger.info(
        "[PHOTO] barcode decode engine=%s size=%sx%s ms=%s",
        engine, width, height, ms,
    )
    return found

REFERENCE_INSTRUCTIONS = """REFERENCE FIELDS — fill each INDEPENDENTLY. You may know one and not the others; that is fine.

For each of critic_score / vivino_rating / market_price, return three values:
  <field>             — the value, or null
  <field>_confidence  — "high", "medium", or "low"
  <field>_reasoning   — one short sentence justifying the value (REQUIRED whenever the value is not null)

Confidence rubric (apply per field, independently):
  high   — you can name a specific source (e.g. "Wine Spectator 92pts for the 2019", "Vivino avg 4.2 with ~3000 ratings", "Wine-Searcher avg £45 across major UK retailers")
  medium — you don't have an exact source but have strong contextual knowledge (producer, region, vintage quality, comparable bottlings) to give an educated estimate
  low    — you cannot anchor an estimate at all; in this case set the value to null

Examples of GOOD reasoning:
  "Wine Spectator 91pts for the 2018 vintage; James Suckling 92pts"
  "Producer's flagship cuvée in Stellenbosch; comparable Syrahs from same maker fetch ~R450 retail"
  "Vivino community averages 4.1 across most vintages of this label"

Examples of BAD reasoning (do NOT use these — return null instead):
  "based on the grape variety"
  "typical for this style"
  "estimated from general wine knowledge"
  "Syrah from a warm climate usually scores around 90"

For market_price_currency: the ISO code you used for market_price (normally {currency}).

ABSOLUTE RULES:
  - Never invent specific critic names or scores you don't actually know.
  - If your reasoning would be generic (any of the BAD examples above), the value MUST be null.
  - Each field is independent: returning null for critic_score does NOT mean the others must also be null."""


def _location_phrase(country: str) -> str:
    """Render an 'in {country}' clause from an ISO 2-letter code, or empty if unknown."""
    if not country:
        return ""
    try:
        import pycountry
        c = pycountry.countries.get(alpha_2=country.upper())
        if c:
            return f" in {c.name}"
    except Exception:
        pass
    return f" in {country}"


def build_label_prompt(target_currency: str = "USD", target_country: str = "",
                       hint: str = "") -> str:
    location = _location_phrase(target_country)
    extra = f"\n{hint}\n" if hint else ""
    return f"""You are a sommelier and wine label expert. Analyse this wine bottle label photo and extract as much detail as possible.
{extra}

Return a JSON object with these fields (use null for anything you can't determine):

{{
  "name": "Cuvée / wine name in title case (required)",
  "producer": "Winery / producer / domaine in title case",
  "vintage": 2020,
  "wine_type": "RE/WH/RO/SP/DE/FO/OR",
  "category": "DR/SD/MS/SW",
  "country": "Two-letter ISO country code (e.g. CH, FR, IT, ZA, AR, US)",
  "region": "Wine region (e.g. Bordeaux, Stellenbosch, Valais, Mendoza)",
  "appellation": "Official appellation if known (e.g. AOC Margaux, DOC Barolo, WO Stellenbosch)",
  "grape_variety": "Primary grape variety (e.g. Merlot, Chardonnay, Pinot Noir)",
  "vineyard": "Vineyard / estate name if different from producer",
  "abv": 13.5,
  "size": 0.75,
  "drink_by": "YYYY-MM-DD or null — estimated peak drinking window end date based on wine style",
  "food_pairings": ["Grilled lamb", "Hard cheese", "Dark chocolate"],
  "attributes": ["Old vine", "Organic", "Barrel-aged", "Single vineyard"],
  "description": "Tasting notes, then what makes the grape/style/region different, then when to drink or pair. 3-4 short sentences, 250-350 characters.",
  "critic_score": null,
  "critic_score_confidence": "low",
  "critic_score_reasoning": null,
  "vivino_rating": null,
  "vivino_rating_confidence": "low",
  "vivino_rating_reasoning": null,
  "market_price": null,
  "market_price_currency": "{target_currency}",
  "market_price_confidence": "low",
  "market_price_reasoning": null,
  "list_price": null,
  "barcode": "EAN/UPC digits printed on the label, or null"
}}

Wine type codes: RE=Red, WH=White, RO=Rose, SP=Sparkling, DE=Dessert, FO=Fortified, OR=Orange.
Category codes: DR=Dry, SD=Semi-Dry, MS=Medium Sweet, SW=Sweet. Most wines are DR unless stated otherwise.

For list_price: ONLY a number printed on a shelf sticker, neck tag or price gun label actually visible in the photo. If you cannot see a printed price, this MUST be null. Do not copy market_price into list_price. Do not invent a shop price.
For barcode: the EAN-8/EAN-13/UPC digits printed under the bars, digits only, or null if you cannot read them. Never guess a barcode.

{DESCRIPTION_STYLE}
For food_pairings: suggest 2-4 food pairings based on your wine knowledge. Do not repeat that list in description.
For attributes: list notable wine attributes visible on the label or inferable from the wine style (e.g. organic, biodynamic, old vine, reserve, barrel-aged, single vineyard, natural, unfiltered).
For drink_by: estimate based on wine type, vintage, grape, and region. Simple whites/roses: 2-3 years. Quality reds: 5-15 years. Fine wines: 10-30 years.
For size: bottle size in litres (standard=0.75, magnum=1.5, half=0.375).
{NAME_STYLE}
{REFERENCE_INSTRUCTIONS.format(currency=target_currency, location=location)}

Return ONLY the JSON object, no markdown, no explanation."""


def build_triage_prompt(target_currency: str = "USD", target_country: str = "") -> str:
    location = _location_phrase(target_country)
    return f"""Look at this photo and determine what it shows. Respond with a JSON object:

1. If it shows a BARCODE (black and white bars with numbers), return:
   {{"type": "barcode", "barcode": "the numeric EAN/UPC digits"}}

2. If it shows a WINE LABEL or wine bottle, return a full analysis:
   {{"type": "label", "name": "Cuvée in title case", "producer": "Winery in title case", "vintage": 2020, "wine_type": "RE/WH/RO/SP/DE/FO/OR", "category": "DR/SD/MS/SW", "country": "Two-letter ISO code", "region": "Wine region", "appellation": "Official appellation", "grape_variety": "Primary grape", "vineyard": "Estate/vineyard name", "abv": 13.5, "size": 0.75, "drink_by": "YYYY-MM-DD or null", "food_pairings": ["Food 1", "Food 2"], "attributes": ["Attribute 1"], "description": "Tasting notes, then what makes the grape/style/region different, then when to drink or pair. 3-4 short sentences.", "critic_score": null, "critic_score_confidence": "low", "critic_score_reasoning": null, "vivino_rating": null, "vivino_rating_confidence": "low", "vivino_rating_reasoning": null, "market_price": null, "market_price_currency": "{target_currency}", "market_price_confidence": "low", "market_price_reasoning": null, "list_price": null, "barcode": "EAN/UPC digits or null"}}
   {NAME_STYLE}

   Wine type codes: RE=Red, WH=White, RO=Rose, SP=Sparkling, DE=Dessert, FO=Fortified, OR=Orange.
   Category: DR=Dry, SD=Semi-Dry, MS=Medium Sweet, SW=Sweet.
   {DESCRIPTION_STYLE}
   For food_pairings: 2-4 suggestions (do not repeat them in description). For attributes: notable traits (organic, old vine, reserve, barrel-aged, etc). For drink_by: estimate peak drinking date. For size: litres (0.75 standard).
   For list_price: ONLY a number printed on a shelf sticker or price tag visible in the photo. Null if you cannot see one. Never copy market_price into list_price.
   For barcode: EAN/UPC digits printed on the label, or null. Never guess.
   {REFERENCE_INSTRUCTIONS.format(currency=target_currency, location=location)}
   Use null for fields you can't determine.

3. If it shows MORE THAN ONE WINE — a restaurant list, a shop shelf, a printed
   menu, or several bottles/labels photographed together — return:
   {{"type": "winelist"}}
   Do not try to read the wines here; a separate call handles that. This
   is the multi-wine path, not "it must be a priced wine list".

4. If it's NONE of these, return:
   {{"type": "other"}}

Return ONLY the JSON object, no markdown, no explanation."""


def build_winelist_prompt(target_currency: str = "USD",
                          target_country: str = "") -> str:
    """Transcribe wines visible in a multi-wine photo. Do not recommend.

    Covers restaurant lists, shop shelves, and several labels in one shot.
    Identification is legible-only: a field that is not printed or not
    readable must be null. Never infer grape, cuvée or vintage from the
    producer (or from what that producer is "known for"). Taste belongs in
    a later text-only call, not here.

    Those scenes differ on price: only a menu or a shelf tag has an offered
    price. Inventing a "list price" for unlabeled bottles is the failure
    mode the price rules prevent.

    Deliberately no per-wine web search: twenty wines with a live lookup each
    would take minutes, and this gets used while standing in a shop or holding
    a menu. Model knowledge may fill note/detail and ballpark retail only
    after the wine is actually identified from visible text.
    """
    location = _location_phrase(target_country)
    return f"""You are reading wines from a photo. Transcribe. Do not recommend.
Do not use anyone's taste, cellar, or drinking history. There is none here.

First classify the SCENE — this is required:
  "menu"    — a restaurant wine list, printed menu, or screenshot of a list
              to order from
  "shelf"   — a shop shelf / fridge where bottles sit with price tags
  "bottles" — several bottle labels photographed together, with no menu and
              no price tags (a table, a tasting lineup, supermarket labels
              without readable prices). This is NOT a wine list.

For each bottle, row or tag you can see, first transcribe ONLY the words
that are actually visible (producer, cuvée/name, grape, vintage, wine type,
region, price). Then fill the fields from that transcription.

ABSOLUTE RULES — identification:
  - If a field is not printed, or you cannot read it, it MUST be null.
  - Never infer grape, cuvée/name, vintage or region from the producer
    alone, from a typical bottling, or from what that producer is known
    for. A producer who makes Chenin Blanc must not become a Cabernet
    just because Cabernet is common.
  - Never invent a cuvée to complete a producer. Partial is a producer
    (or fragment) without a grape, cuvée or appellation to identify it.
  - A wine is readable when producer plus a printed grape, cuvée or
    appellation identifies it, or when a distinctive printed name does.
    A missing vintage alone never makes a wine partial.
  - name is the cuvée as printed. When there is no cuvée, use the printed
    grape or appellation as the name. Producer alone is not a name.
  - vintage is null unless the year (or NV) is visible. Do not guess a year.
  - grape is the grape printed on the label/tag/menu, else null.
  - wine_type may be inferred from a printed grape (Chenin Blanc → WH,
    Shiraz → RE) or from a clearly visible wine colour. Otherwise null.
  - visible_text is required on every wine: every word you can actually
    read from that bottle/row/tag. Use "" only when nothing can be read.
    Never omit the field.

legibility (required):
  "readable"   — producer + printed grape/cuvée/appellation, or a distinctive printed name
  "partial"    — some text is visible (often just the producer); not enough to identify
  "unreadable" — a bottle/row is there but no identifying text can be read
confidence: 0.0–1.0 how sure you are of the visible text (not of a guess).

note: 15–20 words, only when readable. General comments from the printed
grape or region are fine. Never invent unprinted facts (scores, awards,
barrel age, a vineyard that is not on the label).
detail: two sentences, only when readable, same rule. Otherwise both null.
retail_price: only when the wine is identified (readable). Partial and
unreadable must have retail_price null.

Prices:
  list_price   — ONLY a number actually printed in the photo next to that
                 wine (menu price or shelf tag), exactly as printed — do not
                 convert it. If you cannot see a price in the photo, this
                 MUST be null. Do not estimate a restaurant markup. Do not
                 invent a list price for unlabeled bottles. Scene "bottles"
                 always has list_price null.
  currency     — ISO code of the prices printed in the photo (a Dutch menu
                 in euros is "EUR" even if the user's currency differs). If
                 no prices are visible, use "{target_currency}".
  retail_price — your ballpark typical shop price in {target_currency}{location},
                 or null if you cannot estimate. This may be estimated from
                 knowledge; list_price may not.

Return ONLY this JSON, no markdown:
{{
  "type": "winelist",
  "scene": "bottles",
  "wines": [
    {{
      "visible_text": "every readable word; empty if none",
      "legibility": "readable",
      "confidence": 0.8,
      "name": null,
      "producer": null,
      "grape": null,
      "vintage": null,
      "wine_type": "RE/WH/RO/SP/DE/FO/OR or null",
      "region": null,
      "note": "15-20 word note or null",
      "detail": "two sentences or null",
      "list_price": null,
      "retail_price": null,
      "already_owned": false
    }}
  ],
  "unreadable_count": 0,
  "currency": "{target_currency}",
  "retail_currency": "{target_currency}"
}}

If the photo is too blurred or cropped to read any wine, return
{{"type": "winelist", "scene": "bottles", "wines": [], "unreadable_count": 0}}."""


def build_winelist_recommend_prompt(wines: list, cellar_summary: str = "") -> str:
    """Pick from wines that were already identified. Taste belongs here only."""
    cellar = cellar_summary or "(their cellar is empty — no preferences to go on yet)"
    lines = []
    for item in wines:
        if isinstance(item, tuple) and len(item) == 2:
            idx, w = item
        else:
            idx, w = item.get("index"), item
        lines.append(_winelist_wine_line(idx, w))
    listed = "\n".join(lines) or "(none)"
    return f"""You are a sommelier. These wines were already read from a photo.
Only pick from this list. Do not add wines. Do not rename them. Do not
guess a grape or cuvée that is not listed.

Taste profile:
{cellar}

Wines (index as listed):
{listed}

Recommend ONE they would most enjoy. why is one sentence that refers to
their taste. alternates are up to three other indices from this list.

Return ONLY this JSON, no markdown:
{{"recommendation": {{"index": 0, "name": "exact name from the list", "why": "One sentence"}}, "alternates": [1, 2]}}"""


def build_winelist_pick_why_prompt(wine: dict, cellar_summary: str = "") -> str:
    """Rewrite the pick reason after a correction. The wine is already chosen."""
    cellar = cellar_summary or "(their cellar is empty — no preferences to go on yet)"
    line = _winelist_wine_line(0, wine)
    return f"""You are a sommelier. The pick is this wine (already chosen):
{line}

Taste profile:
{cellar}

Write one sentence saying why they might enjoy it, referring to their
taste. Do not invent facts that are not listed. Do not pick a different wine.

Return ONLY this JSON, no markdown:
{{"why": "One sentence"}}"""


def _winelist_wine_line(idx, wine: dict) -> str:
    wine = wine or {}
    bits = [
        (wine.get("name") or "").strip() or "(unnamed)",
        (wine.get("producer") or "").strip(),
        (wine.get("grape") or wine.get("grape_variety") or "").strip(),
        str(wine.get("vintage") or "").strip(),
        (wine.get("wine_type") or "").strip(),
        (wine.get("region") or "").strip(),
    ]
    body = " · ".join(b for b in bits if b)
    note = (wine.get("note") or "").strip()
    if note:
        body = f"{body} — {note}"
    return f"[{idx}] {body}"


def _blank_to_none(value):
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _fold_visible(text) -> str:
    """Case, accents and punctuation folded so 'Chénin-Blanc' matches CHENIN BLANC."""
    s = unicodedata.normalize("NFKD", str(text or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.casefold()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _winelist_text(value) -> str:
    """Coerce one model field to a string. A grape list is joined; a numeric name stringifies."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, list):
        return ", ".join(part for part in (_winelist_text(v) for v in value) if part)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        s = value.strip()
        return "" if s.lower() in ("null", "none", "unknown", "n/a") else s
    return str(value).strip()


# Whole-word grapes. "blanc" after a red grape (Grenache Blanc, Cabernet Blanc)
# is white. Muscat is either colour. A red+white mix is a blend.
_KIND_WHITE = "white"
_KIND_RED = "red"
_KIND_ROSE = "rose"
_KIND_SPARKLING = "sparkling"
_KIND_BLEND = "blend"
_KIND_EITHER = "either"

_WHITE_GRAPE_WORDS = {
    "chenin", "chardonnay", "riesling", "viognier", "semillon",
    "albarino", "verdelho", "chasselas", "colombard", "marsanne",
    "roussanne", "picpoul", "trebbiano", "vermentino", "gewurztraminer",
}
_RED_GRAPE_WORDS = {
    "merlot", "syrah", "shiraz", "malbec", "pinotage", "sangiovese",
    "tempranillo", "nebbiolo", "zinfandel", "mourvedre", "carignan",
    "cinsault", "cinsaut", "tannat", "touriga", "grenache", "garnacha",
}
_WHITE_GRAPE_PAIRS = {
    ("pinot", "grigio"), ("pinot", "gris"), ("pinot", "blanc"),
    ("sauvignon", "blanc"), ("chenin", "blanc"), ("grenache", "blanc"),
    ("cabernet", "blanc"), ("muscat", "blanc"), ("ugni", "blanc"),
    ("gruner", "veltliner"),
}
_RED_GRAPE_PAIRS = {
    ("pinot", "noir"), ("cabernet", "sauvignon"), ("cabernet", "franc"),
    ("petit", "verdot"),
}
_EITHER_GRAPE_WORDS = {"muscat", "moscato", "moscatel"}
_WHITE_SUFFIXES = {"blanc", "blanco", "bianco", "blanca"}

# Bare heads only count when a neighbouring word is not a conflicting
# qualifier (cabernet franc is not Cabernet Sauvignon; pinot grigio is
# not Pinot Noir). Unambiguous aliases (cab sauv, sb, pinot noir) skip this.
_HEAD_CONFLICTS = {
    "cabernet": {"franc", "blanc"},
    "cab": {"franc", "blanc"},
    "pinot": {"gris", "grigio", "blanc", "meunier"},
    "sauvignon": {"cabernet"},
    "grenache": {"blanc", "blanco"},
    "garnacha": {"blanc", "blanca", "blanco"},
}

_NAME_STOP = {
    "the", "and", "of", "wine", "wines", "estate", "cellar", "cellars",
    "domaine", "chateau", "vintage", "nv", "de", "du", "le", "la", "les",
    "di", "del", "das", "der",
}

_VOCAB_SYNONYMS = {
    "syrah": ("shiraz",),
    "shiraz": ("syrah",),
    "grenache": ("garnacha",),
    "garnacha": ("grenache",),
    "mourvedre": ("monastrell", "mataro"),
    "monastrell": ("mourvedre", "mataro"),
    "mataro": ("mourvedre", "monastrell"),
    "zinfandel": ("primitivo",),
    "primitivo": ("zinfandel",),
    "cinsault": ("cinsaut",),
    "cinsaut": ("cinsault",),
    "muscat": ("moscato", "moscatel"),
    "pinot gris": ("pinot grigio",),
    "pinot grigio": ("pinot gris",),
    "grenache blanc": ("garnacha blanca",),
    "cabernet sauvignon": ("cab sauv", "cab sav", "cabernet", "cab"),
    "sauvignon blanc": ("sauv blanc", "sb", "s b", "sauvignon"),
    "cabernet franc": ("cab franc",),
    "chardonnay": ("chard",),
    "chenin blanc": ("chenin",),
    "pinot noir": ("pinot",),
    "colombard": ("colombar",),
    "cap classique": ("methode cap classique", "mcc"),
    "smv": (
        "shiraz mourvedre viognier", "syrah mourvedre viognier",
    ),
    "gsm": (
        "grenache syrah mourvedre", "grenache shiraz mourvedre",
    ),
}


def _build_grape_style_vocab():
    """One vocabulary: colour-list grapes, styles, blends, abbreviations."""
    vocab = {}
    kinds = {}

    def add(canon, kind, *aliases):
        key = _fold_visible(canon)
        if not key:
            return
        bucket = vocab.setdefault(key, set())
        bucket.add(key)
        kinds.setdefault(key, kind)
        for alias in aliases:
            folded = _fold_visible(alias)
            if folded:
                bucket.add(folded)

    for word in _WHITE_GRAPE_WORDS:
        add(word, _KIND_WHITE)
    for word in _RED_GRAPE_WORDS:
        add(word, _KIND_RED)
    for word in _EITHER_GRAPE_WORDS:
        add(word, _KIND_EITHER)
    for pair in _WHITE_GRAPE_PAIRS:
        add(" ".join(pair), _KIND_WHITE)
    for pair in _RED_GRAPE_PAIRS:
        add(" ".join(pair), _KIND_RED)
    add("rose", _KIND_ROSE, "blush")
    add("sparkling", _KIND_SPARKLING)
    add("brut", _KIND_SPARKLING)
    add("champagne", _KIND_SPARKLING)
    add("cremant", _KIND_SPARKLING)
    add("cap classique", _KIND_SPARKLING, "methode cap classique", "mcc")
    add(
        "methode traditionnelle", _KIND_SPARKLING,
        "traditional method",
    )
    add("smv", _KIND_BLEND)
    add("gsm", _KIND_BLEND)
    add("bordeaux blend", _KIND_BLEND, "bordeaux")
    for canon, aliases in _VOCAB_SYNONYMS.items():
        key = _fold_visible(canon)
        if key not in vocab:
            add(canon, kinds.get(key, _KIND_EITHER), *aliases)
            continue
        vocab[key].update(_fold_visible(a) for a in aliases if a)
    phrase_to_canon = {}
    for canon, aliases in vocab.items():
        phrase_to_canon[canon] = canon
        for alias in aliases:
            prev = phrase_to_canon.get(alias)
            if prev is None or len(canon.split()) >= len(prev.split()):
                phrase_to_canon[alias] = canon
    return vocab, kinds, phrase_to_canon


_GRAPE_STYLE_VOCAB, _VOCAB_KIND, _PHRASE_TO_CANON = _build_grape_style_vocab()
_MAX_PHRASE_TOKENS = max(
    (len(phrase.split()) for phrase in _PHRASE_TO_CANON),
    default=1,
)


def grape_style_vocabulary() -> tuple[str, ...]:
    """Canonical grape/style phrases (folded) the support checker knows."""
    return tuple(sorted(_GRAPE_STYLE_VOCAB))


def _phrase_spans(tokens: list[str]) -> list[tuple[int, int, str]]:
    """Longest-first grape/style spans in a token list.

    Span length is capped at the longest vocabulary phrase so this is
    linear in the token count.
    """
    used = [False] * len(tokens)
    found = []
    max_n = min(len(tokens), _MAX_PHRASE_TOKENS)
    for n in range(max_n, 0, -1):
        for i in range(0, len(tokens) - n + 1):
            if any(used[i:i + n]):
                continue
            cand = " ".join(tokens[i:i + n])
            canon = _PHRASE_TO_CANON.get(cand)
            if canon is None:
                continue
            used[i:i + n] = [True] * n
            found.append((i, i + n, canon))
    return found


def _alias_unconflicted(alias: str, vis: str) -> bool:
    """False when an ambiguous head sits next to a conflicting qualifier."""
    padded = f" {vis} "
    if f" {alias} " not in padded:
        return False
    conflicts = _HEAD_CONFLICTS.get(alias)
    if not conflicts:
        return True
    tokens = vis.split()
    for i, tok in enumerate(tokens):
        if tok != alias:
            continue
        prev = tokens[i - 1] if i else ""
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if prev not in conflicts and nxt not in conflicts:
            return True
    return False


def _covering_canons(folded: str) -> set[str]:
    """Canons that this phrase is, or blend abbreviations that expand to it."""
    canons = set()
    mapped = _PHRASE_TO_CANON.get(folded)
    if mapped:
        canons.add(mapped)
    if folded in _GRAPE_STYLE_VOCAB:
        canons.add(folded)
    padded = f" {folded} "
    for canon, aliases in _GRAPE_STYLE_VOCAB.items():
        if _VOCAB_KIND.get(canon) != _KIND_BLEND:
            continue
        if any(padded in f" {alias} " for alias in aliases):
            canons.add(canon)
    return canons


def _phrase_supported(phrase: str, visible: str) -> bool:
    """Literal whole-phrase match wins; otherwise a vocab alias may match.

    Ambiguous heads (cabernet, pinot, grenache, …) still need a neighbour
    that is not a conflicting qualifier, so Grenache Blanc is not Grenache.
    """
    folded = _fold_visible(phrase)
    vis = _fold_visible(visible)
    if not folded or not vis:
        return False
    if _alias_unconflicted(folded, vis):
        return True
    for canon in _covering_canons(folded):
        for alias in _GRAPE_STYLE_VOCAB.get(canon, ()):
            if alias == folded:
                continue
            if _alias_unconflicted(alias, vis):
                return True
    return False


def _wine_colour_from_text(*parts: str) -> str | None:
    """'white', 'red', 'blend' or None (unknown / either, e.g. Muscat).

    Whole phrases from the shared vocabulary, longest first, so Cabernet
    Blanc is not Cabernet. A grape followed by blanc/blanco/bianco/blanca
    is white (Shiraz Blanc, Grenache Blanco). A red+white mix is a blend.
    Muscat on its own is either colour — red Muscat is valid.
    """
    tokens = _fold_visible(" ".join(p or "" for p in parts)).split()
    if not tokens:
        return None
    white = False
    red = False
    either = False
    for _start, end, canon in _phrase_spans(tokens):
        suffix = tokens[end] if end < len(tokens) else ""
        if suffix in _WHITE_SUFFIXES:
            white = True
            continue
        kind = _VOCAB_KIND.get(canon)
        if kind == _KIND_WHITE:
            white = True
        elif kind == _KIND_RED:
            red = True
        elif kind == _KIND_BLEND:
            white = True
            red = True
        elif kind == _KIND_EITHER:
            either = True
    if white and red:
        return "blend"
    if white:
        return "white"
    if red:
        return "red"
    if either:
        return None
    return None


def _tokens_without_producer_spans(
    tokens: list[str], producer: str,
) -> list[str]:
    """Drop each contiguous producer span, not every matching word."""
    prod = _fold_visible(producer).split()
    if not prod:
        return tokens
    n = len(prod)
    out = []
    i = 0
    while i < len(tokens):
        if tokens[i:i + n] == prod:
            i += n
            continue
        out.append(tokens[i])
        i += 1
    return out


def _style_type_from_text(*parts: str, producer: str = "") -> str | None:
    """RO from rose/blush; SP from MCC / Cap Classique / Brut / Champagne.

    Marker spans that belong to the producer (Champagne Hills, Sun Rose)
    are ignored; the same word elsewhere in the name still counts.
    """
    tokens = _tokens_without_producer_spans(
        _fold_visible(" ".join(p or "" for p in parts)).split(),
        producer,
    )
    if not tokens:
        return None
    rose = False
    for _start, _end, canon in _phrase_spans(tokens):
        kind = _VOCAB_KIND.get(canon)
        if kind == _KIND_SPARKLING:
            return "SP"
        if kind == _KIND_ROSE:
            rose = True
    if rose:
        return "RO"
    return None


def wine_fields_consistent(entry: dict | None) -> bool:
    """False when a purely white grape is typed as red (or the reverse).

    Missing grape or type is allowed. Blends, Muscat, and rosé / sparkling /
    dessert / fortified / orange may use either colour.
    """
    entry = entry or {}
    wt = (entry.get("wine_type") or "").strip().upper()
    if wt not in {"RE", "WH"}:
        return True
    colour = _wine_colour_from_text(
        _winelist_text(entry.get("grape") or entry.get("grape_variety") or ""),
        _winelist_text(entry.get("name") or ""),
    )
    if colour == "white" and wt == "RE":
        return False
    if colour == "red" and wt == "WH":
        return False
    return True


def reconcile_wine_type(entry: dict | None) -> dict:
    """Correct or clear wine_type when it conflicts with the grape. Never reject."""
    entry = entry or {}
    wt = (entry.get("wine_type") or "").strip().upper()
    name = _winelist_text(entry.get("name") or "")
    producer = _winelist_text(entry.get("producer") or "")
    if wt == "RE" and _style_type_from_text(name, producer=producer) == "RO":
        entry["wine_type"] = "RO"
        wt = "RO"
    if wine_fields_consistent(entry):
        return entry
    colour = _wine_colour_from_text(
        _winelist_text(entry.get("grape") or entry.get("grape_variety") or ""),
        name,
    )
    if colour == "white" and wt == "RE":
        entry["wine_type"] = "WH"
    elif colour == "red" and wt == "WH":
        entry["wine_type"] = "RE"
    else:
        entry["wine_type"] = None
    return entry


def _grape_supported(grape: str, visible: str) -> bool:
    """True when the grape or style is printed, or a vocab alias of it is."""
    return _phrase_supported(grape, visible)


def _name_identifying_words(name: str) -> list[str]:
    """Cuvée / producer-style words — not grape, style, or generic filler."""
    tokens = _fold_visible(name).split()
    covered = set()
    for start, end, _canon in _phrase_spans(tokens):
        covered.update(range(start, end))
    return [
        word for i, word in enumerate(tokens)
        if i not in covered
        and word not in _NAME_STOP
        and len(word) > 2
        and not word.isdigit()
    ]


def _kept_original_token(raw: str, remain: list[str]) -> str:
    """Keep original capitals/accents for the folded words in `remain`."""
    if remain == _fold_visible(raw).split():
        return raw.strip("-/")
    kept = []
    sep = ""
    remain_i = 0
    for seg in re.findall(r"[^\W_]+|\W+", raw):
        folded = _fold_visible(seg)
        if not folded:
            if kept:
                sep += seg
            continue
        if remain_i < len(remain) and folded == remain[remain_i]:
            if kept:
                kept.append(sep)
            kept.append(seg)
            remain_i += 1
            sep = ""
        else:
            sep = ""
    return "".join(kept).strip("-/")


def _rebuild_name_without(name: str, drop: set[int]) -> str:
    """Rebuild `name` skipping folded-token indexes in `drop`. Tidies - and /."""
    fold_i = 0
    kept = []
    for raw in re.findall(r"\S+", name):
        folded_words = _fold_visible(raw).split()
        if not folded_words:
            continue
        remain = [
            word for j, word in enumerate(folded_words)
            if (fold_i + j) not in drop
        ]
        fold_i += len(folded_words)
        if not remain:
            continue
        cleaned = _kept_original_token(raw, remain)
        if cleaned:
            kept.append(cleaned)
    text = re.sub(r"[\s\-/]+", " ", " ".join(kept))
    return text.strip(" -/")


def _strip_unsupported_grape_from_name(name: str, visible: str) -> str:
    """Drop unsupported grape/style spans from the display name, by token."""
    tokens = _fold_visible(name).split()
    drop = set()
    for start, end, _canon in _phrase_spans(tokens):
        phrase = " ".join(tokens[start:end])
        if not _phrase_supported(phrase, visible):
            drop.update(range(start, end))
    if not drop:
        return name
    return _rebuild_name_without(name, drop)


def _name_only_repeats_producer(name: str, producer: str) -> bool:
    name_words = [
        word for word in _fold_visible(name).split()
        if word not in _NAME_STOP and not word.isdigit() and len(word) > 1
    ]
    if not name_words or not producer:
        return False
    prod = set(_fold_visible(producer).split())
    return all(word in prod for word in name_words)


def _name_words_supported(name: str, visible: str) -> bool:
    """True when identifying words and grape/style spans are supported.

    A word counts as supported if it appears literally in visible_text
    (case, accents and punctuation folded) or belongs to a vocabulary
    phrase whose alias is printed. Invented cuvée words (Sunfall) still
    must appear literally. Literal presence always wins, so a printed
    grape is never downgraded just because a list omitted it.
    """
    if not name:
        return True
    if not visible:
        return False
    identifying = _name_identifying_words(name)
    vis = f" {_fold_visible(visible)} "
    if any(f" {word} " not in vis for word in identifying):
        return False
    tokens = _fold_visible(name).split()
    spans = _phrase_spans(tokens)
    for start, end, _canon in spans:
        if not _phrase_supported(" ".join(tokens[start:end]), visible):
            return False
    if identifying or spans:
        return True
    # Generic / very short / digit-only names identify the wine only when
    # those words are actually printed (Estate, Wine, CX, 2021).
    return bool(tokens) and all(f" {word} " in vis for word in tokens)


def _year_in_visible(year, visible: str) -> bool:
    if year is None or not visible:
        return False
    return str(int(year)) in _fold_visible(visible)


def readable_winelist_entries(data: dict) -> list[tuple[int, dict]]:
    """(index, wine) pairs that are identified enough to recommend from."""
    out = []
    for i, wine in enumerate(data.get("wines") or []):
        if not isinstance(wine, dict):
            continue
        if (wine.get("legibility") or "").lower() != "readable":
            continue
        if not (wine.get("name") or "").strip():
            continue
        out.append((i, wine))
    return out


def _coerce_vintage(value):
    if isinstance(value, str) and value.strip().upper() == "NV":
        return None
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _infer_legibility(name: str, producer: str, grape: str, appellation: str) -> str:
    identifying = bool(name or grape or appellation)
    distinctive = bool(name) and _fold_visible(name) not in {
        "red", "white", "wine", "rose", "rose wine", "red wine", "white wine",
    }
    if producer and identifying:
        return "readable"
    if distinctive:
        return "readable"
    if producer or name:
        return "partial"
    return "unreadable"


def _clear_unsupported_details(wine: dict, visible: str) -> None:
    """On a partial row, drop grape/vintage/type/region the transcription cannot support."""
    grape = wine.get("grape")
    if grape and not _grape_supported(grape, visible):
        wine["grape"] = None
    vintage = wine.get("vintage")
    if vintage is not None and not _year_in_visible(vintage, visible):
        wine["vintage"] = None
    region = wine.get("region")
    if region and _fold_visible(region) not in f" {_fold_visible(visible)} ":
        wine["region"] = None
    if not wine_fields_consistent(wine):
        wine["wine_type"] = None


def normalize_winelist_read(data: dict | None) -> dict:
    """Clamp a vision list-read to visible fields. Drops a sneaked-in pick.

    Enforces no-invention against visible_text: a vintage year or grape that
    is not in the transcription is nulled; grape words in the name must
    also be supported (aliases/abbreviations count; a conflicting printed
    grape fails). Identifying (non-grape) name words must appear.
    Unsupported grape words are stripped from the displayed name so the
    user never sees an unprinted grape. Confidence below
    WINELIST_READABLE_CONFIDENCE only downgrades when visible_text does
    not strongly support the name. Missing visible_text is conservative:
    readable only with producer + name and confidence at least
    WINELIST_MISSING_VISIBLE_CONFIDENCE, and a warning is logged. Missing
    legibility is inferred from what is actually filled, never assumed
    readable. A missing vintage never forces partial. A top-level JSON
    array is treated as the wines list.
    """
    if isinstance(data, list):
        data = {"type": "winelist", "wines": data}
    elif not isinstance(data, dict):
        data = {}
    else:
        data = dict(data)
    wines = []
    unread_in_list = 0
    for raw in data.get("wines") or []:
        if not isinstance(raw, dict):
            continue
        wine = dict(raw)
        name_from_model = _winelist_text(wine.get("name"))
        producer = _winelist_text(wine.get("producer"))
        grape_source = _winelist_text(
            wine.get("grape") or wine.get("grape_variety"),
        )
        grape = _blank_to_none(grape_source)
        appellation = _blank_to_none(_winelist_text(
            wine.get("appellation") or wine.get("appellation_name"),
        ))
        name = name_from_model
        filled_name_from_grape = False
        # No cuvée: the printed grape or appellation is the name.
        if not name and (grape or appellation):
            name = grape or appellation
            filled_name_from_grape = bool(grape) and name == grape
        wine["name"] = name
        wine["producer"] = producer
        wine["grape"] = grape
        wine["region"] = _blank_to_none(_winelist_text(wine.get("region")))
        wine["country"] = _blank_to_none(_winelist_text(wine.get("country")))
        omitted_visible = (
            "visible_text" not in raw or raw.get("visible_text") is None
        )
        wine["visible_text"] = _winelist_text(wine.get("visible_text")) or None
        wt = _winelist_text(wine.get("wine_type")).upper()
        wine["wine_type"] = wt if wt in VALID_WINE_TYPES else None
        wine["vintage"] = _coerce_vintage(wine.get("vintage"))
        visible = wine.get("visible_text") or ""
        if omitted_visible:
            logger.warning(
                "winelist row omitted visible_text name=%r producer=%r",
                name, producer,
            )
        stated_type = wine["wine_type"]
        if visible:
            if wine["vintage"] is not None and not _year_in_visible(
                wine["vintage"], visible,
            ):
                wine["vintage"] = None
            if grape and not _grape_supported(grape, visible):
                wine["grape"] = grape = None
                if filled_name_from_grape:
                    name = appellation or ""
                    wine["name"] = name
            cleaned = _strip_unsupported_grape_from_name(name, visible)
            if cleaned != name:
                leftover_ok = (
                    bool(_name_identifying_words(cleaned))
                    or bool(_phrase_spans(_fold_visible(cleaned).split()))
                )
                if not leftover_ok or _name_only_repeats_producer(
                    cleaned, producer,
                ):
                    cleaned = ""
                name = cleaned
                wine["name"] = name
        if not stated_type:
            style = _style_type_from_text(
                name, grape or "", visible, producer=producer,
            )
            if style:
                wine["wine_type"] = style
            else:
                colour = _wine_colour_from_text(grape or "", name, visible)
                if colour == "white":
                    wine["wine_type"] = "WH"
                elif colour == "red":
                    wine["wine_type"] = "RE"
        elif stated_type == "RE":
            if _style_type_from_text(name, producer=producer) == "RO":
                wine["wine_type"] = "RO"
        inferred = _infer_legibility(
            name, producer, grape or "", appellation or "",
        )
        declared = (wine.get("legibility") or "").strip().lower()
        if declared not in WINELIST_LEGIBILITIES:
            # Missing legibility is not readable; infer from content.
            leg = inferred
        elif declared == "readable" and inferred != "readable":
            leg = inferred
        elif declared == "partial" and inferred == "readable":
            # Model abstained on a plainly identifiable row.
            leg = "readable"
        elif declared == "unreadable" and inferred == "readable":
            leg = "readable"
        else:
            leg = declared
        try:
            conf = float(wine.get("confidence"))
            wine["confidence"] = max(0.0, min(1.0, conf))
        except (TypeError, ValueError):
            wine["confidence"] = None
        name_supported = bool(visible) and _name_words_supported(name, visible)
        if not visible:
            # No transcription: only a high-confidence producer+name pair
            # stays readable. We cannot check invention without visible_text.
            high = (
                bool(producer and name)
                and wine["confidence"] is not None
                and wine["confidence"] >= WINELIST_MISSING_VISIBLE_CONFIDENCE
            )
            if leg == "readable" and not high:
                leg = "partial" if (producer or name) else "unreadable"
        elif leg == "readable" and name and not name_supported:
            leg = "partial" if producer else "unreadable"
        elif (
            leg == "readable"
            and not name_supported
            and wine["confidence"] is not None
            and wine["confidence"] < WINELIST_READABLE_CONFIDENCE
        ):
            leg = "partial" if (producer or name) else "unreadable"
        if not name and not producer:
            leg = "unreadable"
        wine["legibility"] = leg
        if leg != "readable":
            wine["note"] = None
            wine["detail"] = None
            wine["retail_price"] = None
            _clear_unsupported_details(wine, visible)
        if leg == "unreadable":
            unread_in_list += 1
        wines.append(wine)
    reported = data.get("unreadable_count")
    try:
        reported = int(reported)
    except (TypeError, ValueError):
        reported = 0
    data["wines"] = wines
    data["unreadable_count"] = max(unread_in_list, reported)
    # Identification must not carry a taste-shaped pick.
    data["recommendation"] = None
    data["alternates"] = []
    return data


def _normalize_winelist_pick(rec) -> dict | None:
    """Keep a well-shaped pick; drop just the recommendation if a field is junk.

    A malformed field must not fail the whole list read. grape-as-list and
    a numeric name are coerced; non-list alternates or a non-string reason
    drop the pick only.
    """
    if not isinstance(rec, dict):
        return None
    alts = rec.get("alternates")
    if alts is None:
        alts = []
    if not isinstance(alts, list):
        logger.warning("winelist pick dropped: alternates is not a list")
        return None
    pick = rec.get("recommendation") if isinstance(rec.get("recommendation"), dict) else rec
    if not isinstance(pick, dict):
        return None
    why = pick.get("why")
    if why is not None and not isinstance(why, str):
        logger.warning("winelist pick dropped: why is not a string")
        return None
    name = pick.get("name")
    if name is not None and not isinstance(name, str):
        name = _winelist_text(name)
    idx = pick.get("index")
    if isinstance(idx, str) and idx.strip().lstrip("-").isdigit():
        idx = int(idx.strip())
    if idx is not None and not isinstance(idx, int):
        idx = None
    clean_alts = []
    for item in alts:
        if isinstance(item, int):
            clean_alts.append(item)
        elif isinstance(item, dict):
            clean_alts.append(item)
        elif isinstance(item, str) and item.strip():
            clean_alts.append(item.strip())
    return {
        "recommendation": {
            "index": idx,
            "name": name or "",
            "why": (why or "").strip() if isinstance(why, str) else "",
        },
        "alternates": clean_alts,
    }


def bind_winelist_recommendation(data: dict, rec_payload: dict | None) -> dict:
    """Attach a pick by index among readable wines. Names follow the list."""
    data = data or {}
    wines = data.get("wines") or []
    readable = {i for i, _ in readable_winelist_entries(data)}
    rec = None
    alts_raw = []
    if isinstance(rec_payload, dict):
        rec = rec_payload.get("recommendation")
        if rec is None and rec_payload.get("name"):
            rec = rec_payload
        alts_raw = rec_payload.get("alternates") or []
    idx = _winelist_rec_index(rec, wines, readable)
    if idx is None:
        data["recommendation"] = None
        data["alternates"] = []
        return data
    why = ""
    rec_name = ""
    if isinstance(rec, dict):
        why = rec.get("why") if isinstance(rec.get("why"), str) else ""
        why = why.strip()
        rec_name = _winelist_text(rec.get("name"))
    bound_name = wines[idx].get("name") or ""
    # Index wins when index and name disagree; drop a reason that may
    # describe another wine.
    if rec_name and _fold_visible(rec_name) != _fold_visible(bound_name):
        why = ""
    data["recommendation"] = {
        "index": idx,
        "name": bound_name,
        "why": why or None,
    }
    bound = []
    seen = {idx}
    for item in alts_raw:
        alt_idx = _winelist_alt_index(item, wines, readable)
        if alt_idx is None or alt_idx in seen:
            continue
        seen.add(alt_idx)
        bound.append(alt_idx)
        if len(bound) == 3:
            break
    data["alternates"] = bound
    return data


def _winelist_rec_index(rec, wines, readable: set[int]) -> int | None:
    if not wines:
        return None
    if isinstance(rec, dict):
        idx = rec.get("index")
        if isinstance(idx, int):
            return idx if idx in readable else None
        name = (rec.get("name") or "").strip().lower()
        if name:
            for i in readable:
                if (wines[i].get("name") or "").strip().lower() == name:
                    return i
    elif isinstance(rec, str) and rec.strip():
        name = rec.strip().lower()
        for i in readable:
            if (wines[i].get("name") or "").strip().lower() == name:
                return i
    return None


def _winelist_alt_index(item, wines, readable: set[int]) -> int | None:
    if isinstance(item, int) and item in readable:
        return item
    if isinstance(item, dict):
        return _winelist_rec_index(item, wines, readable)
    if isinstance(item, str):
        return _winelist_rec_index(item, wines, readable)
    return None


def drop_unreadable_winelist_rows(data: dict) -> dict:
    """Keep a count, drop stub rows so Wrong indices stay on named bottles."""
    data = data or {}
    wines = data.get("wines") or []
    kept = [w for w in wines if (w.get("legibility") or "") != "unreadable"]
    data["wines"] = kept
    return data


def _loads_json_content(content: str):
    content = (content or "").strip()
    if content.startswith("```"):
        content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    data = json.loads(content)
    if isinstance(data, list):
        return {"type": "winelist", "wines": data}
    return data


def build_text_reference_prompt(name: str, producer: str, vintage, target_currency: str, target_country: str = "") -> str:
    """Prompt for refreshing reference data on a known wine — no image."""
    vintage_str = f" {vintage}" if vintage else ""
    producer_str = f" by {producer}" if producer else ""
    location = _location_phrase(target_country)
    return f"""You are a sommelier. For the following wine, return a JSON object with reference data:

Wine: {name}{producer_str}{vintage_str}

Return ONLY this JSON, no markdown:
{{
  "critic_score": null,
  "critic_score_confidence": "low",
  "critic_score_reasoning": null,
  "vivino_rating": null,
  "vivino_rating_confidence": "low",
  "vivino_rating_reasoning": null,
  "market_price": null,
  "market_price_currency": "{target_currency}",
  "market_price_confidence": "low",
  "market_price_reasoning": null
}}

{REFERENCE_INSTRUCTIONS.format(currency=target_currency, location=location)}"""


def build_identify_hint_prompt(hint: str, wrong_name: str = "",
                               target_currency: str = "USD",
                               target_country: str = "",
                               context: dict | None = None) -> str:
    """Prompt: the previous read was wrong; look up the wine the user named."""
    location = _location_phrase(target_country)
    context = context or {}
    bits = []
    for key, label in (
        ("barcode", "barcode"),
        ("producer", "producer"),
        ("vintage", "vintage"),
        ("country", "country"),
        ("region", "region"),
        ("appellation", "appellation"),
        ("grape_variety", "grape"),
        ("wine_type", "type"),
    ):
        value = context.get(key)
        if value not in (None, ""):
            bits.append(f"{label} {value}")
    prior = "; ".join(bits)
    prior_line = (
        f"What we (wrongly) had: {prior}.\n" if prior else ""
    )
    return f"""The previous identification was WRONG. Do not reuse it unless the user
confirmed that field.

Wrong reading: {wrong_name or '(unknown)'}
{prior_line}The user says the wine is: {hint}

Look this bottle up — producer, exact cuvée name, vintage. Prefer live web
search (Wine-Searcher, producer site, merchant listings). If the user named a
vintage, that vintage is required.

Return a FULL wine record as JSON (label-card shape), plus a short note:
{{"type": "label", "name": "Wine name", "producer": "Winery", "vintage": 2022,
  "wine_type": "RE/WH/RO/SP/DE/FO/OR", "category": "DR/SD/MS/SW",
  "country": "Two-letter ISO", "region": "Region", "appellation": "Appellation",
  "grape_variety": "Primary grape", "vineyard": "Estate or null",
  "abv": 13.5, "size": 0.75, "description": "Tasting notes, then what makes the grape/style/region different, then when to drink or pair. 3-4 short sentences.",
  "food_pairings": ["Food 1", "Food 2"], "attributes": ["Attribute"],
  "note": "One line, 15-20 words", "detail": "Two short sentences.",
  "list_price": null, "retail_price": 16,
  "market_price": null, "market_price_currency": "{target_currency}"}}

Wine types: RE=Red WH=White RO=Rose SP=Sparkling DE=Dessert FO=Fortified OR=Orange.
{DESCRIPTION_STYLE}
Prices in {target_currency}{location}. list_price must be null.
Return ONLY the JSON object."""


def _current_wine_lines(current: dict | None) -> str:
    current = current or {}
    bits = []
    for key, label in (
        ("name", "name"),
        ("producer", "producer"),
        ("vintage", "vintage"),
        ("country", "country"),
        ("region", "region"),
        ("appellation", "appellation"),
        ("grape_variety", "grape"),
        ("grape", "grape"),
        ("wine_type", "type"),
        ("category", "style"),
        ("vineyard", "vineyard"),
        ("description", "tasting notes"),
        ("abv", "abv"),
        ("barcode", "barcode"),
    ):
        value = current.get(key)
        if value not in (None, "", []):
            bits.append(f"{label}: {value}")
    return "\n".join(bits) if bits else "(none)"


def build_additional_label_hint(current: dict | None = None) -> str:
    """Tell Grok this photo is the other side of a bottle we already read."""
    return (
        "This is another photo of the SAME bottle (often the back label). "
        "We already identified:\n"
        f"{_current_wine_lines(current)}\n"
        "Fill in missing details only: vintage, ABV, region, grapes, "
        "tasting notes, barcode, producer if missing. "
        "Do NOT replace a specific name or producer with a grape variety "
        "or a generic name such as Chardonnay, Syrah, or Red Wine. "
        "Keep the identity above unless this photo clearly shows a more "
        "specific cuvée or producer."
    )


def build_correction_prompt(hint: str, current: dict | None = None,
                            target_currency: str = "USD",
                            target_country: str = "") -> str:
    """Parse a typed Fix details line against the wine we currently have."""
    location = _location_phrase(target_country)
    return f"""The user is correcting a wine record. The message may be English or Afrikaans.

Current details:
{_current_wine_lines(current)}

User correction: {hint}

Decide:
- kind "identity" if they named a different wine (wrong bottle / wrong cuvée /
  producer+name, e.g. "Stettyn Jar From Dirt Syrah 2023"). Then fill a FULL
  record: name, producer, vintage, grape_variety, wine_type, category, country,
  region, appellation, vineyard, description (3-4 short sentences: tasting
  notes, what makes the grape/style/region different, when to drink or pair),
  food_pairings, attributes. Prefer live web search. Do not copy tasting notes
  from the current (wrong) wine. Do not list dishes in description.
- kind "fields" if they only fixed one or two facts (vintage, region, grape,
  producer spelling, …). Fill ONLY the changed fields; leave the rest null.

Never change barcode, photos, stock, personal rating, or paid price.
Do not invent critic_score, vivino_rating, or market_price (leave them null).

Return ONLY JSON:
{{"kind": "identity" or "fields",
  "name": "Wine name or null", "producer": "Winery or null",
  "vintage": 2022 or null,
  "wine_type": "RE/WH/RO/SP/DE/FO/OR or null",
  "category": "DR/SD/MS/SW or null",
  "country": "Two-letter ISO or null", "region": "Region or null",
  "appellation": "Appellation or null", "grape_variety": "Grape or null",
  "vineyard": "Estate or null",
  "description": "Tasting notes, then what makes the grape/style/region different, then when to drink or pair — or null",
  "food_pairings": ["Food"] or null, "attributes": ["Attr"] or null,
  "abv": 13.5 or null, "drink_by": null}}

Wine types: RE=Red WH=White RO=Rose SP=Sparkling DE=Dessert FO=Fortified OR=Orange.
Prices in {target_currency}{location} are not needed here.
Return ONLY the JSON object."""


def build_identity_prompt() -> str:
    """Cheap vision prompt: type plus the identity fields the ratings search needs."""
    return f"""Look at this photo. Return ONLY a JSON object, no markdown.

If it is a wine label or bottle:
{{"type": "label", "name": "Cuvée in title case", "producer": "Winery in title case or null", "vintage": 2021, "grape_variety": "Primary grape or null", "region": "Region, ward or farm printed on the label or null", "country": "Two-letter ISO or null", "wine_type": "RE/WH/RO/SP/DE/FO/OR or null"}}

If it is a barcode (black and white bars with numbers):
{{"type": "barcode", "barcode": "the numeric EAN/UPC digits"}}

If it shows more than one wine (list, shelf, several bottles):
{{"type": "winelist"}}

Otherwise:
{{"type": "other"}}

{NAME_STYLE}
Producer is the estate, cellar or person who made the wine — read it even when the largest word on the label is a place, vineyard, ward or farm. If the cuvée is only a place or site, still fill producer, grape_variety, region and vintage from the rest of the label. Never leave producer null when a maker's name is visible.
Vintage is the four-digit year on the label, or null. Do not add tasting notes, scores or other fields."""


CURRENCY_SYMBOL_CODES = {"\u00a3": "GBP", "$": "USD", "\u20ac": "EUR", "R": "ZAR",
                         "A$": "AUD", "HK$": "HKD"}
CURRENCY_WORD_CODES = {"EURO": "EUR", "EUROS": "EUR", "POUND": "GBP",
                       "POUNDS": "GBP", "RAND": "ZAR", "DOLLAR": "USD",
                       "DOLLARS": "USD"}


def currency_code(value) -> str | None:
    """ISO code for a currency the model wrote as a code, symbol or word.

    Truncating to three characters turned "\u00a3" into "\u00a3" and "pounds"
    into "POU" — neither of which the cellar can convert.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw in CURRENCY_SYMBOL_CODES:
        return CURRENCY_SYMBOL_CODES[raw]
    word = raw.upper()
    if word in CURRENCY_WORD_CODES:
        return CURRENCY_WORD_CODES[word]
    if len(word) == 3 and word.isalpha():
        return word
    return None


class GrokVisionAPI:
    """Extracts wine data from label photos using Grok's vision model."""

    def __init__(self, api_key: str):
        self.api_key = api_key
        self.base_url = "https://api.x.ai/v1"

    def analyse_label(self, photo_bytes: bytes, target_currency: str = "USD", target_country: str = "",
                      hint: str = "") -> dict | None:
        """Send a label photo to Grok vision and extract wine data.

        Returns a dict of wine fields, or None on failure.
        """
        b64_image = base64.b64encode(photo_bytes).decode("utf-8")

        payload = {
            "model": GROK_MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{b64_image}",
                            },
                        },
                        {
                            "type": "text",
                            "text": build_label_prompt(target_currency, target_country, hint=hint),
                        },
                    ],
                }
            ],
            "max_tokens": 1536,
            "temperature": 0.0,
        }

        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()
            result = resp.json()

            content = result["choices"][0]["message"]["content"]
            # Strip markdown fences if Grok wraps the JSON
            content = content.strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1]
                content = content.rsplit("```", 1)[0]
                content = content.strip()

            data = json.loads(content)
            data = polish_extracted_fields(data)
            logger.info(f"Grok extracted: {data.get('name', 'Unknown')}")
            return data

        except requests.RequestException as e:
            logger.error(f"Grok API request failed: {e}")
            return None
        except (json.JSONDecodeError, KeyError, IndexError) as e:
            logger.error(f"Failed to parse Grok response: {e}")
            return None


    def triage_photo(self, photo_bytes: bytes, target_currency: str = "USD", target_country: str = "") -> dict | None:
        """Classify a photo and extract data in one call.

        Returns a dict with "type" key:
        - {"type": "barcode", "barcode": "1234567890"}
        - {"type": "label", "name": ..., "producer": ..., ...}  (full wine analysis)
        - {"type": "other"}
        - None on API failure
        """
        b64_image = base64.b64encode(photo_bytes).decode("utf-8")

        payload = {
            "model": GROK_MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": f"data:image/jpeg;base64,{b64_image}",
                            },
                        },
                        {
                            "type": "text",
                            "text": build_triage_prompt(target_currency, target_country),
                        },
                    ],
                }
            ],
            "max_tokens": 1536,
            "temperature": 0.0,
        }

        last_error = None
        for attempt in range(2):
            try:
                resp = requests.post(
                    f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=TRIAGE_TIMEOUT,
                )
                resp.raise_for_status()
                result = resp.json()

                content = result["choices"][0]["message"]["content"]
                content = content.strip()
                if content.startswith("```"):
                    content = content.split("\n", 1)[1]
                    content = content.rsplit("```", 1)[0]
                    content = content.strip()

                data = json.loads(content)
                photo_type = data.get("type", "other")
                logger.info(f"Grok triage: type={photo_type}")

                if photo_type == "barcode":
                    from integrations.barcodes import accepted_barcode
                    digits = accepted_barcode(data.get("barcode"))
                    if digits:
                        data["barcode"] = digits
                        return data
                    logger.warning(f"Grok barcode result not valid: {data.get('barcode')!r}")
                    return {"type": "other"}

                if photo_type == "label":
                    data = polish_extracted_fields(data)
                return data

            except requests.Timeout as e:
                last_error = e
                logger.error(f"Grok triage timed out (attempt {attempt + 1}/2): {e}")
                if attempt == 0:
                    continue
                return None
            except requests.RequestException as e:
                logger.error(f"Grok triage failed: {e}")
                return None
            except (json.JSONDecodeError, KeyError, IndexError) as e:
                logger.error(f"Failed to parse Grok triage response: {e}")
                return None
        logger.error(f"Grok triage failed: {last_error}")
        return None


    def read_label_identity(self, photo_bytes: bytes, target_currency: str = "USD",
                            target_country: str = "") -> dict | None:
        """Quick type + identity (name, producer, vintage, grape, region, country)."""
        b64_image = base64.b64encode(photo_bytes).decode("utf-8")
        payload = {
            "model": GROK_MODEL,
            "messages": [{
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"},
                    },
                    {"type": "text", "text": build_identity_prompt()},
                ],
            }],
            "max_tokens": 220,
            "temperature": 0.0,
        }
        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=IDENTITY_TIMEOUT,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            content = content.strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1]
                content = content.rsplit("```", 1)[0]
                content = content.strip()
            data = json.loads(content)
            photo_type = data.get("type", "other")
            logger.info("Grok identity: type=%s", photo_type)
            if photo_type == "label":
                data = polish_extracted_fields(data)
            return data
        except requests.Timeout as e:
            logger.warning("Grok identity timed out: %s", e)
            return None
        except requests.RequestException as e:
            logger.warning("Grok identity failed: %s", e)
            return None
        except (json.JSONDecodeError, KeyError, IndexError) as e:
            logger.warning("Failed to parse Grok identity response: %s", e)
            return None


    def analyse_wine_list(self, photo_bytes: bytes, cellar_summary: str = "",
                          target_currency: str = "USD",
                          target_country: str = "") -> dict | None:
        """Read a wine list photo, then recommend from the identified wines.

        Vision sees no taste profile. The pick is a short text-only call
        afterwards so a Chenin on the shelf cannot become a Cabernet just
        because they drink Cabernet at home.
        """
        data = self._read_wine_list_image(
            photo_bytes, target_currency, target_country,
        )
        if not data:
            return None
        if isinstance(data, list):
            data = {"type": "winelist", "wines": data}
        data = normalize_winelist_read(data)
        wines = data.get("wines") or []
        scene = data.get("scene") or "menu"
        logger.info(
            "Grok read %s wines (scene=%s unreadable=%s truncated=%s)",
            len(wines), scene, data.get("unreadable_count") or 0,
            bool(data.get("truncated")),
        )
        drop_unreadable_winelist_rows(data)
        rec = None
        if readable_winelist_entries(data):
            rec = self.recommend_from_winelist(data, cellar_summary)
            if rec is None:
                data["pick_failed"] = True
        bind_winelist_recommendation(data, rec)
        return data

    def _read_wine_list_image(self, photo_bytes: bytes, target_currency: str,
                              target_country: str) -> dict | None:
        """Vision pass: transcribe visible text. No cellar, no pick."""
        b64_image = base64.b64encode(photo_bytes).decode("utf-8")
        payload = {
            "model": GROK_MODEL,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"}},
                    {"type": "text",
                     "text": build_winelist_prompt(
                         target_currency, target_country,
                     )},
                ],
            }],
            # A long list needs room for visible_text per row.
            "max_tokens": WINELIST_VISION_MAX_TOKENS,
            "temperature": 0.0,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "winelist_read",
                    "schema": WINELIST_READ_SCHEMA,
                    "strict": True,
                },
            },
        }
        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=90,  # reading 20 wines takes longer than one label
            )
            resp.raise_for_status()
            choice = resp.json()["choices"][0]
            finish = choice.get("finish_reason")
            logger.info("Grok wine-list finish_reason=%s", finish)
            content = (choice.get("message") or {}).get("content") or ""
            data = _loads_json_content(content)
            if finish == "length":
                logger.warning("Grok wine-list response truncated")
                if not isinstance(data, dict):
                    return {
                        "type": "winelist", "wines": [],
                        "unreadable_count": 0, "truncated": True,
                    }
                data["truncated"] = True
            return data
        except requests.RequestException as e:
            logger.error(f"Grok wine-list request failed: {e}")
            return None
        except (json.JSONDecodeError, KeyError, IndexError) as e:
            logger.error(f"Failed to parse Grok wine-list response: {e}")
            return None

    def recommend_from_winelist(self, data: dict,
                                cellar_summary: str = "") -> dict | None:
        """Text-only pick from wines the vision pass already identified."""
        readable = readable_winelist_entries(data)
        if not readable:
            return None
        prompt = build_winelist_recommend_prompt(readable, cellar_summary)
        payload = {
            "model": WINELIST_RECOMMEND_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 512,
            "temperature": 0.0,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "winelist_pick",
                    "schema": WINELIST_PICK_SCHEMA,
                    "strict": True,
                },
            },
        }
        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=WINELIST_RECOMMEND_TIMEOUT,
            )
            resp.raise_for_status()
            rec = _loads_json_content(
                resp.json()["choices"][0]["message"]["content"],
            )
            rec = _normalize_winelist_pick(rec)
            if rec is None:
                return None
            pick = rec.get("recommendation") or {}
            logger.info(
                "Grok list-pick index=%s name=%r",
                pick.get("index"), pick.get("name"),
            )
            return rec
        except requests.RequestException as e:
            logger.error(f"Grok wine-list recommend failed: {e}")
            return None
        except (json.JSONDecodeError, KeyError, IndexError, AttributeError) as e:
            logger.error(f"Failed to parse Grok wine-list recommend: {e}")
            return None

    def pick_why(self, wine: dict, cellar_summary: str = "") -> str | None:
        """One-sentence reason for a corrected pick. Empty on failure."""
        prompt = build_winelist_pick_why_prompt(wine, cellar_summary)
        payload = {
            "model": WINELIST_RECOMMEND_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 180,
            "temperature": 0.0,
        }
        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=WINELIST_PICK_WHY_TIMEOUT,
            )
            resp.raise_for_status()
            data = _loads_json_content(
                resp.json()["choices"][0]["message"]["content"],
            )
            why = (data.get("why") or "").strip() if isinstance(data, dict) else ""
            return why or None
        except requests.RequestException as e:
            logger.error(f"Grok pick-why failed: {e}")
            return None
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as e:
            logger.error(f"Failed to parse Grok pick-why: {e}")
            return None

    def identify_wine_from_hint(self, hint: str, wrong_name: str = "",
                                target_currency: str = "USD",
                                target_country: str = "",
                                context: dict | None = None) -> dict | None:
        """Look up one wine from a name the user typed after a misread."""
        prompt = build_identify_hint_prompt(
            hint, wrong_name, target_currency, target_country, context,
        )
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        # web_search is accepted on /responses only; /chat/completions returns 422.
        payload = {
            "model": GROK_MODEL,
            "input": [{"role": "user", "content": prompt}],
            "tools": [{"type": "web_search"}],
            "max_output_tokens": 1024,
            "temperature": 0,
        }
        try:
            resp = requests.post(
                f"{self.base_url}/responses",
                headers=headers,
                json=payload,
                timeout=90,
            )
            resp.raise_for_status()
            data = polish_extracted_fields(_trailing_json(_responses_text(resp.json())))
            logger.info(f"Grok re-identified from hint: {data.get('name', '?')}")
            return data
        except requests.RequestException as e:
            logger.error(f"Grok identify-from-hint failed: {e}")
            try:
                resp = requests.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json={
                        "model": GROK_MODEL,
                        "messages": [{"role": "user", "content": prompt}],
                        "max_tokens": 1024,
                        "temperature": 0.0,
                    },
                    timeout=90,
                )
                resp.raise_for_status()
                content = (resp.json()["choices"][0]["message"].get("content") or "").strip()
                if content.startswith("```"):
                    content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
                return polish_extracted_fields(json.loads(content))
            except Exception as retry_err:
                logger.error(f"Grok identify-from-hint retry failed: {retry_err}")
            return None
        except (json.JSONDecodeError, KeyError, IndexError, ValueError, TypeError) as e:
            logger.error(f"Failed to parse Grok identify-from-hint response: {e}")
            return None

    def parse_wine_correction(self, hint: str, current: dict | None = None,
                              target_currency: str = "USD",
                              target_country: str = "") -> dict | None:
        """Parse a typed Fix details correction against the current wine."""
        prompt = build_correction_prompt(
            hint, current, target_currency, target_country,
        )
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": GROK_MODEL,
            "input": [{"role": "user", "content": prompt}],
            "tools": [{"type": "web_search"}],
            "max_output_tokens": 1024,
            "temperature": 0,
        }
        try:
            resp = requests.post(
                f"{self.base_url}/responses",
                headers=headers,
                json=payload,
                timeout=90,
            )
            resp.raise_for_status()
            data = polish_extracted_fields(_trailing_json(_responses_text(resp.json())))
            if isinstance(data, dict) and data.get("kind") not in ("identity", "fields"):
                data["kind"] = "identity" if data.get("name") else "fields"
            logger.info(
                "Grok parsed wine correction kind=%s name=%s",
                (data or {}).get("kind"), (data or {}).get("name", "?"),
            )
            return data
        except requests.RequestException as e:
            logger.error(f"Grok parse-correction failed: {e}")
            try:
                resp = requests.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json={
                        "model": GROK_MODEL,
                        "messages": [{"role": "user", "content": prompt}],
                        "max_tokens": 1024,
                        "temperature": 0.0,
                    },
                    timeout=90,
                )
                resp.raise_for_status()
                content = (resp.json()["choices"][0]["message"].get("content") or "").strip()
                if content.startswith("```"):
                    content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
                data = polish_extracted_fields(json.loads(content))
                if isinstance(data, dict) and data.get("kind") not in ("identity", "fields"):
                    data["kind"] = "identity" if data.get("name") else "fields"
                return data
            except Exception as retry_err:
                logger.error(f"Grok parse-correction retry failed: {retry_err}")
            return None
        except (json.JSONDecodeError, KeyError, IndexError, ValueError, TypeError) as e:
            logger.error(f"Failed to parse Grok wine-correction response: {e}")
            return None

    def fetch_references(
        self,
        name: str,
        producer: str = "",
        vintage=None,
        target_currency: str = "USD",
        target_country: str = "",
    ) -> dict | None:
        """Text-only call: fetch critic_score, vivino_rating, market_price for a known wine.

        Returns dict with keys critic_score, vivino_rating, market_price,
        market_price_currency, reference_confidence; or None on failure.
        """
        prompt = build_text_reference_prompt(name, producer, vintage, target_currency, target_country)
        payload = {
            "model": GROK_MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 512,
            "temperature": 0.0,
        }

        try:
            resp = requests.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"].strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            data = json.loads(content)
            logger.info(f"Grok references for {name}: confidence={data.get('reference_confidence')}")
            return data
        except requests.RequestException as e:
            logger.error(f"Grok references request failed: {e}")
            return None
        except (json.JSONDecodeError, KeyError, IndexError) as e:
            logger.error(f"Failed to parse Grok references response: {e}")
            return None


VALID_WINE_TYPES = {"RE", "WH", "RO", "SP", "DE", "FO", "OR"}
VALID_CATEGORIES = {"DR", "SD", "MS", "SW"}

GENERIC_REASONING_MARKERS = (
    "based on the grape", "based on grape",
    "typical for this style", "typical for the style",
    "general wine knowledge", "general knowledge",
    "estimated from general",
    "typically score", "usually scores",
    "i don't have specific", "no specific knowledge",
    "without specific",
)


def _is_valid_reasoning(text) -> bool:
    """True iff reasoning is non-empty, long enough, and not generic boilerplate."""
    if not isinstance(text, str):
        return False
    t = text.strip()
    if len(t) < 15:
        return False
    lowered = t.lower()
    return not any(marker in lowered for marker in GENERIC_REASONING_MARKERS)


def _validate_ref(value, confidence, reasoning) -> bool:
    """Per-field guard: persist only when value is set, confidence >= medium, reasoning passes."""
    if value is None:
        return False
    if (confidence or "").lower() not in ("medium", "high"):
        return False
    return _is_valid_reasoning(reasoning)


def merge_wine_data(off_data: dict | None, grok_data: dict | None) -> dict:
    """Merge Open Food Facts and Grok vision data, preferring Grok for most fields.

    Returns a unified dict ready for wine creation.
    """
    off = off_data or {}
    grok = grok_data or {}

    def pick(field, *sources):
        """Return the first truthy value from sources."""
        for src in sources:
            val = src.get(field)
            if val:
                return val
        return None

    # Grok is generally more accurate for wine-specific fields
    merged = {
        "name": normalise_label_case(pick("name", grok, off) or "Unknown Wine"),
        "producer": normalise_label_case(pick("producer", grok, off) or ""),
        "wine_type": pick("wine_type", grok) if pick("wine_type", grok) in VALID_WINE_TYPES else "RE",
        "country": (pick("country", grok, off) or "CH")[:2],
        "region": pick("region", grok, off) or "",
        "abv": pick("abv", grok, off),
        "description": pick("description", grok) or "",
        "grape_variety": pick("grape_variety", grok) or "",
        "appellation": pick("appellation", grok) or "",
        "vineyard": pick("vineyard", grok) or "",
    }

    # Category
    category = pick("category", grok)
    if category and category in VALID_CATEGORIES:
        merged["category"] = category

    # Vintage: Grok extracts from the label, OFF rarely has it
    vintage = pick("vintage", grok)
    if vintage:
        try:
            merged["vintage"] = int(vintage)
        except (ValueError, TypeError):
            pass

    # Per-field reference data: each field is validated and persisted independently.
    # critic_score / vivino_rating / market_price each have their own _confidence
    # and _reasoning. Aggregate confidence = highest of any persisted field.
    rank = {"high": 3, "medium": 2, "low": 1}
    persisted_confidences = []

    if _validate_ref(
        grok.get("critic_score"),
        grok.get("critic_score_confidence"),
        grok.get("critic_score_reasoning"),
    ):
        try:
            score = int(grok["critic_score"])
            if 0 <= score <= 100:
                merged["critic_score"] = score
                persisted_confidences.append(grok.get("critic_score_confidence", "").lower())
        except (ValueError, TypeError):
            pass

    if _validate_ref(
        grok.get("vivino_rating"),
        grok.get("vivino_rating_confidence"),
        grok.get("vivino_rating_reasoning"),
    ):
        try:
            rating = float(grok["vivino_rating"])
            if 0.0 <= rating <= 5.0:
                merged["vivino_rating"] = round(rating, 1)
                persisted_confidences.append(grok.get("vivino_rating_confidence", "").lower())
        except (ValueError, TypeError):
            pass

    if _validate_ref(
        grok.get("market_price"),
        grok.get("market_price_confidence"),
        grok.get("market_price_reasoning"),
    ):
        try:
            merged["market_price"] = float(grok["market_price"])
            code = currency_code(grok.get("market_price_currency"))
            if code:
                merged["market_price_currency"] = code
            persisted_confidences.append(grok.get("market_price_confidence", "").lower())
        except (ValueError, TypeError):
            pass

    try:
        tag = grok.get("list_price")
        if tag is not None and not isinstance(tag, bool):
            merged["list_price"] = float(tag)
    except (ValueError, TypeError):
        pass

    if persisted_confidences:
        merged["reference_confidence"] = max(persisted_confidences, key=lambda c: rank.get(c, 0))

    # Size in litres
    size = pick("size", grok)
    if size:
        try:
            merged["size"] = float(size)
        except (ValueError, TypeError):
            pass

    # Drink-by date — only ISO, or WineCreateSerializer 400s on add-to-cellar
    drink_by = pick("drink_by", grok)
    if drink_by:
        raw = str(drink_by).strip()
        try:
            datetime.strptime(raw[:10], "%Y-%m-%d")
            merged["drink_by"] = raw[:10]
        except ValueError:
            pass

    # List fields
    food_pairings = pick("food_pairings", grok)
    if food_pairings and isinstance(food_pairings, list):
        merged["food_pairings"] = food_pairings

    attributes = pick("attributes", grok)
    if attributes and isinstance(attributes, list):
        merged["attributes"] = attributes

    return merged
