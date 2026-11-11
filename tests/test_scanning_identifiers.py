"""Identificadores fiscales: normalización y extracción desde payloads."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.services.scanning.identifiers import (
    IdentifierKind,
    best_candidate,
    classify,
    extract_candidates,
    is_valid_rif_check_digit,
    normalize_cedula,
    normalize_rif,
    rif_lookup_variants,
)


def test_normalize_rif_accepts_compact_and_dashed_forms() -> None:
    assert normalize_rif("J-12345678-3") == "J-12345678-3"
    assert normalize_rif("j123456783") == "J-12345678-3"
    assert normalize_rif("J 12345678 3") == "J-12345678-3"
    assert normalize_rif("J-1234-5678-3") == "J-12345678-3"


def test_normalize_rif_rejects_non_rif() -> None:
    assert normalize_rif("12345678") is None
    assert normalize_rif("J-1234567-3") is None
    assert normalize_rif("J-123456789-3") is None
    assert normalize_rif("") is None


def test_normalize_cedula_accepts_six_to_eight_digits() -> None:
    assert normalize_cedula("123456") == "123456"
    assert normalize_cedula("12345678") == "12345678"
    assert normalize_cedula("12.345.678") == "12345678"
    assert normalize_cedula("12345") is None
    assert normalize_cedula("123456789") is None


def test_classify_distinguishes_rif_from_cedula() -> None:
    assert classify("J-12345678-3") == ("J-12345678-3", IdentifierKind.RIF)
    assert classify("12345678") == ("12345678", IdentifierKind.CEDULA)
    assert classify("texto sin identificador") is None


def test_extract_candidates_from_plain_text() -> None:
    candidates = extract_candidates("J-12345678-3")
    assert len(candidates) == 1
    assert candidates[0].value == "J-12345678-3"
    assert candidates[0].kind is IdentifierKind.RIF


def test_extract_candidates_from_url_payload() -> None:
    payload = "https://www.seniat.gob.ve/constancia?rif=J123456783&tipo=R"
    candidates = extract_candidates(payload)
    assert candidates[0].value == "J-12345678-3"


def test_extract_candidates_prefers_rif_over_bare_digits() -> None:
    candidates = extract_candidates("rif: J123456783")
    assert candidates[0].kind is IdentifierKind.RIF
    # Los 8 dígitos del cuerpo no deben aparecer como cédula aparte.
    assert all(candidate.value != "12345678" for candidate in candidates)


def test_extract_candidates_reads_cedula_label() -> None:
    candidates = extract_candidates("CEDULA: 12345678")
    assert candidates[0].value == "12345678"
    assert candidates[0].kind is IdentifierKind.CEDULA


def test_extract_candidates_ignores_noise() -> None:
    assert extract_candidates("") == []
    assert extract_candidates("NOMBRE: JUAN PEREZ\nFECHA: 2026-08-17") == []


def test_extract_candidates_ignores_year_like_numbers() -> None:
    # "2026" tiene 4 dígitos: no es cédula.
    assert extract_candidates("emitido 2026") == []


def test_best_candidate_prefers_rif() -> None:
    candidates = extract_candidates("12345678 y J-12345678-3")
    best = best_candidate(candidates)
    assert best is not None
    assert best.kind is IdentifierKind.RIF


def test_rif_lookup_variants_cover_stored_formats() -> None:
    variants = rif_lookup_variants("J-12345678-3")
    assert "J-12345678-3" in variants
    assert "J123456783" in variants


def test_rif_check_digit_follows_seniat_modulo_eleven() -> None:
    # J + 12345678 -> digito verificador 4 (12 + 3,2,7,6,5,4,3,2 -> 150; 11-7).
    assert is_valid_rif_check_digit("J-12345678-4") is True
    assert is_valid_rif_check_digit("J-12345678-9") is False
    assert is_valid_rif_check_digit("G-20009048-0") is True
    assert is_valid_rif_check_digit("no-es-rif") is False


def test_rif_check_digit_of_unknown_prefix_cannot_be_verified() -> None:
    # Prefijo fuera del catalogo de la SENIAT: no se afirma nada.
    assert is_valid_rif_check_digit("Z-12345678-4") is False
