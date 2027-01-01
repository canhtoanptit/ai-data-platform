"""Locale and time-zone resolution, and the text catalogue (05 §2.2 step 4)."""

from pathlib import Path

import pytest
import yaml

from aep.common import i18n
from aep.common.i18n import (
    LOCALES_DIR,
    parse_accept_language,
    resolve_locale,
    resolve_timezone,
    t,
    valid_timezone,
)

pytestmark = pytest.mark.unit


def test_locale_resolution_order() -> None:
    # Body, then Accept-Language, then the preference, then the tenant's default (02 §5.1).
    assert resolve_locale("fr", "de", "es", "en") == "fr"
    assert resolve_locale(None, "de, en;q=0.5", "es", "en") == "de"
    assert resolve_locale(None, None, "es", "en") == "es"
    assert resolve_locale(None, None, None, "en") == "en"
    assert resolve_locale(None, "fr;q=0.2, de;q=0.9, *;q=0.1", None, "en") == "de"


def test_a_malformed_locale_is_skipped() -> None:
    assert resolve_locale("not a locale!", "<script>", "../../etc", "en") == "en"
    assert resolve_locale("en_US", None, "pt-BR", "en") == "pt-BR"
    assert parse_accept_language("x" * 600) == []
    assert parse_accept_language("en;q=abc, fr;q=0, de") == ["de"]


def test_invalid_timezone_falls_back() -> None:
    assert resolve_timezone("Asia/Ho_Chi_Minh", "UTC", "Europe/Paris") == "Asia/Ho_Chi_Minh"
    assert resolve_timezone("Mars/Olympus", None, "Europe/Paris") == "Europe/Paris"
    assert resolve_timezone(None, "Nowhere/Land", "Europe/Paris") == "Europe/Paris"
    assert resolve_timezone(None, None, "also/invalid") == "UTC"
    assert resolve_timezone("../../etc/passwd", None, "UTC") == "UTC"
    assert valid_timezone("x" * 100) is None


def test_missing_key_falls_back_to_english(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "en.yaml").write_text("greeting:\n  hello: 'Hello, {name}.'\n  bye: 'Bye.'\n")
    (tmp_path / "fr.yaml").write_text("greeting:\n  hello: 'Bonjour, {name}.'\n")
    monkeypatch.setattr(i18n, "LOCALES_DIR", tmp_path)
    i18n.reload_catalogues()
    try:
        assert t("greeting.hello", "fr", name="Sam") == "Bonjour, Sam."
        assert t("greeting.bye", "fr") == "Bye."  # not translated: English
        assert t("greeting.hello", "fr-CA", name="Sam") == "Bonjour, Sam."  # the primary subtag's file
        assert t("greeting.hello", "xx", name="Sam") == "Hello, Sam."  # no file at all
        with pytest.raises(LookupError):
            t("greeting.nothing", "fr")
    finally:
        monkeypatch.undo()
        i18n.reload_catalogues()


def test_a_locale_never_reaches_the_file_system_unchecked() -> None:
    i18n.reload_catalogues()
    assert t("refuse.unsupported", "../../etc/passwd") == t("refuse.unsupported", "en")


def test_refusal_key_exists_in_en_yaml() -> None:
    catalogue = yaml.safe_load((LOCALES_DIR / "en.yaml").read_text(encoding="utf-8"))
    assert isinstance(catalogue["refuse"]["unsupported"], str) and catalogue["refuse"]["unsupported"]
    assert t("refuse.unsupported", "en") == catalogue["refuse"]["unsupported"]
