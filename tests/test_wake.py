"""Tests for local hands-free wake-word extraction."""

from freefall.audio.wake import extract_command


def test_wake_word_variants_and_stripping():
    assert extract_command("Hey Freefall, open my gmail") == (True, "open my gmail")
    assert extract_command("hey free fall: scroll down") == (True, "scroll down")
    assert extract_command("Freefall open Safari") == (True, "open Safari")
    assert extract_command("Hey Freefall") == (True, "")
    assert extract_command("what time is it") == (False, "")
    assert extract_command("what time is it", follow_up_active=True) == (True, "what time is it")
    # Prefix must stop on a word boundary, not inside another word.
    assert extract_command("freefalling down") == (False, "")
