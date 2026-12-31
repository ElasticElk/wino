"""Scanner-side compact opened-wine feed lines."""

from integrations.club_opened import compact_opened_text, opened_detail_line, wine_title


def test_compact_feed_line_matches_the_two_line_form():
    line = compact_opened_text("en", {
        "actor_name": "a member",
        "wine_name": "Shiraz Estate Wine",
        "producer": "Mischa",
        "vintage": 2021,
        "wine_type": "RE",
        "grapes": ["Shiraz"],
        "region": "Wellington",
        "country": "ZA",
        "vote": "up",
    })
    parts = line.split("\n")
    assert parts[0] == (
        "\U0001F377 a member opened <b>Mischa Shiraz Estate Wine 2021</b> 👍"
    )
    assert parts[1] == "Red · Wellington, South Africa"


def test_put_back_stays_on_the_old_sentence():
    line = compact_opened_text("en", {
        "actor_name": "a member",
        "wine_name": "Syrah",
        "vintage": 2019,
        "retracted": True,
    })
    assert "put" in line.lower()
    assert "<b>" not in line


def test_user_text_is_escaped():
    line = compact_opened_text("en", {
        "actor_name": "A <b>member",
        "wine_name": "Syrah <i>",
        "producer": "Mischa",
        "vintage": 2021,
        "vote": "down",
    })
    assert "&lt;b&gt;" in line
    assert "&lt;i&gt;" in line
    assert "<b>Mischa" in line  # title wrap
    assert "👎" in line


def test_detail_and_title_helpers_match_django():
    title = wine_title("Mischa", "Shiraz Estate Wine", 2021)
    assert title == "Mischa Shiraz Estate Wine 2021"
    assert opened_detail_line(
        title, wine_type="RE", grapes=["Shiraz"],
        region="Wellington", country="ZA",
    ) == "Red · Wellington, South Africa"


def test_afrikaans_compact_line_uses_afrikaans_type():
    line = compact_opened_text("af", {
        "actor_name": "a member",
        "wine_name": "Shiraz Estate Wine",
        "producer": "Mischa",
        "vintage": 2021,
        "wine_type": "RE",
        "region": "Wellington",
        "country": "ZA",
    })
    assert "Rooi" in line
    assert "Red" not in line
