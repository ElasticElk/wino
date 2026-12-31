"""Telegram Fix details: typed (EN/AF) or photo corrections.

Saved cellar wines (including zero-stock bottles on /recent) get a preview
+ Save. Open scan cards — matched cellar hits included — re-render in place
so Add / Drank this uses the corrected reading without PATCHing the hit.
Sessions live in the pending store keyed by chat_id (``_fix_<chat_id>``) so
they survive a restart and never cross-talk between two chats in the same
household.
"""

from __future__ import annotations

import asyncio
import functools
import html
import logging
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from integrations.copy import t

logger = logging.getLogger(__name__)

FIX_DETAILS = "\u270f\ufe0f Fix details"
# Compact label for /recent rows so Notes + Fix + Label still fit on a phone.
FIX_SHORT = "\u270f\ufe0f Fix"
FIX_ACTIONS = {"fx", "fxc", "fxs"}
FIX_PREFIX = "_fix_"
# Matches the pending-store sweep so a forgotten prompt does not last forever.
FIX_TTL_SECONDS = 600
# Callback `original` values that send Cancel / Save back to /recent.
DRANK_RETURN = frozenset({"dh", "dn"})

IDENTITY_KEYS = (
    "name", "producer", "vintage", "grape_variety", "wine_type", "category",
    "country", "region", "appellation", "vineyard", "description",
    "food_pairings", "attributes", "abv", "drink_by",
)
REF_KEYS = (
    "critic_score", "vivino_rating", "category_rating",
    "market_price", "market_price_currency", "reference_confidence",
    "reference_lookup",
)
KEEP_ALWAYS = ("barcode", "rating", "price")
# PATCH-cleared on an identity swap so the next lookup cannot keep the old bottle.
CLEAR_REF_KEYS = (
    "critic_score", "vivino_rating", "market_price",
    "market_price_currency", "reference_confidence",
)
LIST_KEYS = ("food_pairings", "attributes")
NULL_KEYS = ("vintage", "abv", "drink_by")
# Coded cellar fields: blank in an identity parse means "unknown", not "wipe".
KEEP_IF_BLANK = ("wine_type", "category", "country")


def identity_value(key: str, value):
    """Blank identity fields become empty, not 'keep the misread wine'."""
    if key in LIST_KEYS:
        if value in (None, "", []):
            return []
        return list(value) if not isinstance(value, list) else value
    if key in NULL_KEYS:
        return None if value in (None, "") else value
    if value in (None, []):
        return ""
    return value


def session_key(chat_id) -> str:
    return f"{FIX_PREFIX}{chat_id}"


def snapshot_deferred_refs(grok_data: dict | None, generation: int) -> dict:
    """Reference fields to apply later if Cancel restores this generation."""
    refs = {"generation": int(generation or 0)}
    for key in REF_KEYS:
        if grok_data and key in grok_data:
            refs[key] = grok_data[key]
    return refs


def merge_deferred_refs(pending: dict | None) -> dict:
    """Fold matching deferred_refs into grok_merged, then drop them."""
    pending = dict(pending or {})
    refs = pending.get("deferred_refs")
    if not isinstance(refs, dict):
        pending["deferred_refs"] = None
        return pending
    gen = int(pending.get("fix_generation") or 0)
    if int(refs.get("generation") or 0) != gen:
        pending["deferred_refs"] = None
        return pending
    grok = dict(pending.get("grok_merged") or {})
    for key in REF_KEYS:
        if key in refs:
            grok[key] = refs[key]
    pending["grok_merged"] = grok
    pending["deferred_refs"] = None
    return pending


def insert_fix_details(keyboard, barcode: str = "", wine_id=None):
    """Put Fix details after Drank this, or just above That's the wrong wine."""
    row = [_fix_details_button(barcode=barcode, wine_id=wine_id)]
    if not keyboard:
        return [row]
    drank_at = None
    wrong_at = None
    for i, existing in enumerate(keyboard):
        text = (existing[0].text if existing else "") or ""
        if "Drank this" in text or "Drank it" in text:
            drank_at = i
        if "wrong wine" in text.lower():
            wrong_at = i
    if drank_at is not None:
        return keyboard[: drank_at + 1] + [row] + keyboard[drank_at + 1 :]
    if wrong_at is not None:
        return keyboard[:wrong_at] + [row] + keyboard[wrong_at:]
    return keyboard + [row]


def _fix_details_button(barcode: str = "", wine_id=None):
    from integrations.telegram_bot import _cb

    return InlineKeyboardButton(
        FIX_DETAILS,
        callback_data=_cb("fx", barcode=barcode, wine_id=wine_id),
    )


def wine_as_current(wine: dict | None) -> dict:
    """Map a cellar (or grok_merged) row onto the fields Grok / PATCH use."""
    wine = wine or {}
    vineyards = wine.get("vineyards") or []
    vineyard = wine.get("vineyard") or (vineyards[0] if vineyards else "")
    grape = wine.get("grape_variety") or wine.get("grape") or ""
    if isinstance(grape, list):
        grape = ", ".join(str(x) for x in grape if x)
    return {
        "name": wine.get("name") or "",
        "producer": wine.get("producer") or "",
        "vintage": wine.get("vintage"),
        "grape_variety": grape,
        "wine_type": wine.get("wine_type") or "",
        "category": wine.get("category") or "",
        "country": wine.get("country") or "",
        "region": wine.get("region") or wine.get("region_name") or "",
        "appellation": wine.get("appellation") or wine.get("appellation_name") or "",
        "vineyard": vineyard,
        "description": wine.get("description") or wine.get("comment") or "",
        "food_pairings": list(wine.get("food_pairings") or []),
        "attributes": list(wine.get("attributes") or []),
        "barcode": wine.get("barcode") or "",
        "abv": wine.get("abv"),
        "drink_by": wine.get("drink_by"),
        "critic_score": wine.get("critic_score"),
        "vivino_rating": wine.get("vivino_rating"),
        "category_rating": wine.get("category_rating"),
        "market_price": wine.get("market_price"),
        "market_price_currency": wine.get("market_price_currency"),
        "reference_confidence": wine.get("reference_confidence"),
        "rating": wine.get("rating"),
        "price": wine.get("price"),
    }


def normalize_parsed(parsed: dict | None) -> dict:
    data = dict(parsed or {})
    if data.get("grape") and not data.get("grape_variety"):
        data["grape_variety"] = data["grape"]
    kind = data.get("kind")
    if kind not in ("identity", "fields"):
        data["kind"] = "identity" if data.get("name") else "fields"
    return data


def apply_correction(current: dict | None, parsed: dict | None) -> tuple[str, dict]:
    """Merge a Grok parse onto current details. Never drops barcode/rating/price."""
    current = wine_as_current(current)
    parsed = normalize_parsed(parsed)
    kind = parsed["kind"]
    out = dict(current)
    if kind == "identity":
        for key in IDENTITY_KEYS:
            if key in KEEP_IF_BLANK and parsed.get(key) in (None, "", []):
                continue
            out[key] = identity_value(key, parsed.get(key))
        for key in REF_KEYS:
            out.pop(key, None)
        for key in CLEAR_REF_KEYS:
            out[key] = None
    else:
        for key in IDENTITY_KEYS:
            value = parsed.get(key)
            if value not in (None, "", []):
                out[key] = value
    for key in KEEP_ALWAYS:
        if current.get(key) not in (None, ""):
            out[key] = current[key]
    return kind, out


def needs_reference_refresh(kind: str, current: dict | None, merged: dict | None) -> bool:
    if kind == "identity":
        return True
    current = current or {}
    merged = merged or {}
    for key in ("name", "producer", "vintage"):
        if str(current.get(key) or "").strip() != str(merged.get(key) or "").strip():
            return True
    return False


def update_payload(merged: dict, current: dict | None, kind: str) -> dict:
    """PATCH body: changed cellar fields. Identity also sends blanks and null refs."""
    from integrations.telegram_bot import _clean_wine_data

    current = wine_as_current(current)
    clean = _clean_wine_data(dict(merged))
    if kind == "identity":
        for key in IDENTITY_KEYS:
            clean[key] = identity_value(key, merged.get(key))
        clean["description"] = str(merged.get("description") or "")[:500]
        for key in CLEAR_REF_KEYS:
            clean[key] = None
    payload = {}
    skip = set(KEEP_ALWAYS) | {
        "type", "note", "detail", "list_price", "retail_price",
        "grape", "_fix_generation", "reference_lookup", "category_rating",
    }
    for key, val in clean.items():
        if key in skip:
            continue
        if kind != "identity" and key in REF_KEYS:
            continue
        old = current.get(key)
        if isinstance(val, list):
            if [str(x) for x in (old or [])] == [str(x) for x in val]:
                continue
        elif val is None and old in (None, ""):
            continue
        elif str(old or "").strip() == str(val or "").strip():
            continue
        payload[key] = val
    return payload


def merge_into_grok(existing: dict | None, merged: dict, kind: str) -> dict:
    """Write corrected fields onto a pending grok_merged row, keep extras."""
    out = dict(existing or {})
    _, applied = apply_correction({**wine_as_current(out), **out}, merged)
    out.update(applied)
    if kind == "identity":
        for key in REF_KEYS:
            out.pop(key, None)
        if "description" in applied:
            out["description"] = applied["description"]
    if (existing or {}).get("barcode") and not str(out.get("barcode") or "").startswith("_"):
        out["barcode"] = existing["barcode"]
    out.pop("_fix_generation", None)
    return out


class FixFlow:
    def __init__(self, handler):
        self.handler = handler

    def locale(self, update=None, text="", chat_id=None) -> str:
        getter = getattr(self.handler, "reply_locale", None)
        if callable(getter):
            return getter(update=update, text=text, chat_id=chat_id)
        return "en"

    def get_session(self, chat_id) -> dict | None:
        key = session_key(chat_id)
        store = self.handler.pending_store
        with self.handler._lock:
            raw = store.get(key)
        if not raw or not isinstance(raw, dict):
            return None
        data = dict(raw)
        if data.get("chat_id") not in (None, "", str(chat_id)):
            return None
        started = data.get("time") or 0
        if started and (time.time() - started) >= FIX_TTL_SECONDS:
            self.clear_session(chat_id)
            self._release_scan_prompt(data)
            return None
        return data

    def set_session(self, chat_id, **fields) -> dict:
        key = session_key(chat_id)
        entry = {
            "chat_id": str(chat_id),
            "time": time.time(),
            **fields,
        }
        with self.handler._lock:
            self.handler.pending_store[key] = entry
        return entry

    def clear_session(self, chat_id) -> dict | None:
        key = session_key(chat_id)
        with self.handler._lock:
            return self.handler.pending_store.pop(key, None)

    def abandon(self, chat_id) -> bool:
        session = self.get_session(chat_id)
        gone = self.clear_session(chat_id) is not None
        self._release_scan_prompt(session)
        return gone

    def _release_scan_prompt(self, session, api=None):
        """Drop fix_prompt_open and fold deferred ratings onto the pending card."""
        if not session or session.get("kind") != "scan":
            return
        barcode = session.get("barcode") or ""
        household_id = session.get("household_id")
        if not barcode:
            return
        if api is not None:
            pending = merge_deferred_refs(self.handler._get_pending(api, barcode) or {})
            self.handler._update_pending(
                api, barcode,
                grok_merged=pending.get("grok_merged") or {},
                deferred_refs=None,
                fix_prompt_open=False,
            )
            return
        from integrations.telegram_bot import pending_key

        key = (
            barcode if str(barcode).startswith("_")
            else pending_key(household_id, barcode)
        )
        with self.handler._lock:
            entry = self.handler.pending_store.get(key)
            if isinstance(entry, dict):
                merged = merge_deferred_refs(entry)
                entry.update(merged)
                entry["fix_prompt_open"] = False
                entry["deferred_refs"] = None
                self.handler.pending_store[key] = entry

    def _set_fix_prompt_open(self, api, barcode: str, value: bool, household_id=None):
        if not barcode:
            return
        if api is not None:
            self.handler._update_pending(api, barcode, fix_prompt_open=bool(value))
            return
        from integrations.telegram_bot import pending_key

        key = (
            barcode if str(barcode).startswith("_")
            else pending_key(household_id, barcode)
        )
        with self.handler._lock:
            entry = self.handler.pending_store.get(key)
            if isinstance(entry, dict):
                entry["fix_prompt_open"] = bool(value)
                self.handler.pending_store[key] = entry

    async def on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        query = update.callback_query
        from integrations.telegram_bot import _parse_cb, _safe_edit

        data = _parse_cb(query.data or "")
        action = data.get("action") or ""
        if action not in FIX_ACTIONS:
            return False
        api = self.handler._get_api(query)
        if action == "fx":
            if data.get("wine_id") and not data.get("barcode"):
                await self.start_saved(query, api, data["wine_id"])
            else:
                await self.start_scan(query, api, data.get("barcode") or "")
            return True
        if action == "fxc":
            await self.cancel(query, api)
            return True
        if action == "fxs":
            await self.save_preview(query, api)
            return True
        return False

    def _cancel_markup(self, *, barcode: str = "", wine_id=None):
        from integrations.telegram_bot import _cb

        return InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "Cancel",
                callback_data=_cb("fxc", barcode=barcode, wine_id=wine_id),
            ),
        ]])

    def _preview_markup(self, wine_id: int):
        from integrations.telegram_bot import _cb

        return InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "Save", callback_data=_cb("fxs", wine_id=wine_id),
            )],
            [InlineKeyboardButton(
                "Cancel", callback_data=_cb("fxc", wine_id=wine_id),
            )],
        ])

    def _return_fields(self, query) -> dict:
        from integrations.telegram_bot import _parse_cb

        button = _parse_cb(getattr(query, "data", "") or "")
        original = button.get("original") or ""
        if original not in DRANK_RETURN:
            return {}
        return {"return_to": original, "page": int(button.get("page") or 0)}

    async def _paint_return(self, query, api, session, *, header: str = "") -> bool:
        """Restore /recent (list or notes) after Cancel / Save. False = not a drank origin."""
        from integrations.telegram_bot import (
            DRANK_PAGE_SIZE,
            _safe_edit,
            build_drank_history_view,
            build_drank_notes_view,
        )

        return_to = session.get("return_to") or ""
        if return_to not in DRANK_RETURN:
            return False
        page = int(session.get("page") or 0)
        wine_id = session.get("wine_id")
        if return_to == "dn" and wine_id:
            try:
                wine = api.get_wine_detail(wine_id) or {}
            except Exception:
                wine = {}
            if wine:
                text, markup = build_drank_notes_view(wine, page=page)
                if header:
                    text = f"{header}\n\n{text}"
                await _safe_edit(
                    query, text, parse_mode="HTML", reply_markup=markup,
                )
                return True
        try:
            payload = api.stock_history(
                offset=max(0, page) * DRANK_PAGE_SIZE,
                limit=DRANK_PAGE_SIZE,
            )
        except Exception:
            return False
        text, markup = build_drank_history_view(payload)
        if header:
            text = f"{header}\n\n{text}"
        await _safe_edit(query, text, parse_mode="HTML", reply_markup=markup)
        return True

    async def start_saved(self, query, api, wine_id: int) -> None:
        from integrations.telegram_bot import _safe_edit

        chat_id = str(getattr(query.message, "chat_id", "") or "")
        loc = self.locale(chat_id=chat_id)
        wine = {}
        try:
            wine = api.get_wine_detail(wine_id) or {}
        except Exception:
            wine = {}
        name = wine.get("name") or f"Wine #{wine_id}"
        await self.handler._nav().drop_pending(chat_id)
        extra = self._return_fields(query)
        self.set_session(
            chat_id,
            kind="saved",
            wine_id=wine_id,
            household_id=getattr(api, "household_id", None),
            prompt_id=getattr(query.message, "message_id", None),
            **extra,
        )
        # Keep the existing photo-edit reply token so a swipe-reply still works.
        with self.handler._lock:
            edit_key = f"_edit_{wine_id}"
            existing = dict(self.handler.pending_store.get(edit_key) or {})
            existing.update({"wine_id": wine_id, "time": time.time()})
            if extra:
                existing.update(extra)
            else:
                existing.pop("return_to", None)
                existing.pop("page", None)
            self.handler.pending_store[edit_key] = existing
        await _safe_edit(
            query,
            t(loc, "fix.prompt.saved", name=html.escape(str(name), quote=False),
              wine_id=wine_id),
            parse_mode="HTML",
            reply_markup=self._cancel_markup(wine_id=wine_id),
        )

    async def start_scan(self, query, api, barcode: str) -> None:
        from integrations.telegram_bot import _safe_edit

        chat_id = str(getattr(query.message, "chat_id", "") or "")
        loc = self.locale(chat_id=chat_id)
        pending = self.handler._get_pending(api, barcode) if barcode else {}
        grok = dict(pending.get("grok_merged") or {})
        if not grok:
            card = dict(
                self.handler._label_cards.get(
                    self.handler._card_key(query.message),
                ) or {},
            )
            grok = dict(card.get("grok_data") or {})
            barcode = barcode or card.get("pending_key") or ""
        name = grok.get("name") or "that wine"
        await self.handler._nav().drop_pending(chat_id)
        self.set_session(
            chat_id,
            kind="scan",
            barcode=barcode,
            card_key=self.handler._card_key(query.message),
            household_id=getattr(api, "household_id", None),
            prompt_id=getattr(query.message, "message_id", None),
        )
        self._set_fix_prompt_open(api, barcode, True)
        await _safe_edit(
            query,
            t(loc, "fix.prompt.scan", name=html.escape(str(name), quote=False)),
            parse_mode="HTML",
            reply_markup=self._cancel_markup(barcode=barcode),
        )

    async def cancel(self, query, api) -> None:
        from integrations.telegram_bot import _parse_cb, _safe_edit

        chat_id = str(getattr(query.message, "chat_id", "") or "")
        loc = self.locale(chat_id=chat_id)
        button = _parse_cb(getattr(query, "data", "") or "")
        session = self.get_session(chat_id)
        self.clear_session(chat_id)
        if not session:
            self._release_scan_prompt(
                {
                    "kind": "scan",
                    "barcode": button.get("barcode") or "",
                    "household_id": getattr(api, "household_id", None),
                },
                api=api,
            )
            await _safe_edit(query, t(loc, "fix.expired"))
            return
        if session.get("kind") == "saved" and session.get("wine_id"):
            if await self._paint_return(query, api, session):
                return
            try:
                wine = api.get_wine_detail(session["wine_id"]) or {}
            except Exception:
                wine = {}
            if wine:
                text, keyboard = self.handler._build_detail_card(wine, api=api)
                await _safe_edit(query, text, parse_mode="HTML", reply_markup=keyboard)
                return
            await _safe_edit(query, t(loc, "fix.expired"))
            return
        barcode = session.get("barcode") or button.get("barcode") or ""
        pending = merge_deferred_refs(
            self.handler._get_pending(api, barcode) if barcode else {},
        )
        if barcode:
            self.handler._update_pending(
                api, barcode,
                grok_merged=pending.get("grok_merged") or {},
                deferred_refs=None,
                fix_prompt_open=False,
            )
        grok = dict(pending.get("grok_merged") or {})
        if grok and barcode:
            await self._rerender_scan(query, api, grok, barcode, kick_refs=False)
            return
        await _safe_edit(query, t(loc, "fix.expired"))

    async def save_preview(self, query, api) -> None:
        from integrations.telegram_bot import _parse_cb, _safe_edit

        chat_id = str(getattr(query.message, "chat_id", "") or "")
        loc = self.locale(chat_id=chat_id)
        button_id = _parse_cb(getattr(query, "data", "") or "").get("wine_id")
        session = self.get_session(chat_id)
        if not session or session.get("kind") != "saved":
            await _safe_edit(query, t(loc, "fix.already"))
            return
        wine_id = session.get("wine_id")
        if (
            button_id is not None and wine_id is not None
            and int(button_id) != int(wine_id)
        ):
            try:
                await query.answer(t(loc, "fix.already"))
            except Exception:
                pass
            return
        payload = dict(session.get("payload") or {})
        merged = dict(session.get("preview") or {})
        kind = session.get("preview_kind") or "fields"
        if not wine_id:
            await _safe_edit(query, t(loc, "fix.already"))
            return
        store = self.handler.pending_store
        claim_key = session_key(chat_id)
        try_claim = getattr(store, "try_claim", None)
        if callable(try_claim) and not try_claim(claim_key):
            await _safe_edit(query, t(loc, "fix.already"))
            return
        try:
            if payload:
                api.update_wine(wine_id, payload)
            if needs_reference_refresh(kind, session.get("current"), merged):
                self.handler._kick_enrich(
                    wine_id, chat_id, api, merged.get("name") or "",
                    force=(kind == "identity"),
                )
            return_session = {
                "return_to": session.get("return_to"),
                "page": session.get("page") or 0,
                "wine_id": wine_id,
            }
            self.clear_session(chat_id)
            wine = {}
            try:
                wine = api.get_wine_detail(wine_id) or {}
            except Exception:
                wine = {}
            header = t(loc, "fix.saved", name=html.escape(
                str((wine or {}).get("name") or merged.get("name") or "that wine"),
                quote=False,
            ))
            if await self._paint_return(
                query, api, return_session, header=header,
            ):
                pass
            elif wine:
                text, keyboard = self.handler._build_detail_card(wine, api=api)
                await _safe_edit(
                    query, f"{header}\n\n{text}",
                    parse_mode="HTML", reply_markup=keyboard,
                )
            else:
                await _safe_edit(query, header, parse_mode="HTML")
        except Exception as e:
            logger.warning("[fix] save failed: %s", e)
            release = getattr(store, "release_claim", None)
            if callable(release):
                release(claim_key)
            await _safe_edit(query, t(loc, "fix.save_failed"))
            return
        release = getattr(store, "release_claim", None)
        if callable(release):
            release(claim_key)

    async def on_text(self, update: Update, text: str) -> bool:
        chat_id = str(update.effective_chat.id)
        session = self.get_session(chat_id)
        if session is None:
            return False
        if len((text or "").strip()) < 2:
            loc = self.locale(update=update, text=text, chat_id=chat_id)
            await update.message.reply_text(t(loc, "fix.too_short"))
            return True
        api = self.handler._get_api(update)
        loc = self.locale(update=update, text=text, chat_id=chat_id)
        status = await update.message.reply_text(t(loc, "fix.looking"))
        current = await self._current_for(api, session)
        parsed = await self._parse(update, text, current)
        if not parsed:
            await status.edit_text(t(loc, "fix.parse_fail"))
            return True
        kind, merged = apply_correction(current, parsed)
        if session.get("kind") == "saved":
            payload = update_payload(merged, current, kind)
            if not payload:
                await status.edit_text(t(loc, "fix.no_change"))
                return True
            preview_fields = {
                "kind": "saved",
                "wine_id": session.get("wine_id"),
                "household_id": session.get("household_id"),
                "prompt_id": session.get("prompt_id"),
                "preview": merged,
                "payload": payload,
                "preview_kind": kind,
                "current": current,
            }
            if session.get("return_to") in DRANK_RETURN:
                preview_fields["return_to"] = session["return_to"]
                preview_fields["page"] = int(session.get("page") or 0)
            self.set_session(chat_id, **preview_fields)
            from integrations.telegram_bot import _grok_summary

            summary = _grok_summary(merged)
            await status.edit_text(
                t(loc, "fix.preview", summary=summary),
                parse_mode="HTML",
                reply_markup=self._preview_markup(session["wine_id"]),
            )
            return True
        await self._apply_scan(update, api, session, kind, merged, current, status)
        return True

    async def on_photo(self, update, photo_data: bytes) -> bool:
        """Unsolicited photo while a Fix details session is armed."""
        chat_id = str(update.effective_chat.id)
        session = self.get_session(chat_id)
        if session is None:
            return False
        if session.get("kind") == "saved" and session.get("wine_id"):
            wine_id = session["wine_id"]
            extra = {}
            if session.get("return_to") in DRANK_RETURN:
                extra["return_to"] = session["return_to"]
                extra["page"] = int(session.get("page") or 0)
            self.clear_session(chat_id)
            if extra:
                with self.handler._lock:
                    edit_key = f"_edit_{wine_id}"
                    existing = dict(self.handler.pending_store.get(edit_key) or {})
                    existing.update({"wine_id": wine_id, "time": time.time(), **extra})
                    self.handler.pending_store[edit_key] = existing
            await self.handler._handle_edit_photo(
                update, None, wine_id, photo_data,
            )
            return True
        if session.get("kind") != "scan":
            return False
        api = self.handler._get_api(update)
        loc = self.locale(update=update, chat_id=chat_id)
        barcode = session.get("barcode") or ""
        triage = getattr(self.handler, "_triage_callback", None)
        photo_cb = getattr(self.handler, "_photo_callback", None)
        if not triage and not photo_cb:
            await update.message.reply_text(t(loc, "fix.parse_fail"))
            return True
        status = await update.message.reply_text(t(loc, "fix.looking"))
        currency = self.handler._currency_for(update.effective_chat.id)
        country = self.handler._country_for(update.effective_chat.id)
        loop = asyncio.get_running_loop()
        data = None
        try:
            if triage is not None:
                data = await loop.run_in_executor(
                    None,
                    functools.partial(triage, photo_data, currency, country),
                )
            elif photo_cb is not None:
                data = await loop.run_in_executor(
                    None,
                    functools.partial(
                        photo_cb, barcode or "", photo_data, currency, country, None,
                    ),
                )
        except Exception as e:
            logger.warning("[fix] photo analyse failed: %s", e)
            data = None
        if not data or not data.get("name"):
            await status.edit_text(t(loc, "fix.parse_fail"))
            return True
        if data.get("type") not in (None, "label"):
            await status.edit_text(t(loc, "fix.parse_fail"))
            return True
        pending = self.handler._get_pending(api, barcode) if barcode else {}
        current = dict(pending.get("grok_merged") or {})
        kind, merged = apply_correction(current, {**data, "kind": "identity"})
        await self._apply_scan(update, api, session, kind, merged, current, status)
        return True

    async def _apply_scan(self, update, api, session, kind, merged, current, status):
        barcode = session.get("barcode") or ""
        pending = self.handler._get_pending(api, barcode) if barcode else {}
        grok = merge_into_grok(pending.get("grok_merged") or current, merged, kind)
        gen = int(pending.get("fix_generation") or 0) + 1
        photos = {}
        if pending.get("photo_front"):
            photos["photo_front"] = pending["photo_front"]
        if pending.get("photo_back"):
            photos["photo_back"] = pending["photo_back"]
        if pending.get("photo_data"):
            photos["photo_data"] = pending["photo_data"]
        fields = {
            "grok_merged": grok, "fix_generation": gen, "time": time.time(),
            "fix_prompt_open": False, "deferred_refs": None,
        }
        fields.update(photos)
        if barcode:
            if not self.handler._is_pending(api, barcode) and not pending:
                self.handler._create_pending(api, barcode)
            self.handler._update_pending(api, barcode, **fields)
        chat_id = str(update.effective_chat.id)
        card_key = session.get("card_key") or ""
        self.clear_session(chat_id)
        kick = needs_reference_refresh(kind, current, grok)
        painted = await self._rerender_scan(
            status, api, grok, barcode, kick_refs=kick, card_key=card_key,
        )
        if painted and status is not None and hasattr(status, "delete"):
            try:
                await status.delete()
            except Exception:
                pass

    async def _rerender_scan(self, status_or_query, api, grok, barcode, *,
                             kick_refs: bool, card_key: str = "") -> bool:
        from integrations.telegram_bot import _safe_edit

        status = status_or_query
        data = getattr(status, "data", None)
        if isinstance(data, str) and data.startswith("a:"):
            query = status
            class _Status:
                chat_id = getattr(query.message, "chat_id", None)
                message_id = getattr(query.message, "message_id", None)

                async def edit_text(self, *args, **kwargs):
                    return await _safe_edit(query, *args, **kwargs)

            status = _Status()
        used_original = False
        bot = getattr(getattr(self.handler, "_app", None), "bot", None)
        if card_key and bot is not None:
            cid, _, msg_id = str(card_key).partition(":")
            if cid and msg_id:
                class _Card:
                    def __init__(self):
                        self.chat_id = int(cid)
                        self.message_id = int(msg_id)

                    async def edit_text(self, *args, **kwargs):
                        return await bot.edit_message_text(
                            chat_id=self.chat_id, message_id=self.message_id,
                            *args, **kwargs,
                        )

                status = _Card()
                used_original = True
        if str(barcode).startswith("_"):
            await self.handler._handle_triage_label(
                status, grok, reuse_key=barcode, api=api,
                kick_refs=kick_refs, force_refs=kick_refs,
            )
        elif barcode:
            await self.handler._show_barcode_label_confirm(
                status, grok, barcode, api,
                kick_refs=kick_refs, force_refs=kick_refs,
            )
        else:
            from integrations.telegram_bot import LABEL_HEADER, _grok_summary

            await status.edit_text(
                LABEL_HEADER + _grok_summary(grok),
                parse_mode="HTML",
            )
        return used_original

    async def _current_for(self, api, session) -> dict:
        if session.get("kind") == "saved" and session.get("wine_id"):
            try:
                wine = await asyncio.get_running_loop().run_in_executor(
                    None, lambda: api.get_wine_detail(session["wine_id"]) or {},
                )
            except Exception:
                wine = {}
            return wine_as_current(wine)
        barcode = session.get("barcode") or ""
        pending = self.handler._get_pending(api, barcode) if barcode else {}
        return wine_as_current(pending.get("grok_merged") or {})

    async def _parse(self, update, text: str, current: dict) -> dict | None:
        chat_id = update.effective_chat.id
        currency = self.handler._currency_for(chat_id)
        country = self.handler._country_for(chat_id)
        callback = getattr(self.handler, "_correct_callback", None)
        loop = asyncio.get_running_loop()
        if callback is not None:
            try:
                return await loop.run_in_executor(
                    None,
                    functools.partial(
                        callback, text, current, currency, country,
                    ),
                )
            except TypeError:
                try:
                    return await loop.run_in_executor(
                        None,
                        functools.partial(callback, text, current),
                    )
                except Exception as e:
                    logger.warning("[fix] parse callback failed: %s", e)
            except Exception as e:
                logger.warning("[fix] parse callback failed: %s", e)
        identify = getattr(self.handler, "_identify_callback", None)
        if identify is None:
            return None
        wrong = current.get("name") or ""
        try:
            data = await loop.run_in_executor(
                None,
                functools.partial(
                    identify, text, wrong, currency, country, current,
                ),
            )
        except TypeError:
            try:
                data = await loop.run_in_executor(
                    None,
                    functools.partial(identify, text, wrong, currency, country),
                )
            except Exception as e:
                logger.warning("[fix] identify fallback failed: %s", e)
                return None
        except Exception as e:
            logger.warning("[fix] identify fallback failed: %s", e)
            return None
        if not data:
            return None
        data = dict(data)
        data.setdefault("kind", "identity")
        return data
