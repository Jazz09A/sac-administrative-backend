"""
Servicio de escaneo: resuelve el identificador leído contra la base de datos.

La "validación atómica" del plan de arquitectura se cumple aquí: el mismo
ciclo que extrae el identificador (de un código 2D decodificado en el
dispositivo o de una lectura OCR) lo cruza contra los registros y devuelve la
confirmación o negación de acceso. No hay una segunda ida al servidor.

Reglas de decisión:

- El identificador debe ser una cédula o un RIF con formato válido.
- Si el contribuyente existe, el acceso se autoriza y se devuelven sus datos.
- Si no existe, el acceso **no** se bloquea: la garita crea la ficha al
  registrar el ingreso (igual que ya hace ``POST /visits/`` con la cédula).
  La respuesta lo marca como ``unregistered_identifier`` para que la interfaz
  lo advierta.
- Un RIF cuyo dígito verificador no cuadra es casi siempre una lectura
  equivocada: se marca ``invalid_check_digit`` y no se autoriza.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from src.core.config import get_settings
from src.domain.repositories.contributor_repository import ContributorRepository
from src.domain.repositories.fiscal_repository import FiscalRepository
from src.infrastructure.postgres.contributor_postgres_repository import (
    PostgresContributorRepository,
)
from src.infrastructure.postgres.fiscal_postgres_repository import PostgresFiscalRepository
from src.models.contributor import Contributor

from .identifiers import (
    IdentifierCandidate,
    IdentifierKind,
    best_candidate,
    extract_candidates,
    is_valid_rif_check_digit,
    normalize_cedula,
    normalize_rif,
    rif_lookup_variants,
)
from .ocr import (
    OcrEngine,
    OcrEngineUnavailable,
    OcrReading,
    WordOcrEngine,
    build_ocr_engine,
)
from .preprocessing import CardPrepared, ImageDecodeError, prepare_card_for_ocr, prepare_for_ocr
from .venezuela import (
    CedulaCandidate,
    cedula_lookup_variants,
    extract_cedula_candidates,
    extract_cedula_candidates_from_text,
)


class ScanSource(str, Enum):
    """De dónde salió el identificador."""

    CODE_2D = "code2d"
    OCR = "ocr"
    MANUAL = "manual"


class ScanOutcome(str, Enum):
    """Motivo de la decisión de acceso."""

    REGISTERED_CONTRIBUTOR = "registered_contributor"
    UNREGISTERED_IDENTIFIER = "unregistered_identifier"
    FISCAL_OFFICER = "fiscal_officer"
    INVALID_IDENTIFIER = "invalid_identifier"
    INVALID_CHECK_DIGIT = "invalid_check_digit"
    NOT_FOUND = "not_found"
    LOW_CONFIDENCE = "low_confidence"
    OCR_UNAVAILABLE = "ocr_unavailable"
    IMAGE_UNREADABLE = "image_unreadable"


@dataclass
class ScanContributor:
    """Datos públicos del contribuyente que casó con el identificador."""

    id: int
    cedula: str | None = None
    rif: str | None = None
    name: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "cedula": self.cedula,
            "rif": self.rif,
            "name": self.name,
        }


@dataclass
class IdCardScan:
    """Resultado de la extracción del anverso de la cédula venezolana."""

    normalized: str
    formatted: str
    nationality: str
    digits: str
    warnings: list[str] = field(default_factory=list)
    candidates: list[dict[str, object]] = field(default_factory=list)
    frames_processed: int = 0
    frames_agreed: int = 1

    def as_dict(self) -> dict[str, object]:
        return {
            "normalized": self.normalized,
            "formatted": self.formatted,
            "nationality": self.nationality or None,
            "digits": self.digits,
            "warnings": self.warnings,
            "candidates": self.candidates,
            "frames_processed": self.frames_processed,
            "frames_agreed": self.frames_agreed,
        }


@dataclass
class ScanDecision:
    """Decisión de acceso para un identificador escaneado."""

    allow: bool
    outcome: ScanOutcome
    identifier: str | None = None
    identifier_kind: IdentifierKind = IdentifierKind.UNKNOWN
    source: ScanSource = ScanSource.MANUAL
    confidence: float | None = None
    contributor: ScanContributor | None = None
    fiscal_officer: bool = False
    readings: list[OcrReading] = field(default_factory=list)
    id_card: IdCardScan | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "allow": self.allow,
            "outcome": self.outcome.value,
            "identifier": self.identifier,
            "identifier_kind": self.identifier_kind.value,
            "source": self.source.value,
            "confidence": self.confidence,
            "contributor": self.contributor.as_dict() if self.contributor else None,
            "fiscal_officer": self.fiscal_officer,
            "readings": [reading.as_dict() for reading in self.readings],
            "id_card": self.id_card.as_dict() if self.id_card else None,
        }


class ScanService:
    """Fachada del módulo de escaneo."""

    def __init__(
        self,
        db: AsyncSession,
        engine: OcrEngine | None = None,
        *,
        contributor_repo: ContributorRepository | None = None,
        fiscal_repo: FiscalRepository | None = None,
    ) -> None:
        self.db = db
        self.contributor_repo = contributor_repo or PostgresContributorRepository(db)
        self.fiscal_repo = fiscal_repo or PostgresFiscalRepository(db)
        self._engine = engine
        self._engine_resolved = engine is not None

    # -- motor de OCR ------------------------------------------------------------

    @property
    def engine(self) -> OcrEngine | None:
        if not self._engine_resolved:
            self._engine = build_ocr_engine()
            self._engine_resolved = True
        return self._engine

    def capabilities(self) -> dict[str, object]:
        """Estado del módulo para que la interfaz sepa qué puede ofrecer."""
        enabled = get_settings().SCAN_ENABLED
        engine = self.engine if enabled else None
        return {
            "enabled": enabled,
            "ocr_available": engine is not None,
            "ocr_engine": engine.name if engine else None,
            "code2d_client_side": enabled,
            "max_upload_bytes": self._max_upload_bytes(),
            "max_frames": self._max_frames(),
        }

    @staticmethod
    def _max_upload_bytes() -> int:
        return get_settings().SCAN_MAX_UPLOAD_BYTES

    @staticmethod
    def _max_frames() -> int:
        return get_settings().SCAN_MAX_FRAMES

    # -- resolución --------------------------------------------------------------

    async def resolve_identifier(
        self,
        *,
        identifier: str,
        source: ScanSource = ScanSource.MANUAL,
        confidence: float | None = None,
        preferred_kind: IdentifierKind | None = None,
    ) -> ScanDecision:
        """Cruza un identificador ya conocido contra la base de datos."""
        candidates = extract_candidates(identifier, origin=source.value)
        if not candidates:
            normalized_cedula = normalize_cedula(identifier)
            if normalized_cedula:
                candidates = [
                    IdentifierCandidate(
                        value=normalized_cedula,
                        kind=IdentifierKind.CEDULA,
                        origin=source.value,
                    )
                ]
            else:
                return ScanDecision(
                    allow=False,
                    outcome=ScanOutcome.INVALID_IDENTIFIER,
                    source=source,
                    confidence=confidence,
                )

        candidate = self._pick_candidate(candidates, preferred_kind)
        if candidate is None:
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.INVALID_IDENTIFIER,
                source=source,
                confidence=confidence,
            )

        return await self._decide(
            value=candidate.value,
            kind=candidate.kind,
            source=source,
            confidence=confidence,
        )

    @staticmethod
    def _pick_candidate(
        candidates: list[IdentifierCandidate],
        preferred_kind: IdentifierKind | None,
    ) -> IdentifierCandidate | None:
        """
        Elige el candidato a resolver.

        Si el operador (o el cliente) declaró el tipo de documento, se respeta:
        un RIF declarado gana sobre una cédula suelta, y al revés.
        """
        if not candidates:
            return None
        if preferred_kind is not None:
            for candidate in candidates:
                if candidate.kind is preferred_kind:
                    return candidate
        return best_candidate(candidates)

    async def _decide(
        self,
        *,
        value: str,
        kind: IdentifierKind,
        source: ScanSource,
        confidence: float | None,
        nationality: str = "",
    ) -> ScanDecision:
        contributor = await self._find_contributor(value, kind, nationality)
        fiscal_officer = await self._is_fiscal_officer(value, kind)
        check_digit_ok = is_valid_rif_check_digit(value) if kind is IdentifierKind.RIF else True

        if contributor is not None and contributor.id is not None:
            outcome = (
                ScanOutcome.FISCAL_OFFICER if fiscal_officer else ScanOutcome.REGISTERED_CONTRIBUTOR
            )
            return ScanDecision(
                allow=True,
                outcome=outcome,
                identifier=value,
                identifier_kind=kind,
                source=source,
                confidence=confidence,
                contributor=ScanContributor(
                    id=contributor.id,
                    cedula=contributor.cedula,
                    rif=contributor.rif,
                    name=contributor.name,
                ),
                fiscal_officer=fiscal_officer,
            )

        # No hay ficha registrada para este identificador.
        if source is ScanSource.OCR:
            # Una lectura optica sin coincidencia es probablemente una lectura
            # mal hecha: se niega el acceso y el operador reintenta o escribe
            # la cedula a mano (el flujo que ya existe en /gate).
            outcome = (
                ScanOutcome.INVALID_CHECK_DIGIT
                if not check_digit_ok
                else ScanOutcome.UNREGISTERED_IDENTIFIER
            )
            return ScanDecision(
                allow=False,
                outcome=outcome,
                identifier=value,
                identifier_kind=kind,
                source=source,
                confidence=confidence,
                fiscal_officer=fiscal_officer,
            )

        # Codigo 2D o captura manual: el identificador es exacto. Si el
        # contribuyente todavia no tiene ficha, la garita la crea al registrar
        # el ingreso (igual que hace POST /visits/ con la cedula).
        return ScanDecision(
            allow=True,
            outcome=ScanOutcome.UNREGISTERED_IDENTIFIER,
            identifier=value,
            identifier_kind=kind,
            source=source,
            confidence=confidence,
            fiscal_officer=fiscal_officer,
        )

    async def _find_contributor(
        self, value: str, kind: IdentifierKind, nationality: str = ""
    ) -> Contributor | None:
        if kind is IdentifierKind.CEDULA:
            # La ficha guarda la cedula verbatim: puede estar con prefijo
            # V-/E- o solo en digitos. Se prueban todas las variantes.
            for variant in cedula_lookup_variants(value, nationality):
                contributor = await self.contributor_repo.get_by_cedula(variant)
                if contributor is not None:
                    return contributor
            return None

        canonical = normalize_rif(value)
        if not canonical:
            return None

        # El RIF puede estar guardado con o sin guiones: se prueban las variantes.
        variants = rif_lookup_variants(canonical)
        if not variants:
            return None
        for variant in variants:
            contributor = await self.contributor_repo.get_by_rif(variant)
            if contributor is not None:
                return contributor
        return None

    async def _is_fiscal_officer(self, value: str, kind: IdentifierKind) -> bool:
        """¿La cédula leída pertenece a un funcionario de la SENIAT?"""
        if kind is not IdentifierKind.CEDULA:
            return False
        return await self.fiscal_repo.get_by_person_id(int(value)) is not None

    # -- lectura de imagen --------------------------------------------------------

    async def read_image(
        self,
        *,
        image_bytes: bytes,
        source: ScanSource = ScanSource.OCR,
    ) -> ScanDecision:
        """Limpia, lee y resuelve la imagen en un solo ciclo."""
        engine = self.engine
        if engine is None:
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.OCR_UNAVAILABLE,
                source=source,
            )

        try:
            _, variants = prepare_for_ocr(image_bytes)
        except ImageDecodeError:
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.IMAGE_UNREADABLE,
                source=source,
            )

        settings = get_settings()
        psm_modes = tuple(
            int(part) for part in settings.SCAN_OCR_PSM.split(",") if part.strip().isdigit()
        ) or (6, 11)
        min_confidence = settings.SCAN_MIN_CONFIDENCE

        readings: list[OcrReading] = []
        allowed: ScanDecision | None = None
        denied: ScanDecision | None = None
        low_confidence_identifier: str | None = None

        try:
            for variant in variants:
                variant_readings = await run_in_threadpool(
                    engine.read,
                    variant,
                    whitelist=settings.SCAN_OCR_WHITELIST,
                    lang=settings.SCAN_OCR_LANG,
                    psm_modes=psm_modes,
                )
                readings.extend(variant_readings)

                for reading in variant_readings:
                    candidate = best_candidate(
                        extract_candidates(reading.text, origin=source.value)
                    )
                    if candidate is None:
                        continue

                    if reading.confidence < min_confidence:
                        # Habia un identificador pero la lectura no era confiable.
                        if low_confidence_identifier is None:
                            low_confidence_identifier = candidate.value
                        continue

                    decision = await self._decide(
                        value=candidate.value,
                        kind=candidate.kind,
                        source=source,
                        confidence=reading.confidence,
                    )
                    if decision.allow:
                        if allowed is None or (decision.confidence or 0) > (
                            allowed.confidence or 0
                        ):
                            allowed = decision
                    elif denied is None or (decision.confidence or 0) > (denied.confidence or 0):
                        denied = decision

                if allowed is not None:
                    # Ya hay un identificador que resuelve contra la base:
                    # no hace falta seguir leyendo el resto de variantes.
                    break
        except OcrEngineUnavailable:
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.OCR_UNAVAILABLE,
                source=source,
            )

        readings.sort(key=lambda reading: reading.confidence, reverse=True)

        if allowed is not None:
            allowed.readings = readings
            return allowed

        if denied is not None:
            denied.readings = readings
            return denied

        if low_confidence_identifier is not None:
            # Habia un identificador, pero la confianza no daba para usarlo.
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.LOW_CONFIDENCE,
                identifier=low_confidence_identifier,
                source=source,
                confidence=readings[0].confidence if readings else None,
                readings=readings,
            )

        if not readings:
            # El motor no devolvio ninguna lectura.
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.NOT_FOUND,
                source=source,
                readings=[],
            )

        # Hubo texto, pero ninguno era un identificador fiscal.
        top = readings[0]
        return ScanDecision(
            allow=False,
            outcome=ScanOutcome.INVALID_IDENTIFIER,
            source=source,
            confidence=top.confidence,
            readings=readings,
        )

    # -- lectura de la cedula completa (ráfaga 1..N) ------------------------------

    async def _extract_card_candidates(
        self, engine: OcrEngine, card: CardPrepared
    ) -> tuple[list[CedulaCandidate], str | None, float | None]:
        """
        Candidatos a cédula de un fotograma ya preprocesado.

        Devuelve (candidatos, texto_de_evidencia, confianza_media). Motores
        con ``read_words`` alimentan el extractor por anclas con posiciones;
        los demás solo aportan texto libre.
        """
        settings = get_settings()
        candidates: list[CedulaCandidate] = []
        text_parts: list[str] = []
        confidences: list[float] = []

        if isinstance(engine, WordOcrEngine):
            card_size = (card.gray.shape[1], card.gray.shape[0])
            words = await run_in_threadpool(
                engine.read_words,
                card.gray,
                whitelist=settings.SCAN_OCR_WHITELIST,
                lang=settings.SCAN_OCR_LANG,
                psm_modes=(11,),
            )
            candidates.extend(extract_cedula_candidates(words, image_size=card_size))
            if words:
                text_parts.append(" ".join(word.text for word in words))
                confidences.extend(word.confidence for word in words)

            roi_size = (card.roi_number.shape[1], card.roi_number.shape[0])
            roi_words = await run_in_threadpool(
                engine.read_words,
                card.roi_number,
                whitelist=settings.SCAN_OCR_WHITELIST,
                lang=settings.SCAN_OCR_LANG,
                psm_modes=(11,),
            )
            candidates.extend(
                extract_cedula_candidates(
                    roi_words, image_size=roi_size, source_region="number_roi"
                )
            )
            if roi_words:
                text_parts.append(" ".join(word.text for word in roi_words))
                confidences.extend(word.confidence for word in roi_words)
        else:
            # Motor sin posiciones: texto libre sobre las variantes binarizadas.
            for variant in card.variants:
                variant_readings = await run_in_threadpool(
                    engine.read,
                    variant,
                    whitelist=settings.SCAN_OCR_WHITELIST,
                    lang=settings.SCAN_OCR_LANG,
                    psm_modes=(6, 11),
                )
                for reading in variant_readings:
                    candidates.extend(
                        extract_cedula_candidates_from_text(reading.text, engine=reading.engine)
                    )
                    if reading.text:
                        text_parts.append(reading.text)
                        confidences.append(reading.confidence)

        evidence = " | ".join(part for part in text_parts if part) or None
        average = sum(confidences) / len(confidences) if confidences else None
        return candidates, evidence, average

    async def read_images(
        self,
        *,
        image_bytes_list: list[bytes],
        source: ScanSource = ScanSource.OCR,
    ) -> ScanDecision:
        """
        Lee una ráfaga de 1..N fotogramas de la cédula completa.

        La ráfaga mejora la lectura: el mismo número detectado en varios
        fotogramas es un consenso fuerte. Si ningún fotograma produce un
        candidato de cédula, se recae en el pipeline de franja (el mismo que
        lee certificados), fotograma a fotograma.
        """
        engine = self.engine
        if engine is None:
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.OCR_UNAVAILABLE,
                source=source,
            )

        settings = get_settings()
        frames = list(image_bytes_list)[: settings.SCAN_MAX_FRAMES]
        if not frames:
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.IMAGE_UNREADABLE,
                source=source,
            )

        best_by_normalized: dict[str, CedulaCandidate] = {}
        frames_seen: dict[str, set[int]] = {}
        readings: list[OcrReading] = []
        processed = 0

        try:
            for index, data in enumerate(frames):
                try:
                    card = await run_in_threadpool(prepare_card_for_ocr, data)
                except ImageDecodeError:
                    continue
                processed += 1
                candidates, evidence, average = await self._extract_card_candidates(engine, card)
                if evidence:
                    readings.append(
                        OcrReading(
                            text=evidence,
                            confidence=average or 0.0,
                            engine=engine.name,
                        )
                    )
                for candidate in candidates:
                    frames_seen.setdefault(candidate.normalized, set()).add(index)
                    previous = best_by_normalized.get(candidate.normalized)
                    if previous is None or candidate.score > previous.score:
                        best_by_normalized[candidate.normalized] = candidate
        except OcrEngineUnavailable:
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.OCR_UNAVAILABLE,
                source=source,
            )

        readings.sort(key=lambda reading: reading.confidence, reverse=True)

        if processed == 0:
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.IMAGE_UNREADABLE,
                source=source,
                readings=readings,
            )

        winner: CedulaCandidate | None = None
        effective = 0.0
        if best_by_normalized:
            winner, effective = self._consensus(best_by_normalized, frames_seen)

        # Un candidato con letra V/E es una señal fuerte de cédula: decide ya.
        if winner is not None and winner.nationality:
            return await self._decide_card(
                winner, effective, best_by_normalized, frames_seen, processed, readings, source
            )

        # Sin letra clara, el pipeline de franja decide primero: así un
        # certificado RIF escaneado por este endpoint nunca se confunde con
        # una cédula sin prefijo.
        denied: ScanDecision | None = None
        for data in frames:
            decision = await self.read_image(image_bytes=data, source=source)
            if decision.allow:
                return decision
            if denied is None or (decision.identifier is not None and denied.identifier is None):
                denied = decision
        if denied is not None and denied.identifier is not None:
            denied.readings = readings + denied.readings
            return denied

        # Último recurso: la tarjeta dio candidatos sin letra (el prefijo se
        # perdió con el reflejo o el motor no lo leyó).
        if winner is not None:
            return await self._decide_card(
                winner, effective, best_by_normalized, frames_seen, processed, readings, source
            )
        if denied is not None:
            denied.readings = readings + denied.readings
            return denied
        return ScanDecision(
            allow=False,
            outcome=ScanOutcome.NOT_FOUND,
            source=source,
            readings=readings,
        )

    async def _decide_card(
        self,
        winner: CedulaCandidate,
        effective: float,
        best_by_normalized: dict[str, CedulaCandidate],
        frames_seen: dict[str, set[int]],
        processed: int,
        readings: list[OcrReading],
        source: ScanSource,
    ) -> ScanDecision:
        """Resuelve el candidato ganador de cédula contra la base de datos."""
        id_card = self._id_card_result(winner, best_by_normalized, frames_seen, processed)
        if effective < get_settings().SCAN_MIN_CONFIDENCE:
            return ScanDecision(
                allow=False,
                outcome=ScanOutcome.LOW_CONFIDENCE,
                identifier=winner.digits,
                identifier_kind=IdentifierKind.CEDULA,
                source=source,
                confidence=round(effective, 4),
                readings=readings,
                id_card=id_card,
            )
        decision = await self._decide(
            value=winner.digits,
            kind=IdentifierKind.CEDULA,
            source=source,
            confidence=round(effective, 4),
            nationality=winner.nationality,
        )
        decision.id_card = id_card
        decision.readings = readings + decision.readings
        return decision

    @staticmethod
    def _consensus(
        best_by_normalized: dict[str, CedulaCandidate],
        frames_seen: dict[str, set[int]],
    ) -> tuple[CedulaCandidate, float]:
        """
        Elige el candidato ganador y su confianza efectiva.

        El mismo número visto en varios fotogramas es un consenso: suma un
        bono por fotograma extra (tope 1.0).
        """
        winner: CedulaCandidate | None = None
        effective = 0.0
        for normalized, candidate in best_by_normalized.items():
            frames = len(frames_seen.get(normalized, ()))
            score = min(1.0, candidate.score + 0.15 * max(0, frames - 1))
            if winner is None or score > effective:
                winner = candidate
                effective = score
        assert winner is not None
        return winner, effective

    @staticmethod
    def _id_card_result(
        winner: CedulaCandidate,
        best_by_normalized: dict[str, CedulaCandidate],
        frames_seen: dict[str, set[int]],
        processed: int,
    ) -> IdCardScan:
        ranked = sorted(
            best_by_normalized.values(), key=lambda candidate: candidate.score, reverse=True
        )[:5]
        return IdCardScan(
            normalized=winner.normalized,
            formatted=winner.formatted,
            nationality=winner.nationality,
            digits=winner.digits,
            warnings=list(winner.warnings),
            candidates=[candidate.as_dict() for candidate in ranked],
            frames_processed=processed,
            frames_agreed=len(frames_seen.get(winner.normalized, ())),
        )
