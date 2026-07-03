from __future__ import annotations

import os
from pathlib import Path

TRANSLATION_DIR = Path("models") / "argos-translate"
os.environ.setdefault("ARGOS_PACKAGES_DIR", str((TRANSLATION_DIR / "packages").resolve()))
os.environ.setdefault("XDG_CACHE_HOME", str((TRANSLATION_DIR / "cache").resolve()))
os.environ.setdefault("ARGOS_DEVICE_TYPE", "cpu")
os.environ.setdefault("ARGOS_INTER_THREADS", "1")
os.environ.setdefault("ARGOS_INTRA_THREADS", "1")
os.environ.setdefault("ARGOS_BEAM_SIZE", "1")

TARGET_LANGUAGES = {
    "Off": None,
    "Chinese": "zh",
    "English": "en",
    "Hindi": "hi",
    "Spanish": "es",
}

LANGUAGE_NAMES = {
    "en": "English",
    "zh": "Chinese",
    "hi": "Hindi",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "ja": "Japanese",
    "ko": "Korean",
}


def language_name(code: str | None) -> str:
    if not code:
        return "Auto"
    return LANGUAGE_NAMES.get(code, code)


class LocalTranslator:
    def __init__(self, status_callback=None) -> None:
        self.status_callback = status_callback
        self._checked_pairs: set[tuple[str, str]] = set()

    def translate(self, text: str, from_code: str | None, to_code: str | None) -> str | None:
        if not text.strip() or not from_code or not to_code or from_code == to_code:
            return None

        import argostranslate.translate as translate

        self._ensure_pair(from_code, to_code)
        translated = translate.translate(text, from_code, to_code)
        if translated == text and from_code != "en" and to_code != "en":
            self._ensure_pair(from_code, "en")
            self._ensure_pair("en", to_code)
            translated = translate.translate(translate.translate(text, from_code, "en"), "en", to_code)
        return translated.strip() or None

    def _ensure_pair(self, from_code: str, to_code: str) -> None:
        pair = (from_code, to_code)
        if pair in self._checked_pairs:
            return

        import argostranslate.package as package
        import argostranslate.translate as translate

        if self._has_pair(from_code, to_code):
            self._checked_pairs.add(pair)
            return

        self._status(f"Downloading translation {from_code}->{to_code}")
        TRANSLATION_DIR.mkdir(parents=True, exist_ok=True)
        package.update_package_index()
        installed = package.install_package_for_language_pair(from_code, to_code)
        translate.load_installed_languages()
        if not installed and not self._has_pair(from_code, to_code):
            raise RuntimeError(f"No local translation package available for {from_code}->{to_code}")
        self._checked_pairs.add(pair)

    @staticmethod
    def _has_pair(from_code: str, to_code: str) -> bool:
        import argostranslate.translate as translate

        from_lang = translate.get_language_from_code(from_code)
        if from_lang is None:
            return False
        return any(translation.to_lang.code == to_code for translation in from_lang.translations_from)

    def _status(self, message: str) -> None:
        if self.status_callback is not None:
            self.status_callback(message)

