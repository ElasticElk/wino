"""Richer label description: tasting notes, difference, drink/pair."""

from integrations.grok_vision import (
    DESCRIPTION_STYLE,
    build_correction_prompt,
    build_identify_hint_prompt,
    build_identity_prompt,
    build_label_prompt,
    build_triage_prompt,
)


def test_every_label_prompt_uses_the_approved_description_style():
    style = DESCRIPTION_STYLE
    assert "3-4 short sentences" in style
    assert "250-350" in style
    assert "never invent facts about this particular wine" in style
    assert "Do not list dishes in description" in style
    assert "Cabernet Franc" in style
    assert "food_pairings is a separate field" in style
    label = build_label_prompt("ZAR", "ZA")
    triage = build_triage_prompt("ZAR", "ZA")
    hint = build_identify_hint_prompt("Mischa Shiraz", "Wrong", "ZAR", "ZA")
    fix = build_correction_prompt("it's a 2021 shiraz", {"name": "X"}, "ZAR", "ZA")
    for prompt in (label, triage, hint, fix, style):
        assert "3-4 short sentences" in prompt or "tasting notes" in prompt.lower()
        assert "food_pairings" in prompt or "Do not list dishes" in prompt
    assert "what makes this grape, style or region different" in style
    identity = build_identity_prompt()
    assert "tasting notes" in identity.lower() or "Do not add tasting notes" in identity
    assert "critic_score" not in identity
    assert '"name"' in identity and '"producer"' in identity
    assert '"grape_variety"' in identity and '"region"' in identity
    assert "maker's name is visible" in identity
