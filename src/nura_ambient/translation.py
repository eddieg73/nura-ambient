"""Opt-in local translation for human review; intentionally has no API route."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path
import re
from threading import Lock
from typing import Any

MODEL_ID = "facebook/m2m100_418M"
MODEL_REVISION = "1fa802356610a66e78d152c9f4a16206f88315e5"
MODEL_ASSETS = frozenset({
    "config.json",
    "generation_config.json",
    "model.safetensors",
    "sentencepiece.bpe.model",
    "special_tokens_map.json",
    "tokenizer_config.json",
    "vocab.json",
})
# Publisher digests at MODEL_REVISION, independent of the operator manifest.
_PUBLISHER_SHA256 = {
    "model.safetensors": (
        "c061a21eec15453944783ceb4a13a216477dd4765c98fac10811818adf994968"
    ),
    "sentencepiece.bpe.model": (
        "d8f7c76ed2a5e0822be39f0a4f95a55eb19c78f4593ce609e2edbc2aea4d380a"
    ),
}
_LANGUAGES = frozenset({"en", "es", "ht", "ar", "fr", "ru", "hi"})
_MAX_CHARS = 3000
_MAX_INPUT_TOKENS = 512
_MAX_NEW_TOKENS = 512
_SHA256 = re.compile(r"[0-9a-f]{64}")
_PHASE_DRAFT = "unreviewed_translation_draft"


class TranslationError(Exception):
    """An input or generation cannot safely produce a complete draft."""


class TranslationUnavailable(TranslationError):
    """Local model is absent, untrusted, or not ready."""


@dataclass(frozen=True)
class TranslationRequest:
    # Avoid exposing transcript text in incidental repr/logs.
    original: str = field(repr=False)
    source_language: str
    target_language: str
    # True only after a human confirms the whole segment uses the source
    # language. No guessing on code-switching or uncertain recognition.
    source_confirmed: bool = False


@dataclass(frozen=True)
class TranslationDraft:
    original: str = field(repr=False)
    translation: str = field(repr=False)
    source_language: str
    target_language: str
    status: str = field(default=_PHASE_DRAFT, init=False)
    requires_human_review: bool = field(default=True, init=False)
    model_id: str = field(default=MODEL_ID, init=False)
    model_revision: str = field(default=MODEL_REVISION, init=False)


def _sha256_file(path: Path) -> str:
    with path.open("rb") as data:
        digest = sha256()
        for chunk in iter(lambda: data.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def verify_model_directory(directory: Path, manifest_sha256: str) -> Path:
    """Admit only the reviewed local bundle, checked before runtime imports.

    The operator-provisioned directory must remain read-only while in use.
    """
    if (
        not directory.is_absolute()
        or not isinstance(manifest_sha256, str)
        or not _SHA256.fullmatch(manifest_sha256)
        or directory.is_symlink()
    ):
        raise TranslationUnavailable("A pinned absolute local model directory is required.")
    try:
        path = directory.resolve(strict=True)
        if {entry.name for entry in path.iterdir()} != MODEL_ASSETS | {"model-lock.json"}:
            raise TranslationUnavailable("Local model bundle has missing or unexpected files.")
        manifest = path / "model-lock.json"
        if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 8192:
            raise TranslationUnavailable("Local model manifest is invalid.")
        manifest_bytes = manifest.read_bytes()
        if sha256(manifest_bytes).hexdigest() != manifest_sha256:
            raise TranslationUnavailable("Local model manifest has an unexpected digest.")
        lock = json.loads(manifest_bytes)
        if not isinstance(lock, dict) or (
            lock.get("model_id") != MODEL_ID or lock.get("revision") != MODEL_REVISION
        ):
            raise TranslationUnavailable("Local model revision does not match the pin.")
        digests = lock.get("files")
        if not isinstance(digests, dict) or set(digests) != MODEL_ASSETS:
            raise TranslationUnavailable("Local model manifest does not cover all assets.")
        for name, expected in digests.items():
            asset = path / name
            if (
                not isinstance(expected, str)
                or not _SHA256.fullmatch(expected)
                or (name in _PUBLISHER_SHA256 and _PUBLISHER_SHA256[name] != expected)
                or asset.is_symlink()
                or not asset.is_file()
                or _sha256_file(asset) != expected
            ):
                raise TranslationUnavailable("Local model asset verification failed.")
        return path
    except (OSError, ValueError, RecursionError):
        raise TranslationUnavailable("Local model files are missing or unreadable.") from None


def _validate(request: TranslationRequest) -> None:
    source, target = request.source_language, request.target_language
    if not isinstance(source, str) or not isinstance(target, str):
        raise TranslationError("Explicit source and target language codes are required.")
    if source not in _LANGUAGES or target not in _LANGUAGES or source == target:
        raise TranslationError("Unsupported or identical source and target languages.")
    if "en" not in (source, target):
        raise TranslationError("This evaluation requires an English source or target.")
    if request.source_confirmed is not True:
        raise TranslationError("Confirm the segment's source language before translation.")
    text = request.original
    if (
        not isinstance(text, str)
        or not text.strip()
        or len(text) > _MAX_CHARS
        or not any(char.isalpha() for char in text)
        or any(0xD800 <= ord(char) <= 0xDFFF for char in text)
    ):
        raise TranslationError("Provide one short, non-empty text segment for review.")


class LocalTranslator:
    """CPU-only M2M100 inference. Does not persist or replace the transcript."""

    def __init__(self, directory: Path, manifest_sha256: str) -> None:
        bundle = verify_model_directory(directory, manifest_sha256)
        try:
            import torch
            from transformers import M2M100ForConditionalGeneration, M2M100Tokenizer

            self._torch: Any = torch
            self._tokenizer = M2M100Tokenizer.from_pretrained(
                str(bundle), local_files_only=True
            )
            self._model = M2M100ForConditionalGeneration.from_pretrained(
                str(bundle), local_files_only=True, use_safetensors=True
            ).to("cpu").eval()
        except Exception:
            raise TranslationUnavailable("Local translation runtime failed to load.") from None
        # Source-language assignment mutates the shared tokenizer.
        self._inference_lock = Lock()

    def translate(self, request: TranslationRequest) -> TranslationDraft:
        _validate(request)
        try:
            with self._inference_lock, self._torch.inference_mode():
                tokenizer = self._tokenizer
                tokenizer.src_lang = request.source_language
                encoded = tokenizer(request.original, return_tensors="pt", truncation=False)
                ids = encoded["input_ids"][0].tolist()
                if len(ids) > _MAX_INPUT_TOKENS or tokenizer.unk_token_id in ids:
                    raise TranslationError("The source is too long or contains unknown tokens.")
                generated = self._model.generate(
                    **encoded,
                    forced_bos_token_id=tokenizer.get_lang_id(request.target_language),
                    forced_eos_token_id=None,
                    num_beams=4,
                    do_sample=False,
                    max_new_tokens=_MAX_NEW_TOKENS,
                )[0].tolist()
                # M2M100 starts generation with EOS as its decoder start token.
                # Require a completion EOS after that, not a forced token at the cap.
                if (
                    len(generated) < 4
                    or len(generated) - 1 >= _MAX_NEW_TOKENS
                    or generated[-1] != tokenizer.eos_token_id
                    or tokenizer.unk_token_id in generated
                ):
                    raise TranslationError("Local translation did not complete reliably.")
                translated = tokenizer.decode(generated, skip_special_tokens=True).strip()
                if not translated or not any(char.isalpha() for char in translated):
                    raise TranslationError("Local translation did not produce usable text.")
        except TranslationError:
            raise
        except Exception:
            raise TranslationUnavailable("Local translation inference failed.") from None
        return TranslationDraft(
            request.original, translated, request.source_language, request.target_language
        )


def create_local_translator(
    *, enabled: bool = False, directory: Path | None = None, manifest_sha256: str = ""
) -> LocalTranslator | None:
    """Off until explicitly configured; no default model, downloader, or fallback."""
    if not enabled:
        return None
    if directory is None:
        raise TranslationUnavailable("Local translation model is not configured.")
    return LocalTranslator(directory, manifest_sha256)
