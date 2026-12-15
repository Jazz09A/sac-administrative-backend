"""Extractor del número de la cédula venezolana (anverso, SAIME)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.services.scanning.ocr.base import OcrWord
from src.services.scanning.venezuela import (
    cedula_lookup_variants,
    extract_cedula_candidates,
    extract_cedula_candidates_from_text,
    format_cedula,
    normalize_cedula_doc,
)


def _word(text: str, box=(100, 100, 200, 40), confidence=0.9) -> OcrWord:
    return OcrWord(text=text, confidence=confidence, box=box, engine="fake")


# -- normalización y formato ---------------------------------------------------


def test_normalize_cedula_doc_accepts_known_shapes() -> None:
    assert normalize_cedula_doc("V-12.345.678") == ("V", "12345678")
    assert normalize_cedula_doc("E81234567") == ("E", "81234567")
    assert normalize_cedula_doc("v 1.234.567") == ("V", "1234567")
    assert normalize_cedula_doc("12345678") == ("", "12345678")


def test_normalize_cedula_doc_rejects_non_cedula_shapes() -> None:
    assert normalize_cedula_doc("J-12345678-9") is None
    assert normalize_cedula_doc("1234") is None
    assert normalize_cedula_doc("1234567890") is None
    assert normalize_cedula_doc("") is None


def test_format_cedula_groups_three_digits() -> None:
    assert format_cedula("V", "12345678") == "V-12.345.678"
    assert format_cedula("E", "8123456") == "E-8.123.456"
    assert format_cedula("", "1234567") == "1.234.567"


def test_cedula_lookup_variants_cover_verbatim_storage() -> None:
    assert cedula_lookup_variants("12345678", "V") == [
        "12345678",
        "V12345678",
        "V-12345678",
        "V-12.345.678",
    ]
    assert cedula_lookup_variants("12345678", "") == ["12345678"]


# -- extracción con posiciones ---------------------------------------------------


def _card_words() -> list[OcrWord]:
    return [
        _word("REPUBLICA", (60, 30, 220, 30)),
        _word("BOLIVARIANA", (290, 30, 280, 30)),
        _word("DE", (580, 30, 60, 30)),
        _word("VENEZUELA", (650, 30, 250, 30)),
        _word("CEDULA", (60, 70, 180, 30)),
        _word("DE", (250, 70, 60, 30)),
        _word("IDENTIDAD", (320, 70, 260, 30)),
        _word("V-12.345.678", (1100, 80, 380, 60), confidence=0.95),
        _word("APELLIDOS", (60, 400, 220, 30)),
        _word("NOMBRES", (60, 440, 200, 30)),
        _word("FECHA", (60, 600, 140, 30)),
        _word("DE", (210, 600, 60, 30)),
        _word("NACIMIENTO", (280, 600, 260, 30)),
        _word("15.03.1985", (600, 600, 240, 30)),
    ]


def test_extracts_the_number_with_its_nationality_letter() -> None:
    candidates = extract_cedula_candidates(_card_words(), image_size=(1600, 1010))
    assert candidates
    winner = candidates[0]
    assert winner.digits == "12345678"
    assert winner.nationality == "V"
    assert winner.normalized == "V12345678"
    assert winner.formatted == "V-12.345.678"
    assert winner.warnings == ()


def test_dates_are_not_cedula_candidates() -> None:
    candidates = extract_cedula_candidates(_card_words(), image_size=(1600, 1010))
    assert all(candidate.digits != "15031985" for candidate in candidates)


def test_letter_separated_from_digits_still_extracts() -> None:
    words = [
        _word("SAIME", (700, 30, 160, 30)),
        _word("V-", (1050, 90, 60, 50), confidence=0.8),
        _word("12.345.678", (1120, 90, 340, 50), confidence=0.9),
    ]
    candidates = extract_cedula_candidates(words, image_size=(1600, 1010))
    assert candidates
    assert candidates[0].normalized == "V12345678"


def test_unusual_length_is_flagged_as_warning() -> None:
    words = [
        _word("CEDULA DE IDENTIDAD", (60, 60, 400, 40)),
        _word("V-12345", (1100, 80, 300, 60)),
    ]
    candidates = extract_cedula_candidates(words, image_size=(1600, 1010))
    assert candidates
    assert "unusual_length" in candidates[0].warnings


def test_missing_nationality_is_flagged() -> None:
    words = [
        _word("CEDULA DE IDENTIDAD", (60, 60, 400, 40)),
        _word("12345678", (1100, 80, 300, 60)),
    ]
    candidates = extract_cedula_candidates(words, image_size=(1600, 1010))
    assert candidates
    assert candidates[0].nationality == ""
    assert "missing_nationality" in candidates[0].warnings


def test_numbers_near_exclusion_labels_are_penalized() -> None:
    words = [
        _word("CEDULA DE IDENTIDAD", (60, 60, 400, 40)),
        _word("V-12.345.678", (1100, 80, 380, 60), confidence=0.9),
        _word("SERIE", (60, 600, 120, 30)),
        _word("87654321", (220, 600, 240, 30), confidence=0.9),
    ]
    candidates = extract_cedula_candidates(words, image_size=(1600, 1010))
    by_digits = {candidate.digits: candidate for candidate in candidates}
    assert by_digits["12345678"].score > by_digits["87654321"].score


def test_a_rif_is_not_read_as_a_cedula_candidate_with_letter() -> None:
    words = [_word("J-12345678-4", (100, 100, 400, 50))]
    candidates = extract_cedula_candidates(words, image_size=(1600, 1010))
    assert all(candidate.nationality == "" for candidate in candidates)


# -- extracción de texto libre ---------------------------------------------------


def test_text_extraction_finds_the_lettered_number() -> None:
    candidates = extract_cedula_candidates_from_text(
        "REPUBLICA BOLIVARIANA DE VENEZUELA CEDULA DE IDENTIDAD V-12.345.678 PEREZ JUAN"
    )
    assert candidates
    assert candidates[0].normalized == "V12345678"
    assert candidates[0].formatted == "V-12.345.678"


def test_text_extraction_skips_dates_and_rifs() -> None:
    candidates = extract_cedula_candidates_from_text(
        "FECHA DE NACIMIENTO 15.03.1985 RIF J-12345678-4"
    )
    assert all(candidate.digits != "15031985" for candidate in candidates)
    assert all(candidate.nationality in {"V", "E", ""} for candidate in candidates)
    assert all(
        candidate.digits != "12345678" or candidate.nationality == "" for candidate in candidates
    )
