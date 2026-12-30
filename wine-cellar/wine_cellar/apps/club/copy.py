"""EN/AF catalog for Celery DMs. Mirrors docs/wine-club/copy-catalog.md.

The scanner service has its own copy.py; gunicorn/celery must not import it.
Keep keys in sync when adding a server-sent club message.
"""

import html

MESSAGES = {
    "en": {
        "club.feed.opened": "{name} opened a {vintage} {wine}",
        "club.feed.opened_wine": "{name} opened a wine",
        "club.feed.opened_compact": "{name} opened {wine}",
        "club.vote.liked": "Liked it",
        "club.vote.disliked": "Didn't like it",
        "club.type.RE": "Red",
        "club.type.WH": "White",
        "club.type.RO": "Rosé",
        "club.type.SP": "Sparkling",
        "club.type.DE": "Dessert",
        "club.type.FO": "Fortified",
        "club.type.OR": "Orange",
        "club.feed.put_back": "{name} put the {vintage} {wine} back.",
        "club.feed.joined": "{name} joined",
        "club.hh.notice": (
            "Just so you know — this cellar is now shared\n"
            "inside a wine club.\n\n"
            "Only people in the club can see it, and only\n"
            "what the club allows. Whiney never shares a\n"
            "cellar any other way."
        ),
        "club.widen.body": (
            "{club} now shares the {level}.\n\n"
            "You already share a {old}. Stay to share the new level, or leave."
        ),
        "club.widen.stay": "Stay",
        "club.widen.leave": "Leave",
        "club.share.summary": "Type and count",
        "club.share.full": "Full cellar",
        "club.share.none": "Drink feed only",
        "club.end.ballot": (
            "{name} wants to end {club}.\n\n"
            "If everyone says yes, the club and its feed go away. "
            "If anyone says no, or doesn't reply in time, nothing changes."
        ),
        "club.end.yes": "Yes, end it",
        "club.end.no": "No, keep it",
        "club.end.status": (
            "Ending {club} — waiting on {n} votes.\n"
            "Yes: {yes_n} · No: {no_n}\n"
            "Waiting: {waiting}\n\n"
            "Closes {date} if not everyone has voted."
        ),
        "club.end.rejected": "{name} voted to keep {club}. The club stays.",
        "club.end.passed": "{club} has ended.",
        "club.end.expired": "Not everyone voted in time. {club} stays.",
        "club.end.cancelled": "Cancelled. {club} stays.",
        "club.end.cancel": "Cancel vote",
        "club.comment.btn": "Say something",
        "club.comment.more": "and {n} more",
        "club.thread.btn_reply": "Reply",
        "club.thread.btn_mute": "Mute thread",
        "club.thread.btn_unmute": "Unmute thread",
        "club.thread.about": "On: {line}",
        "club.thread.btn_view": "Thread ({n})",
        "club.thread.more": "+{n} more. Tap Thread to read them all.",
        "club.td.btn": "To-drink list",
        "club.ask.line": "{name} asks the club: {text}",
        "club.ask.sent_copy": "Sent to {club}: {text}",
        "club.rx.ping_ask": "{names} reacted {emojis} to your question",
        "club.rx.want_btn": "Want this",
        "club.rx.and": "and",
        "club.rx.others": "{n} others",
        "club.rx.ping": "{names} reacted {emojis} to your {wine}",
        "club.rx.want_it": "{names} saved it to their To-drink list",
        "club.rx.want_wine": "{names} saved your {wine} to their To-drink list",
        "club.to.running": (
            "{host} is running a taste-off: {title}. Score 1–5."
        ),
        "club.to.closed": "Tasting closed.",
        "club.to.score": "How was it? 1 (low) – 5 (high)",
        "club.to.n_scores": "{n} scores",
        "club.to.close": "Close tasting",
        "club.to.host_open": (
            "Scoring is open — score your own too. Close once everyone's scored."
        ),
        "club.to.reopen": "Reopen scoring",
        "club.global.kicked": "You've been removed from {name}.",
        "club.notify.head_quiet": "Good morning. Here is what you missed.",
        "club.notify.head_recap": "Your club recap.",
        "club.notify.replies": "{n} new replies on {line}",
        "club.notify.more": "+{n} more, open /club",
        "club.notify.tasteoff_open": "\U0001F3C6 Taste-off {title} is open",
        "club.notify.tasteoff_closed": "\U0001F3C6 Taste-off {title} has closed",
        "club.notify.crossing": (
            "{club} now has {n} members, so you'll get a daily recap "
            "instead of every bottle."
        ),
        "club.notify.btn_keep": "Keep every update",
        "club.notify.btn_recap": "Recap is fine",
        "club.notify.btn_score": "Score",
        "club.notify.btn_change": "Change",
        "club.notify.btn": "Notifications",
        "club.notify.quiet_line": "Quiet hours {span} ({city} time).",
        "club.global.frozen": "This club is paused.",
    },
    "af": {
        "club.feed.opened": "{name} het 'n {vintage} {wine} oopgemaak",
        "club.feed.opened_wine": "{name} het 'n wyn oopgemaak",
        "club.feed.opened_compact": "{name} het {wine} oopgemaak",
        "club.vote.liked": "Het daarvan gehou",
        "club.vote.disliked": "Het nie daarvan gehou nie",
        "club.type.RE": "Rooi",
        "club.type.WH": "Wit",
        "club.type.RO": "Rosé",
        "club.type.SP": "Vonkelwyn",
        "club.type.DE": "Nagereg",
        "club.type.FO": "Versterk",
        "club.type.OR": "Oranje",
        "club.feed.put_back": "{name} het die {vintage} {wine} teruggesit.",
        "club.feed.joined": "{name} het aangesluit",
        "club.hh.notice": (
            "Net gou — hierdie kelder word nou binne 'n\n"
            "wynklub gedeel.\n\n"
            "Net mense in die klub kan dit sien, en net\n"
            "wat die klub toelaat. Whiney deel nooit 'n\n"
            "kelder op 'n ander manier nie."
        ),
        "club.widen.body": (
            "{club} deel nou die {level}.\n\n"
            "Jy deel al 'n {old}. Bly om die nuwe vlak te deel, of loop."
        ),
        "club.widen.stay": "Bly",
        "club.widen.leave": "Loop",
        "club.share.summary": "Tipe en aantal",
        "club.share.full": "Vol kelder",
        "club.share.none": "Net die drink-lys",
        "club.end.ballot": (
            "{name} wil {club} beëindig.\n\n"
            "As almal ja sê, verdwyn die klub en sy aktiwiteit. "
            "As iemand nee sê, of nie betyds antwoord nie, verander niks."
        ),
        "club.end.yes": "Ja, beëindig dit",
        "club.end.no": "Nee, hou dit",
        "club.end.status": (
            "Beëindig {club} — wag op {n} stemme.\n"
            "Ja: {yes_n} · Nee: {no_n}\n"
            "Wag: {waiting}\n\n"
            "Sluit {date} as nie almal gestem het nie."
        ),
        "club.end.rejected": "{name} het gestem om {club} te hou. Die klub bly.",
        "club.end.passed": "{club} is beëindig.",
        "club.end.expired": "Nie almal het betyds gestem nie. {club} bly.",
        "club.end.cancelled": "Gekanselleer. {club} bly.",
        "club.end.cancel": "Kanselleer stemming",
        "club.comment.btn": "Sê iets",
        "club.comment.more": "en nog {n}",
        "club.thread.btn_reply": "Reply",
        "club.thread.btn_mute": "Mute thread",
        "club.thread.btn_unmute": "Unmute thread",
        "club.thread.about": "Oor: {line}",
        "club.thread.btn_view": "Thread ({n})",
        "club.thread.more": "+{n} meer. Tik Thread om almal te lees.",
        "club.td.btn": "To-drink-lys",
        "club.ask.line": "{name} vra die klub: {text}",
        "club.ask.sent_copy": "Gestuur na {club}: {text}",
        "club.rx.ping_ask": "{names} het {emojis} gestuur op jou vraag",
        "club.rx.want_btn": "Want this",
        "club.rx.and": "en",
        "club.rx.others": "{n} ander",
        "club.rx.ping": "{names} het {emojis} gestuur op jou {wine}",
        "club.rx.want_it": "{names} het dit op hul To-drink-lys gesit",
        "club.rx.want_wine": "{names} het jou {wine} op hul To-drink-lys gesit",
        "club.to.running": (
            "{host} hou 'n proe: {title}. Tel 1–5."
        ),
        "club.to.closed": "Proe is afgesluit.",
        "club.to.score": "Hoe was dit? 1 (swak) – 5 (sterk)",
        "club.to.n_scores": "{n} tellings",
        "club.to.close": "Sluit die proe",
        "club.to.host_open": (
            "Telling is oop — tel self ook. Sluit sodra almal getel het."
        ),
        "club.to.reopen": "Heropen telling",
        "club.global.kicked": "Jy is uit {name} verwyder.",
        "club.notify.head_quiet": "Goeie more. Hier is wat jy gemis het.",
        "club.notify.head_recap": "Jou klub-opsomming.",
        "club.notify.replies": "{n} nuwe antwoorde op {line}",
        "club.notify.more": "+{n} meer, maak /club oop",
        "club.notify.tasteoff_open": "\U0001F3C6 Proe-kompetisie {title} is oop",
        "club.notify.tasteoff_closed": "\U0001F3C6 Proe-kompetisie {title} het gesluit",
        "club.notify.crossing": (
            "{club} het nou {n} lede, so jy kry 'n daaglikse opsomming "
            "in plaas van elke bottel."
        ),
        "club.notify.btn_keep": "Keep every update",
        "club.notify.btn_recap": "Recap is fine",
        "club.notify.btn_score": "Score",
        "club.notify.btn_change": "Change",
        "club.notify.btn": "Notifications",
        "club.notify.quiet_line": "Stil ure {span} ({city}-tyd).",
        "club.global.frozen": "Hierdie klub is gepouseer.",
    },
}

VOTE_GLYPH = {"down": "\U0001F44E", "up": "\U0001F44D", "meh": ""}


def locale_for_user(user) -> str:
    settings = getattr(user, "user_settings", None)
    language = ""
    if settings is not None:
        language = getattr(settings, "language", "") or ""
    raw = str(language).strip().lower().replace("_", "-")
    if raw.startswith("af"):
        return "af"
    return "en"


def t(locale: str, key: str, **kwargs) -> str:
    loc = "af" if str(locale or "").lower().startswith("af") else "en"
    catalog = MESSAGES.get(loc) or MESSAGES["en"]
    template = catalog.get(key) or MESSAGES["en"].get(key) or key
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        return template


def wine_phrase(vintage, wine_name) -> str:
    name = (wine_name or "wine").strip() or "wine"
    if vintage:
        return f"{vintage} {name}"
    return name


def note_quote(note) -> str:
    """The member's own words as a quoted line (escaped), or ''."""
    note = " ".join(str(note or "").split())
    if not note:
        return ""
    return "\u201c" + html.escape(note) + "\u201d"


def opened_text(
    locale, actor_name, vintage, wine_name, vote="", note="", **extra,
) -> str:
    from wine_cellar.apps.club.opened import opened_text as _opened

    return _opened(
        locale, actor_name, vintage, wine_name, vote, note, **extra,
    )


def put_back_text(locale, actor_name, vintage, wine_name) -> str:
    phrase = wine_phrase(vintage, wine_name)
    body = t(
        locale, "club.feed.put_back",
        name=actor_name, vintage="", wine=phrase,
    )
    return " ".join(body.split())


def comment_card_text(
    locale, actor_name, vintage, wine_name, vote, comments, note="", **extra,
) -> str:
    """Opened card plus up to 5 escaped comments. `comments` is [(name, text), ...]."""
    from wine_cellar.apps.club.opened import comment_card_text as _card

    return _card(
        locale, actor_name, vintage, wine_name, vote, comments, note=note, **extra,
    )


def trophy_text(locale, title, rankings) -> str:
    lines = [f"\U0001F3C6 {html.escape(title or '')}", ""]
    for index, row in enumerate(rankings or [], 1):
        average = row.get("average")
        avg_s = f"{average:.1f}" if isinstance(average, (int, float)) else "—"
        n = row.get("n") or 0
        label = html.escape(row.get("label") or "")
        scores = t(locale, "club.to.n_scores", n=n)
        lines.append(f"{index}. {label} — {avg_s} ({scores})")
    return "\n".join(lines)
