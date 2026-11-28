"""Tests for the audio API: model routing, TTS extras and speech helpers."""

from __future__ import annotations

import pytest

from litegm.audio import (
    AUDIO_STATUS,
    SPEECH_FORMATS,
    _audio_extra,
    _atempo_filter,
    _resolve_audio_model,
    _resolve_speech_model,
)
from litegm.requests import GenerationRequest, resolve_duration, validate_request
from litegm.workflow import extra_inject_values, inject_values


def test_audio_alias_configured(config):
    assert [m.alias for m in config.task("audio.generate").models] == [
        "minimax-music3", "index-tts-2.5",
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
