"""Synthetic translation boundary tests; the real model smoke test is opt-in."""

from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json
import os
import sys
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from nura_ambient import translation as tx


class _Ids(list):
    def tolist(self):
        return list(self)


def _translator_with_test_runtime():
    # Private test double; never offered as an application backend.
    translator = object.__new__(tx.LocalTranslator)
    translator._inference_lock = Lock()
    translator._torch = SimpleNamespace(inference_mode=nullcontext)
    tokenizer = Mock(return_value={"input_ids": [_Ids([4, 20, 2])]})
    tokenizer.unk_token_id = 3
    tokenizer.eos_token_id = 2
    tokenizer.get_lang_id.return_value = 91
    tokenizer.decode.return_value = "Bonjou, se yon tès."
    translator._tokenizer = tokenizer
    translator._model = Mock()
    translator._model.generate.return_value = [_Ids([2, 91, 87, 8, 2])]
    return translator


def _request(text="Hello, this is a test.", source="en", target="ht", confirmed=True):
    return tx.TranslationRequest(text, source, target, confirmed)


def _virtual_model():
    directory = MagicMock(spec=Path)
    directory.is_absolute.return_value = True
    directory.is_symlink.return_value = False
    directory.resolve.return_value = directory
    files = {}
    pin = {name: tx._PUBLISHER_SHA256.get(name, "a" * 64) for name in tx.MODEL_ASSETS}
    manifest_bytes = json.dumps({
        "model_id": tx.MODEL_ID, "revision": tx.MODEL_REVISION, "files": pin,
    }).encode("utf-8")
    for name in (*tx.MODEL_ASSETS, "model-lock.json"):
        files[name] = Mock(spec=Path)
        files[name].name = name
        files[name].is_symlink.return_value = False
        files[name].is_file.return_value = True
    files["model-lock.json"].stat.return_value.st_size = len(manifest_bytes)
    files["model-lock.json"].read_bytes.return_value = manifest_bytes
    directory.__truediv__.side_effect = files.__getitem__
    directory.iterdir.return_value = files.values()
    return directory, files, pin, sha256(manifest_bytes).hexdigest()


class TranslationContractTests(unittest.TestCase):
    def test_off_by_default_and_without_an_implicit_model(self):
        with patch.object(tx, "verify_model_directory") as verify:
            self.assertIsNone(tx.create_local_translator())
            with self.assertRaises(tx.TranslationUnavailable):
                tx.create_local_translator(enabled=True)
            verify.assert_not_called()

    def test_verified_bundle_covers_every_asset_and_refuses_tampering(self):
        directory, _files, pin, digest = _virtual_model()
        with patch.object(tx, "_sha256_file", side_effect=lambda asset: pin[asset.name]):
            self.assertIs(tx.verify_model_directory(directory, digest), directory)
            with self.assertRaisesRegex(tx.TranslationUnavailable, "manifest"):
                tx.verify_model_directory(directory, "0" * 64)
        with patch.object(tx, "_sha256_file", return_value="0" * 64):
            with self.assertRaisesRegex(tx.TranslationUnavailable, "asset"):
                tx.verify_model_directory(directory, digest)

    def test_rejects_symlink_and_non_safetensors_assets(self):
        directory, files, pin, digest = _virtual_model()
        with patch.object(tx, "_sha256_file", side_effect=lambda asset: pin[asset.name]):
            files["model.safetensors"].is_symlink.return_value = True
            with self.assertRaisesRegex(tx.TranslationUnavailable, "asset"):
                tx.verify_model_directory(directory, digest)
            files["model.safetensors"].is_symlink.return_value = False
            directory.iterdir.return_value = [
                *files.values(), SimpleNamespace(name="pytorch_model.bin"),
            ]
            with self.assertRaisesRegex(tx.TranslationUnavailable, "unexpected"):
                tx.verify_model_directory(directory, digest)

    def test_real_sha256_hashes_bytes_in_stream(self):
        payload = b"a" * (1024 * 1024 + 2)
        path = Mock(spec=Path)
        path.open.return_value = BytesIO(payload)
        self.assertEqual(tx._sha256_file(path), sha256(payload).hexdigest())
        path.open.assert_called_once_with("rb")

    def test_rejects_unsupported_unconfirmed_and_unusable_inputs(self):
        translator = _translator_with_test_runtime()
        for request in (
            _request(confirmed=False), _request(source="unknown"), _request(target="de"),
            _request(source="es", target="ht"),
            _request(source="ht", target="ht"), _request(text="  "), _request(text="42"),
            _request(text="a" * 3001),
        ):
            with self.subTest(request=request), self.assertRaises(tx.TranslationError):
                translator.translate(request)
        translator._tokenizer.assert_not_called()
        translator._model.generate.assert_not_called()

    def test_configured_english_hub_checks_all_twelve_directions(self):
        translator = _translator_with_test_runtime()
        for language in ("es", "ht", "ar", "fr", "ru", "hi"):
            for source, target in (("en", language), (language, "en")):
                with self.subTest(source=source, target=target):
                    draft = translator.translate(_request(source=source, target=target))
                    self.assertEqual((draft.source_language, draft.target_language), (source, target))
                    self.assertEqual(translator._tokenizer.src_lang, source)
                    translator._tokenizer.get_lang_id.assert_called_with(target)
                    self.assertTrue(draft.requires_human_review)
        self.assertEqual(translator._model.generate.call_count, 12)

    def test_runtime_loader_is_local_and_safetensors_only(self):
        tokenizer_cls = Mock()
        model_cls = Mock()
        torch = SimpleNamespace(inference_mode=nullcontext)
        runtime = SimpleNamespace(
            M2M100Tokenizer=tokenizer_cls,
            M2M100ForConditionalGeneration=model_cls,
        )
        with patch.object(tx, "verify_model_directory", return_value=Path("/owned-model")), (
            patch.dict(sys.modules, {"torch": torch, "transformers": runtime})
        ):
            tx.create_local_translator(enabled=True, directory=Path("/owned-model"))
        tokenizer_cls.from_pretrained.assert_called_once_with(
            "/owned-model", local_files_only=True,
        )
        model_cls.from_pretrained.assert_called_once_with(
            "/owned-model", local_files_only=True, use_safetensors=True,
        )
        model_cls.from_pretrained.return_value.to.assert_called_once_with("cpu")

    def test_translation_preserves_original_and_verifies_generation_path(self):
        translator = _translator_with_test_runtime()
        request = _request("  Hello, this is a test.  ")
        result = translator.translate(request)
        self.assertEqual(result.original, request.original)
        self.assertEqual(result.translation, "Bonjou, se yon tès.")
        self.assertEqual((result.source_language, result.target_language), ("en", "ht"))
        self.assertTrue(result.requires_human_review)
        self.assertEqual(result.status, "unreviewed_translation_draft")
        self.assertEqual(result.model_revision, tx.MODEL_REVISION)
        self.assertNotIn(result.original.strip(), repr(result))
        self.assertNotIn(result.translation, repr(result))
        self.assertEqual(translator._tokenizer.src_lang, "en")
        translator._tokenizer.get_lang_id.assert_called_once_with("ht")
        translator._tokenizer.assert_called_once_with(
            request.original, return_tensors="pt", truncation=False
        )
        call = translator._model.generate.call_args.kwargs
        self.assertEqual(call["forced_bos_token_id"], 91)
        self.assertIsNone(call["forced_eos_token_id"])
        self.assertFalse(call["do_sample"])

    def test_no_generation_from_unknown_or_oversized_source(self):
        translator = _translator_with_test_runtime()
        for ids in (_Ids([4, 3, 2]), _Ids([4] * 513)):
            translator._tokenizer.return_value = {"input_ids": [ids]}
            with self.assertRaisesRegex(tx.TranslationError, "too long|unknown"):
                translator.translate(_request())
        translator._model.generate.assert_not_called()

    def test_refuses_unfinished_unknown_and_capped_outputs(self):
        translator = _translator_with_test_runtime()
        for ids in (
            _Ids([2, 91, 8, 4]), _Ids([2, 91, 3, 2]), _Ids([2, 91]),
            _Ids([2, 91] + [8] * 510 + [2]),
        ):
            translator._model.generate.return_value = [ids]
            with self.assertRaisesRegex(tx.TranslationError, "did not complete"):
                translator.translate(_request())
        translator._tokenizer.decode.assert_not_called()

    def test_runtime_error_returns_no_draft_or_transcript_in_an_error(self):
        translator = _translator_with_test_runtime()
        translator._model.generate.side_effect = RuntimeError("Private synthetic text")
        with self.assertRaisesRegex(tx.TranslationUnavailable, "^Local translation inference failed"):
            translator.translate(_request())


class GenuineLocalModelSmoke(unittest.TestCase):
    @unittest.skipUnless(
        os.getenv("NURA_TRANSLATION_SMOKE_DIR") and os.getenv("NURA_TRANSLATION_LOCK_SHA256"),
        "requires operator-provisioned pinned model and optional CPU runtime",
    )
    def test_synthetic_english_and_haitian_creole_round_trip(self):
        translator = tx.create_local_translator(
            enabled=True, directory=Path(os.environ["NURA_TRANSLATION_SMOKE_DIR"]),
            manifest_sha256=os.environ["NURA_TRANSLATION_LOCK_SHA256"],
        )
        self.assertIsNotNone(translator)
        original = "Good morning. I am going to the market today."
        forward = translator.translate(_request(original, "en", "ht"))
        self.assertNotEqual(forward.translation.casefold(), original.casefold())
        self.assertTrue(forward.requires_human_review)
        # A separate synthetic reference sentence avoids treating a machine
        # output as a confirmed source and checks both generation directions.
        creole = "Bonjou. Mwen pral nan mache a jodi a."
        backward = translator.translate(_request(creole, "ht", "en"))
        self.assertNotEqual(backward.translation.casefold(), creole.casefold())
        self.assertTrue(backward.requires_human_review)
