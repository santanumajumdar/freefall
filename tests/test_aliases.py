"""Tests for built-in and custom instant open aliases."""

import pytest

from freefall import instant
from freefall.aliases import AliasError, Aliases


def test_builtin_aliases_resolve_fast():
    m = instant.match("open my gmail")
    assert m == instant.Intent("open", text="https://mail.google.com")
    m2 = instant.match("open my Gmail in Chrome")
    assert m2 == instant.Intent("open", text="https://mail.google.com")
    m3 = instant.match("open chatgpt.")
    assert m3 == instant.Intent("open", text="https://chatgpt.com")
    # Non-alias phrases like "open the file in Preview" still go to the planner.
    assert instant.match("open the file in Preview") is None


def test_custom_aliases_store_and_validation(tmp_path):
    store = Aliases.in_data_dir(tmp_path)
    k, v = store.add("my work board", "https://linear.app/team")
    assert k == "work board"
    assert v == "https://linear.app/team"
    assert store.effective()["work board"] == "https://linear.app/team"

    m = instant.match("open my work board", aliases=store.effective())
    assert m == instant.Intent("open", text="https://linear.app/team")

    with pytest.raises(AliasError):
        store.add("bad", "javascript:alert(1)")
    with pytest.raises(AliasError):
        store.add("bad2", "file:///etc/passwd")

    assert store.remove("work board") == "work board"
    assert "work board" not in store.custom()
