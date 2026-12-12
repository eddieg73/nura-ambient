# Local transcript translation (synthetic evaluation only)

This adds a text-to-text library adapter, not speaker diarization, language
detection, streaming translation, or a clinical interpreter. It is not called
by the server or client. The default factory returns no adapter and never
loads a model. The opt-in factory requires an absolute local model path and a
separately reviewed manifest SHA-256.

## Model and asset pin

- [Meta M2M100 418M](https://huggingface.co/facebook/m2m100_418M/blob/1fa802356610a66e78d152c9f4a16206f88315e5/README.md), MIT, revision
  `1fa802356610a66e78d152c9f4a16206f88315e5`. Its model card lists all seven requested languages: English (`en`), Spanish
  (`es`), Haitian Creole (`ht`), Arabic (`ar`), French (`fr`), Russian
  (`ru`), and Hindi (`hi`). For this draft, require English as either
  source or target. The 12 directions are unit-tested for language routing,
  not verified for real inference, translation quality, or clinical use.
- The adapter accepts only the
  [pinned SafeTensors weights](https://huggingface.co/facebook/m2m100_418M/blob/1fa802356610a66e78d152c9f4a16206f88315e5/model.safetensors)
  and the pinned [SentencePiece model](https://huggingface.co/facebook/m2m100_418M/blob/1fa802356610a66e78d152c9f4a16206f88315e5/sentencepiece.bpe.model),
  independently verified against the upstream-published SHA-256 strings.
  It refuses pickle weights, missing/extra files, symlinked assets and tampering.
- In an approved **synthetic-only** environment, provision exact-revision files
  from the [pinned upstream tree](https://huggingface.co/facebook/m2m100_418M/tree/1fa802356610a66e78d152c9f4a16206f88315e5).
  Stage just the seven filenames below, as regular files in an operator-owned,
  read-only directory not writable by the service or request users. Do not
  place downloads, caches, or credentials in that directory. The model is
  about 1.94 GB; no external downloads occur at runtime.
- Create `model-lock.json` from the independently reviewed copy of the seven
  files. Set each mapping value to that file's lowercase SHA-256, and store
  the manifest file's SHA-256 in separate trusted operator configuration.
  Do not compute the expected manifest digest from the runtime directory on
  launch, and do not publish your path or config in app logs. Example shape
  (all values marked `<sha256>` must be actual digests):

```json
{
  "model_id": "facebook/m2m100_418M",
  "revision": "1fa802356610a66e78d152c9f4a16206f88315e5",
  "files": {
    "config.json": "<sha256>",
    "generation_config.json": "<sha256>",
    "model.safetensors": "<sha256>",
    "sentencepiece.bpe.model": "<sha256>",
    "special_tokens_map.json": "<sha256>",
    "tokenizer_config.json": "<sha256>",
    "vocab.json": "<sha256>"
  }
}
```

The optional `translation` Python extra is not a base-service requirement.
The model and tokenizer are loaded from the verified directory with
`local_files_only=True`; the model is SafeTensors-only and CPU-only. There is
no downloader, API key, network client, fallback, persistence or PHI path.
Block network egress in the synthetic evaluation runtime as a second boundary.

## Input and output

Pass one short text segment and distinct explicit source and target language
codes. The source must be confirmed by a human; never set `source_confirmed`
merely because an ASR model guessed a language. Do not send code-switched,
partially inaudible, or uncertain segments. Oversized, empty, and unsupported
inputs or unknown tokens are rejected. Partial/unusable generations yield no
translation. Lexical accuracy, negation, numbers, and doses are not validated
by the adapter's structural checks.

Return the unchanged original and an **unreviewed translation draft**
side-by-side. No automatic copy, overwrite, patient advice, memory indexing,
or medical-record write. This is not qualified to interpret for a patient,
supply a clinical note, or decide a treatment.

## Test commands

```sh
# Standard library only. An optional real-model test skips by default.
PYTHONPATH=src python -m unittest discover -s tests -p 'test_translation.py' -v
# Genuine synthetic smoke, only after the optional CPU runtime and a pinned
# model directory are approved and available, and with network egress blocked:
PYTHONPATH=src NURA_TRANSLATION_SMOKE_DIR=/absolute/reviewed/assets \
  NURA_TRANSLATION_LOCK_SHA256='<independently reviewed manifest hash>' \
  python -m unittest discover -s tests -p 'test_translation.py' -v
```

The real-model smoke checks English↔Haitian Creole text generation on synthetic
sentences. It does not validate translation quality. Before any integration:
verify the installed dependencies/assets and network-denied inference, test
all seven languages in both directions with English with bilingual human reviewers (especially negations,
numbers, units, medications, names, and mixed speech), measure CPU and memory
on the target, and prove authorization, participant consent, retention,
deletion, and clinician approval. Nothing in this experiment exposes an
endpoint or authorizes real recordings.

## Validation ledger

- Base `b88043eae988deeb46d1e7116a7374f08dff43e9`, 2026-12-12:
  11 standard-library synthetic adapter contract tests passed using the exact
  source in a read-only test environment. Genuine model smoke skipped:
  no provisioned model or Transformers/Torch runtime available. Full
  pre-existing pytest suite not run in that environment. No real network
  request from the adapter, active audio, patient data, or deployment.
