# ISSAI → Revora: compatibility note

## What is available

The clinic-side project in `revora_workspace/call-analysis` has a working
sequence: FFmpeg normalisation → `pipeline.stt.transcribe` (the
`alibiserikbay/kazakh-russian-mixed-stt` model trained partly on ISSAI corpus) →
`pipeline.diarize.run` (pyannote speaker diarization) →
`pipeline.merge.merge` → `service.analyzer.run`.

Kcell ingestion and the worker are in `service/kcell.py` and
`service/worker.py`; the service stores its own SQLite data. It is not wired to
Revora or its PostgreSQL queue.

## Compatibility

Revora currently does not depend on `torch`, `numpy`, `soundfile`,
`huggingface_hub`, or `pyannote.audio`. Those packages must not be added to the
web/API image blindly: model weights are large, pyannote models are gated, and
CPU inference is materially slower. FFmpeg is also required for the standalone
normalisation path.

The model card declares Apache-2.0 for the mixed STT model. pyannote model
terms and Hugging Face access approval must be retained separately. There is no
public ISSAI inference API or stable endpoint in the source project.

## Adapter prepared

`app.modules.ai.call_quality.issai_adapter.IssaiPipelineAdapter` is a pure
boundary. It accepts the existing STT, diarization, and merge callables and
returns a stable `IssaiResult` with timestamped segments. It does not import or
copy the standalone pipeline and it does not change production behavior yet.

The existing `/iaz/result` contract now preserves an optional `speaker` code on
each segment. The clinic worker sends the adapter result as JSON; Revora stores
it in the tenant-scoped `iaz_jobs.transcript` field and increments the agent's
completed counter. No audio or model weights cross the API boundary.

The local test uses synthetic transcript/utterance objects only. It verifies
mixed Russian/Kazakh text preservation, millisecond timestamp conversion, and
fail-closed behavior for an empty transcript. A second test verifies the result
round-trip through the `/iaz/result` service
contract and retention of the speaker code.

## Selected safe path and first E2E test

Keep the model runtime and gated Hugging Face access on the clinic computer.
The worker claims one job from `GET /iaz/claim`, downloads the recording from
the returned Kcell URL, runs the existing ISSAI pipeline locally, then submits
only `IazResultRequest` to `POST /iaz/result` with `text`, timestamped
`segments`, `speaker`, `engine`, and `engine_version`. Heartbeats remain on
`POST /iaz/heartbeat`. Render stores no audio or model weights.

First end-to-end test (synthetic audio/fixture, no external Kcell call):

1. Create a tenant-scoped `IazJob` in `queued` state and authenticate a test
   clinic worker with its agent token.
2. Claim the job, pass an existing allowed synthetic WAV through the ISSAI
   adapter, and submit the result callback.
3. Assert HTTP success, `iaz_jobs.status == done`, preserved `start_ms` /
   `end_ms` / `speaker`, `engine == issai`, and the agent `jobs_done` counter.
4. Assert a second callback is idempotent and a wrong-tenant job is rejected.

The current local service-level implementation of steps 2–3 is covered by
`test_issai_iaz_contract.py`; HTTP authentication and a real clinic fixture
remain unconfirmed until the worker is connected.
