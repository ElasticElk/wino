"""Opened-wine compact feed lines. Mirrors wine_cellar.apps.club.opened layout."""

from __future__ import annotations

import re
import unicodedata

from integrations.copy import t
from integrations.telegram_invites import esc

VOTE_GLYPH = {"down": "\U0001F44E", "up": "\U0001F44D", "meh": ""}

WINE_TYPE_LABELS = {
    "WH": "White",
    "RE": "Red",
    "RO": "Rose",
    "SP": "Sparkling",
    "DE": "Dessert",
    "FO": "Fortified",
    "OR": "Orange",
}


def fold_text(value) -> str:
    s = unicodedata.normalize("NFKD", str(value or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.casefold()
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def whole_words_in(needle, haystack) -> bool:
    n = fold_text(needle).split()
    h = fold_text(haystack).split()
    if not n:
        return False
    span = len(n)
    for i in range(len(h) - span + 1):
        if h[i : i + span] == n:
            return True
    return False


def country_display(code) -> str:
    raw = str(code or "").strip()
    if not raw:
        return ""
    if len(raw) == 2:
        try:
            import pycountry

            c = pycountry.countries.get(alpha_2=raw.upper())
            if c:
                return c.name
        except Exception:
            pass
        return raw.upper()
    return raw


def split_grapes(grapes) -> list[str]:
    if not grapes:
        return []
    if isinstance(grapes, str):
        parts = re.split(r"[,;/]+", grapes)
        return [p.strip() for p in parts if p.strip()]
    out = []
    for g in grapes:
        name = str(g or "").strip()
        if name:
            out.append(name)
    return out


def wine_title(producer="", wine_name="", vintage=None) -> str:
    name = " ".join(str(wine_name or "").split()) or "wine"
    prod = " ".join(str(producer or "").split())
    parts = []
    if prod and not whole_words_in(prod, name):
        parts.append(prod)
    parts.append(name)
    year = str(int(vintage)) if vintage not in (None, "", 0) else ""
    if year and not whole_words_in(year, " ".join(parts)):
        parts.append(year)
    return " ".join(parts)


def type_label(wine_type, locale="en") -> str:
    code = str(wine_type or "").strip().upper()
    if not code:
        return ""
    key = f"club.type.{code}"
    label = t(locale, key)
    if label == key:
        return WINE_TYPE_LABELS.get(code, "")
    return label


def opened_detail_line(
    title, wine_type="", grapes=None, region="", country="", locale="en",
) -> str:
    bits = []
    kind = type_label(wine_type, locale=locale)
    if kind and not whole_words_in(kind, title):
        bits.append(kind)
    remaining = [
        g for g in split_grapes(grapes) if g and not whole_words_in(g, title)
    ]
    shown = remaining[:2]
    extra = len(remaining) - len(shown)
    if shown:
        grape_bit = ", ".join(shown)
        if extra > 0:
            grape_bit = f"{grape_bit} +{extra}"
        bits.append(grape_bit)
    region_s = " ".join(str(region or "").split())
    country_s = country_display(country)
    if region_s and country_s and fold_text(region_s) == fold_text(country_s):
        country_s = ""
    place = ", ".join(p for p in (region_s, country_s) if p)
    if place:
        bits.append(place)
    return " · ".join(bits)


def compact_opened_text(loc: str, event: dict) -> str:
    """Two-line /club feed line. Retracted events keep the put-back sentence."""
    name = event.get("actor_name") or "Someone"
    wine = event.get("wine_name") or "wine"
    vintage = event.get("vintage") or ""
    if event.get("retracted"):
        body = t(
            loc, "club.feed.put_back",
            name=esc(name), vintage=vintage, wine=esc(wine),
        )
        return " ".join(body.split())
    title = wine_title(
        event.get("producer") or "", wine, event.get("vintage"),
    )
    detail = opened_detail_line(
        title,
        wine_type=event.get("wine_type") or "",
        grapes=event.get("grapes"),
        region=event.get("region") or "",
        country=event.get("country") or "",
        locale=loc,
    )
    wine_html = f"<b>{esc(title)}</b>"
    body = t(loc, "club.feed.opened_compact", name=esc(name), wine=wine_html)
    body = " ".join(body.split())
    glyph = VOTE_GLYPH.get(event.get("vote") or "", "")
    line = f"\U0001F377 {body}"
    if glyph:
        line = f"{line} {glyph}"
    if detail:
        line = f"{line}\n{esc(detail)}"
    return line
