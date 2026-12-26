"""Tests for the audio API: model routing, TTS extras and speech helpers."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from litegm.audio import (
    AUDIO_STATUS,
    SPEECH_FORMATS,
    _audio_extra,
    _atempo_filter,
    _resolve_audio_model,
    _resolve_speech_model,
)
from litegm.errors import UnsupportedParameterError, ValidationError
from litegm.requests import GenerationRequest, resolve_duration, validate_request
from litegm.workflow import (
    audio_input_node_ids,
    compile_workflow,
    extra_inject_values,
    inject_values,
    wire_audio,
)

ACE_ALIASES = ("ace-music-flash", "ace-music-flash-yue2", "ace-music-flash-cover")


def test_audio_alias_configured(config):
    assert [m.alias for m in config.task("audio.generate").models] == [
        "minimax-music3",
        *ACE_ALIASES,
        "index-tts-2.5",
    ]


def test_resolve_audio_model(config):
    assert _resolve_audio_model(config, None) == "minimax-music3"
    assert _resolve_audio_model(config, "minimax-music3") == "minimax-music3"
    assert _resolve_audio_model(config, "index-tts-2.5") == "index-tts-2.5"
    with pytest.raises(Exception):
        _resolve_audio_model(config, "nope")


def test_resolve_speech_model_prefers_tts(config):
    # The music alias is first in the task, but speech defaults to a TTS variant.
    assert _resolve_speech_model(config, None) == "index-tts-2.5"
    assert _resolve_speech_model(config, "index-tts-2.5") == "index-tts-2.5"
    with pytest.raises(Exception):
        _resolve_speech_model(config, "nope")


def test_audio_duration_limits(config):
    c = config.variant("audio.generate", "minimax-music3").constraints
    assert resolve_duration(1.0, c, snap_frames=False) >= c.duration_min
    assert resolve_duration(9999.0, c, snap_frames=False) <= c.duration_max
    assert resolve_duration(10.0, c, snap_frames=False) == 10.0


def test_audio_request_validation(config):
    variant = config.variant("audio.generate", "minimax-music3")
    req = GenerationRequest(task_type="audio.generate", model_alias=variant.alias,
                            prompt="calm folk", seconds=10.0)
    out = validate_request(req, variant, is_edit=False)
    assert out["seconds"] == 10.0
    assert out["output_format"] == "flac"


def test_tts_extra_values_only_cover_configured_injects(config):
    variant = config.variant("audio.generate", "index-tts-2.5")
    extra = {
        "lyrics": "",
        "voice": "voices_examples/higgs_audio/zh_man_sichuan.wav",
        "language": "Chinese",
        "emotion": {"Happy": 0.2},
        "unknown": "ignored",
    }
    assert extra_inject_values(variant, extra) == {
        "voice": "voices_examples/higgs_audio/zh_man_sichuan.wav",
        "language": "Chinese",
        "emotion": {"Happy": 0.2},
    }


def test_tts_values_land_on_template_nodes(config):
    variant = config.variant("audio.generate", "index-tts-2.5")
    workflow = {
        "65": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": ""}},
        "51": {"class_type": "CharacterVoicesNode", "inputs": {"voice_name": "none",
                                                               "reference_text": ""}},
        "123": {"class_type": "IndexTTSEngineNode", "inputs": {"language": "English",
                                                               "emotion_alpha": 0.7}},
        "125": {"class_type": "IndexTTSEmotionOptionsNode", "inputs": {"Happy": 0.0,
                                                                      "Sad": 0.0}},
        "47": {"class_type": "UnifiedTTSTextNode", "inputs": {"seed": 1}},
    }
    applied = inject_values(workflow, variant, {
        "prompt": "你好，这是语音合成测试。",
        "voice": "voices_examples/higgs_audio/zh_man_sichuan.wav",
        "language": "Chinese",
        "emotion_alpha": 0.5,
        "emotion": {"Happy": 0.2, "Sad": 0.8},
        "seed": 7,
    })
    assert workflow["65"]["inputs"]["value"] == "你好，这是语音合成测试。"
    assert workflow["51"]["inputs"]["voice_name"] == "voices_examples/higgs_audio/zh_man_sichuan.wav"
    assert workflow["123"]["inputs"]["language"] == "Chinese"
    assert workflow["123"]["inputs"]["emotion_alpha"] == 0.5
    assert workflow["125"]["inputs"]["Happy"] == 0.2
    assert workflow["125"]["inputs"]["Sad"] == 0.8
    assert workflow["47"]["inputs"]["seed"] == 7
    assert applied["emotion.Happy"] == 0.2


def test_tts_extra_validation(config):
    extra = _audio_extra(config, "index-tts-2.5", {
        "emotion": {"Happy": 0.4},
        "emotion_alpha": "0.6",
        "voice": "voices_examples/higgs_audio/zh_man_sichuan.wav",
        "language": "Chinese",
    })
    assert extra["emotion"] == {"Happy": 0.4}
    assert extra["emotion_alpha"] == 0.6
    with pytest.raises(Exception):
        _audio_extra(config, "index-tts-2.5", {"emotion": {"Nope": 0.5}})
    with pytest.raises(Exception):
        _audio_extra(config, "index-tts-2.5", {"emotion_alpha": 2.0})
    # Music models do not accept TTS extras.
    with pytest.raises(Exception):
        _audio_extra(config, "minimax-music3", {"voice": "x.wav"})


def test_tts_emotion_keys_configured(config):
    variant = config.variant("audio.generate", "index-tts-2.5")
    assert variant.inject_object["emotion"].keys == [
        "Happy", "Angry", "Sad", "Surprised", "Afraid", "Disgusted", "Calm", "Melancholic",
    ]


def test_tts_seed_fits_32_bit_node(config):
    variant = config.variant("audio.generate", "index-tts-2.5")
    assert variant.constraints.seed_max == 4294967295
    req = GenerationRequest(task_type="audio.generate", model_alias=variant.alias, prompt="hi")
    out = validate_request(req, variant, is_edit=False)
    assert 0 <= out["seed"] <= variant.constraints.seed_max
    too_big = GenerationRequest(task_type="audio.generate", model_alias=variant.alias,
                                prompt="hi", seed=2**40)
    with pytest.raises(Exception):
        validate_request(too_big, variant, is_edit=False)


def test_speech_formats_and_speed():
    assert set(SPEECH_FORMATS) == {"mp3", "opus", "aac", "flac", "wav", "pcm"}
    assert _atempo_filter(1.5) == "atempo=1.500000"
    assert _atempo_filter(0.25) == "atempo=0.5,atempo=0.500000"
    assert _atempo_filter(4.0) == "atempo=2.0,atempo=2.000000"


def test_audio_status_mapping():
    assert AUDIO_STATUS["succeeded"] == "completed"
    assert AUDIO_STATUS["running"] == "in_progress"
    assert AUDIO_STATUS["failed"] == "failed"


@pytest.mark.parametrize("alias", ACE_ALIASES)
def test_ace_music_flash_values_land_on_template_nodes(config, alias):
    variant = config.variant("audio.generate", alias)
    wf = compile_workflow(config, variant, {
        "prompt": "warm indie-folk, 104 BPM",
        "lyrics": "[Verse]\nMorning ferry hums against the pier",
        "seconds": 12.0,
        "seed": 123456,
        "prefix": "litegm/task123",
    }).workflow
    assert wf["2"]["inputs"]["value"] == "warm indie-folk, 104 BPM"
    assert wf["3"]["inputs"]["value"] == "[Verse]\nMorning ferry hums against the pier"
    # The primitive feeds Generate ABC, Generate Music and the latent/encoder chain.
    assert wf["4"]["inputs"]["value"] == 12.0
    assert wf["5"]["inputs"]["seed"] == 123456
    save_node = "13" if alias == "ace-music-flash" else "28"
    assert wf[save_node]["inputs"]["filename_prefix"] == "litegm/task123"
    assert wf[save_node]["inputs"]["format"] == ("mp3" if alias == "ace-music-flash" else "flac")
    if alias != "ace-music-flash":
        # The sample stage must follow the request seed, not the template's old 42.
        assert wf["21"]["inputs"]["seed"] == ["5", 0]


def test_ace_constraints_match_workflow_outputs(config):
    for alias in ACE_ALIASES:
        c = config.variant("audio.generate", alias).constraints
        assert c.output_formats == (["mp3"] if alias == "ace-music-flash" else ["flac"])
        assert (c.duration_min, c.duration_max, c.duration_default, c.duration_step) == (
            1.0, 600.0, 60.0, 1.0,
        )
        assert c.n_max == 1


def test_cover_audio_input_is_required_and_wired(config):
    variant = config.variant("audio.generate", "ace-music-flash-cover")
    assert variant.audio_input is not None
    assert audio_input_node_ids(variant) == {"45"}
    missing = GenerationRequest(task_type="audio.generate", model_alias=variant.alias,
                                prompt="jazz ballad cover", seconds=12.0)
    with pytest.raises(ValidationError) as exc:
        validate_request(missing, variant, is_edit=False)
    assert exc.value.param == "audio"

    supplied = GenerationRequest(task_type="audio.generate", model_alias=variant.alias,
                                 prompt="jazz ballad cover", seconds=12.0,
                                 audio=b"fLaC-reference", audio_name="reference.flac")
    out = validate_request(supplied, variant, is_edit=False)
    assert out["seconds"] == 12.0
    wf = compile_workflow(config, variant, {"prompt": "jazz ballad cover"}).workflow
    wire_audio(wf, variant, "litegm_abc_audio_reference.flac")
    assert wf["45"]["inputs"]["audio"] == "litegm_abc_audio_reference.flac"
    # The uploaded name is runtime data; the node is skipped during schema validation.
    assert "45" in audio_input_node_ids(variant)


def test_non_cover_audio_models_reject_reference_audio(config):
    for alias in ("minimax-music3", "ace-music-flash", "ace-music-flash-yue2", "index-tts-2.5"):
        variant = config.variant("audio.generate", alias)
        req = GenerationRequest(task_type="audio.generate", model_alias=alias,
                                prompt="hello", seconds=12.0,
                                audio=b"reference", audio_name="reference.flac")
        with pytest.raises(UnsupportedParameterError) as exc:
            validate_request(req, variant, is_edit=False)
        assert exc.value.param == "audio"


def test_audio_capabilities_advertise_reference_audio(config):
    from litegm.api import list_models

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(config=config)))
    models = asyncio.run(list_models(request))["data"]
    caps = {m["id"]: m["capabilities"] for m in models}
    cover = caps["ace-music-flash-cover"]
    assert cover["accepts_audio_input"] is True
    assert cover["audio_input_required"] is True
    for alias in ("minimax-music3", "ace-music-flash", "ace-music-flash-yue2", "index-tts-2.5"):
        assert caps[alias]["accepts_audio_input"] is False
        assert caps[alias]["audio_input_required"] is False
    assert caps["ace-music-flash"]["output_formats"] == ["mp3"]
    assert caps["ace-music-flash-yue2"]["output_formats"] == ["flac"]


def test_admin_retry_restores_audio_seconds_and_music_extras(store, workdir):
    from litegm import admin

    audio_bytes = b"fLaC-reference-audio"
    path = workdir / "stored-cover-ref.flac"
    path.write_bytes(audio_bytes)
    created = store.create_task(
        task_type="audio.generate",
        model_alias="ace-music-flash-cover",
        backend_id="gpu-1",
        prompt="jazz ballad cover",
        request={
            "task_type": "audio.generate",
            "model": "ace-music-flash-cover",
            "prompt": "jazz ballad cover",
            "n": 1,
            "output_format": "flac",
            "background": "opaque",
            "seconds": 12.0,
            "seed": 20261227,
            "input_audio": {"name": "cover-ref.flac", "bytes": len(audio_bytes)},
            "extra": {"lyrics": "[Verse]\nLeave one light on"},
        },
    )
    store.add_input_image(
        created.id, 0, "cover-ref.flac", str(path), len(audio_bytes),
        mime_type="audio/flac", role="audio",
    )

    class FakeEngine:
        def __init__(self):
            self.submitted = None

        async def submit(self, req):
            self.submitted = req
            return SimpleNamespace(id="task_retry")

        async def run(self, task, req):
            return None

    state = SimpleNamespace(tasks=store, engine=FakeEngine(), running={})
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    original = admin._require_session
    admin._require_session = lambda _request: None
    try:
        result = asyncio.run(admin.retry_task(request, created.id))
    finally:
        admin._require_session = original

    assert result == {"ok": True, "task_id": "task_retry"}
    req = state.engine.submitted
    assert req is not None
    assert req.audio == audio_bytes
    assert req.audio_name == "cover-ref.flac"
    assert req.images == []
    assert req.extra == {"lyrics": "[Verse]\nLeave one light on"}
    assert req.seconds == 12.0
    assert req.seed == 20261227
    assert req.model_alias == "ace-music-flash-cover"
