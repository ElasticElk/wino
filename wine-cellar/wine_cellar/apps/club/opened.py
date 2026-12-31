"""Opened-wine card layout for DMs, the /club feed, and morning summaries.

Title is producer + name + year. The detail line is type, grapes, region and
country, with unknown fields dropped and anything already in the title omitted.
"""

from __future__ import annotations

import html
import re
import unicodedata

from wine_cellar.apps.club.copy import VOTE_GLYPH, note_quote, t

WINE_TYPE_LABELS = {
    "WH": "White",
    "RE": "Red",
    "RO": "Rose",
    "SP": "Sparkling",
    "DE": "Dessert",
    "FO": "Fortified",
    "OR": "Orange",
}

TELEGRAM_TEXT_MAX = 4096


def fold_text(value) -> str:
    """Case, accents and punctuation folded for whole-word comparisons."""
    s = unicodedata.normalize("NFKD", str(value or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.casefold()
    s = re.sub(r"[^\w\s]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def whole_words_in(needle, haystack) -> bool:
    """True when needle appears as consecutive whole words in haystack."""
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


def type_label(wine_type, locale="en") -> str:
    code = str(wine_type or "").strip().upper()
    if not code:
        return ""
    key = f"club.type.{code}"
    label = t(locale, key)
    if label == key:
        return WINE_TYPE_LABELS.get(code, "")
    return label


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
    """Producer Name Year, skipping bits already in the name."""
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


def opened_detail_line(
    title,
    wine_type="",
    grapes=None,
    region="",
    country="",
    locale="en",
) -> str:
    """Type · grapes · region, country — omit unknowns and title repeats."""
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
    if (
        region_s
        and country_s
        and fold_text(region_s) == fold_text(country_s)
    ):
        country_s = ""
    place = ", ".join(p for p in (region_s, country_s) if p)
    if place:
        bits.append(place)
    return " · ".join(bits)


def vote_line(locale, vote) -> str:
    glyph = VOTE_GLYPH.get(vote or "", "")
    if vote == "up":
        return f"{glyph} {t(locale, 'club.vote.liked')}".strip()
    if vote == "down":
        return f"{glyph} {t(locale, 'club.vote.disliked')}".strip()
    return ""


def _clip_to_telegram(text: str) -> str:
    """Stay under Telegram's cap without leaving a dangling HTML tag."""
    if len(text) <= TELEGRAM_TEXT_MAX:
        return text
    cut = text[: TELEGRAM_TEXT_MAX - 1]
    last_lt = cut.rfind("<")
    last_gt = cut.rfind(">")
    if last_lt > last_gt:
        cut = cut[:last_lt]
    return cut.rstrip() + "\u2026"


def opened_text(
    locale,
    actor_name,
    vintage,
    wine_name,
    vote="",
    note="",
    *,
    producer="",
    wine_type="",
    grapes=None,
    region="",
    country="",
    compact=False,
) -> str:
    """Full DM card, or the compact two-line form used in feeds and summaries.

    `actor_name` and `wine_name` are raw (escaped here). `note` is quoted and
    escaped. Compact keeps the vote as a glyph on the first line; the full
    card spells the vote out only when present.
    """
    actor = html.escape(str(actor_name or "").strip())
    title = wine_title(producer, wine_name, vintage)
    detail = opened_detail_line(
        title, wine_type=wine_type, grapes=grapes, region=region, country=country,
        locale=locale,
    )
    glyph = VOTE_GLYPH.get(vote or "", "")
    quote = note_quote(note)

    if compact:
        wine_html = f"<b>{html.escape(title)}</b>"
        body = t(locale, "club.feed.opened_compact", name=actor, wine=wine_html)
        body = " ".join(body.split())
        line = f"\U0001F377 {body}"
        if glyph:
            line = f"{line} {glyph}"
        if detail:
            line = f"{line}\n{html.escape(detail)}"
        return _clip_to_telegram(line)

    head = t(locale, "club.feed.opened_wine", name=actor)
    head = " ".join(head.split())
    lines = [f"\U0001F377 {head}", "", f"<b>{html.escape(title)}</b>"]
    if detail:
        lines.append(html.escape(detail))
    vline = vote_line(locale, vote)
    if vline:
        lines.extend(["", vline])
    if quote:
        if not vline:
            lines.append("")
        lines.append(quote)
    return _clip_to_telegram("\n".join(lines))


def comment_card_text(
    locale,
    actor_name,
    vintage,
    wine_name,
    vote,
    comments,
    note="",
    *,
    producer="",
    wine_type="",
    grapes=None,
    region="",
    country="",
) -> str:
    """Opened card plus up to 5 escaped comments. `comments` is [(name, text)]."""
    head = opened_text(
        locale, actor_name, vintage, wine_name, vote, note=note,
        producer=producer, wine_type=wine_type, grapes=grapes,
        region=region, country=country,
    )
    if not comments:
        return head
    lines = [head, ""]
    shown = list(comments)[:5]
    for name, text in shown:
        who = html.escape(name or "")
        body = html.escape(text or "")
        lines.append(f"{who}: {body}")
    extra = len(comments) - 5
    if extra > 0:
        lines.append(t(locale, "club.comment.more", n=extra))
    return _clip_to_telegram("\n".join(lines))


def compact_event_line(locale, actor_name, event_or_fields, vote="", note="") -> str:
    """Two-line summary/feed form from an event object or a dict of fields."""
    fields = _fields(event_or_fields)
    line = opened_text(
        locale,
        actor_name,
        fields.get("vintage"),
        fields.get("wine_name") or "",
        vote or fields.get("vote") or "",
        producer=fields.get("producer") or "",
        wine_type=fields.get("wine_type") or "",
        grapes=fields.get("grapes"),
        region=fields.get("region") or "",
        country=fields.get("country") or "",
        compact=True,
    )
    if note:
        quote = note_quote(note)
        if quote:
            parts = line.split("\n", 1)
            parts[0] = f"{parts[0]} {quote}"
            line = "\n".join(parts)
    return _clip_to_telegram(line)


def _fields(event_or_fields) -> dict:
    if isinstance(event_or_fields, dict):
        grapes = event_or_fields.get("grapes")
        if grapes is None:
            grapes = (event_or_fields.get("payload") or {}).get("display", {}).get(
                "grapes"
            )
        display = {}
        payload = event_or_fields.get("payload")
        if isinstance(payload, dict) and isinstance(payload.get("display"), dict):
            display = payload["display"]
        return {
            "wine_name": event_or_fields.get("wine_name") or "",
            "producer": event_or_fields.get("producer") or "",
            "vintage": event_or_fields.get("vintage"),
            "vote": event_or_fields.get("vote") or "",
            "wine_type": (
                event_or_fields.get("wine_type") or display.get("wine_type") or ""
            ),
            "grapes": grapes if grapes is not None else display.get("grapes") or [],
            "region": event_or_fields.get("region") or display.get("region") or "",
            "country": event_or_fields.get("country") or display.get("country") or "",
        }
    return display_fields(event_or_fields)


def snapshot_from_wine(wine) -> dict:
    grapes = []
    if wine is not None:
        try:
            grapes = [g.name for g in wine.grapes.all()]
        except Exception:
            grapes = []
    region = ""
    if wine is not None and getattr(wine, "region", None) is not None:
        region = wine.region.name or ""
    return {
        "wine_type": (wine.wine_type if wine is not None else "") or "",
        "grapes": grapes,
        "region": region,
        "country": (wine.country if wine is not None else "") or "",
    }


def display_fields(event) -> dict:
    """Snapshot on the event, else the linked wine (older rows)."""
    payload = event.payload if isinstance(getattr(event, "payload", None), dict) else {}
    display = payload.get("display") if isinstance(payload.get("display"), dict) else {}
    has_snap = any(
        display.get(k)
        for k in ("wine_type", "grapes", "region", "country")
    )
    if not has_snap and getattr(event, "wine_id", None):
        from wine_cellar.apps.wine.models import Wine

        wine = (
            Wine.objects.filter(id=event.wine_id)
            .select_related("region")
            .prefetch_related("grapes")
            .first()
        )
        if wine is not None:
            display = snapshot_from_wine(wine)
    return {
        "wine_name": getattr(event, "wine_name", "") or "",
        "producer": getattr(event, "producer", "") or "",
        "vintage": getattr(event, "vintage", None),
        "vote": getattr(event, "vote", "") or "",
        "wine_type": display.get("wine_type") or "",
        "grapes": list(display.get("grapes") or []),
        "region": display.get("region") or "",
        "country": display.get("country") or "",
    }


def opened_from_event(locale, actor_name, event, note="", *, compact=False) -> str:
    fields = display_fields(event)
    if compact:
        return compact_event_line(
            locale, actor_name, fields, vote=fields.get("vote"), note=note,
        )
    return opened_text(
        locale,
        actor_name,
        fields.get("vintage"),
        fields.get("wine_name") or "",
        fields.get("vote") or "",
        note=note,
        producer=fields.get("producer") or "",
        wine_type=fields.get("wine_type") or "",
        grapes=fields.get("grapes"),
        region=fields.get("region") or "",
        country=fields.get("country") or "",
    )
