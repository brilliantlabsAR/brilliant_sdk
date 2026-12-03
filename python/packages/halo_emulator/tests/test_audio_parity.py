"""Audio and LE Audio functions added to firmware after 0.8.12, and the
microphone gain model."""
from __future__ import annotations

import re

import pytest


@pytest.fixture
def lua(emulator):
    emulator.connect()
    return emulator.execute_lua


def err(lua, call: str) -> str:
    """The error string a frame.* call raises."""
    # A stub error carries the caller's position, as luaL_error gives it;
    # the tests compare the message
    e = lua(f"local ok, e = pcall(function() {call} end) assert(not ok) return e")
    return re.sub(r'^\[string "[^"]*"\]:\d+: ', "", e) if isinstance(e, str) else e


# ------------------------------------------------------------ bluetooth.le_audio

def test_bluetooth_le_audio(lua):
    assert lua(
        "local t = frame.bluetooth.le_audio() "
        "return t.speaker, t.mic, t.speaker_active, t.mic_active"
    ) == (True, True, False, False)
    assert lua("local t = frame.bluetooth.le_audio(false) return t.speaker, t.mic") == (False, False)
    assert lua("local t = frame.bluetooth.le_audio{mic=true} return t.speaker, t.mic") == (False, True)
    assert err(lua, "frame.bluetooth.le_audio{speaker=1}") == "speaker must be a boolean"
    assert err(lua, "frame.bluetooth.le_audio{mic='on'}") == "mic must be a boolean"
    assert err(lua, "frame.bluetooth.le_audio(1)") == (
        "bad argument #1 to 'le_audio' (expected a boolean or {speaker=, mic=})"
    )


# ------------------------------------------------------------ speaker

def test_speaker_invert(lua):
    assert lua("local t = frame.speaker.invert() return t.left, t.right") == (False, False)
    assert lua("local t = frame.speaker.invert{left=true} return t.left, t.right") == (True, False)
    assert lua("local t = frame.speaker.invert{right=true, save=false} return t.left, t.right") == (True, True)
    assert err(lua, "frame.speaker.invert{left=1}") == "left, right and save must be booleans"
    assert err(lua, "frame.speaker.invert(5)") == (
        "bad argument #1 to 'invert' (table expected, got number)"
    )


def test_speaker_le_audio(lua):
    assert lua("local t = frame.speaker.le_audio() return t.budget, t.gain") == (0, 6)
    assert lua("local t = frame.speaker.le_audio{budget=50, gain=3} return t.budget, t.gain") == (50, 3)
    # A field left out goes back to its default
    assert lua("local t = frame.speaker.le_audio{gain=9} return t.budget, t.gain") == (0, 9)
    assert lua("local t = frame.speaker.le_audio{} return t.budget, t.gain") == (0, 6)
    msg = "budget must be 0 or 10-100, gain 0-12 dB"
    assert err(lua, "frame.speaker.le_audio{budget=5}") == msg
    assert err(lua, "frame.speaker.le_audio{gain=13}") == msg


def test_speaker_stats(lua):
    assert lua(
        "local s = frame.speaker.stats() "
        "return s.streaming, s.starts, math.type(s.i2s_errors)"
    ) == (False, 0, "integer")
    lua("frame.speaker.start{sample_rate=16000}")
    lua("frame.speaker.play(string.rep('x', 320))")
    # Same format: an update. New format: a restart
    lua("frame.speaker.start{sample_rate=16000, volume=30}")
    lua("frame.speaker.start{sample_rate=8000}")
    assert lua(
        "local s = frame.speaker.stats(true) "
        "return s.streaming, s.starts, s.restarts, s.updates, s.pcm_bytes"
    ) == (True, 2, 1, 1, 320)
    # stats(true) returned the window, then rebased it
    assert lua("local s = frame.speaker.stats() return s.starts, s.pcm_bytes") == (0, 0)


def test_speaker_lc3_play_counts_frames_and_checks_size(lua):
    # 16 kbit/s, 10 ms frames: 20 bytes a frame per channel
    lua("frame.speaker.start{encoder='lc3', sample_rate=16000, channels=2}")
    lua("frame.speaker.play(string.rep('x', 80))")
    assert lua("return frame.speaker.stats().frames_decoded") == 4
    assert err(lua, "frame.speaker.play('abc')") == (
        "Invalid LC3 data size: 3 (expected multiple of 40)"
    )


# ------------------------------------------------------------ sound

def test_sound_budget_and_gain_validated(lua):
    assert lua("return frame.sound.play_async('blip', {budget=50, gain=6, duration_ms=10})") is True
    assert err(lua, "frame.sound.play('blip', {budget=5})") == "budget must be 10-100"
    assert err(lua, "frame.sound.play('blip', {gain=13})") == "gain must be 0-12 dB"
    # Checked before the sample rate
    assert err(lua, "frame.sound.play('blip', {gain=99, sample_rate=1})") == "gain must be 0-12 dB"


# ------------------------------------------------------------ microphone

def test_microphone_gain_model(lua):
    assert lua("return frame.microphone.gain()") == 1
    assert err(lua, "frame.microphone.gain(5)") == "Microphone not initialized"
    # start{gain=} applies to that stream only and is not saved
    lua("frame.microphone.start{gain=5}")
    assert lua("return frame.microphone.gain()") == 5
    lua("frame.microphone.stop()")
    assert lua("return frame.microphone.gain()") == 1
    # gain(n) on a running stream is saved and used by later streams
    lua("frame.microphone.start{}")
    assert err(lua, "frame.microphone.gain(99)") == "Gain must be -10 to 10"
    lua("frame.microphone.gain(-4)")
    lua("frame.microphone.stop()")
    lua("frame.microphone.start{}")
    assert lua("return frame.microphone.gain()") == -4


def test_microphone_start_validation(lua):
    assert err(lua, "frame.microphone.start()") == "Expected a configuration table"
    assert err(lua, "frame.microphone.start{gain=11}") == "Gain must be -10 to 10"
    assert err(lua, "frame.microphone.start{encoder='lc3', bit_depth=8}") == (
        "Bit depth applies to PCM only (LC3 encodes 16-bit input)"
    )
    assert err(lua, "frame.microphone.start{encoder='lc3', bitrate=12000}") == (
        "Bitrate must be multiple of 8000 and <= 96000"
    )


def test_microphone_start_resets_aec_and_voice(lua):
    lua("frame.microphone.start{aec=true, voice=true}")
    assert lua("return frame.microphone.aec(), frame.microphone.voice()") == (True, True)
    lua("frame.microphone.start{}")
    assert lua("return frame.microphone.aec(), frame.microphone.voice()") == (False, False)


def test_microphone_le_audio(lua):
    assert lua("local t = frame.microphone.le_audio() return t.gain, t.aec") == (18, True)
    assert lua("local t = frame.microphone.le_audio{gain=24, aec=false} return t.gain, t.aec") == (24, False)
    assert lua("local t = frame.microphone.le_audio{} return t.gain, t.aec") == (18, True)
    assert err(lua, "frame.microphone.le_audio{gain=31}") == "gain must be 0-30 dB"


def test_microphone_aec_tune(lua):
    assert lua(
        "local t = frame.microphone.aec_tune() local n = 0 "
        "for _ in pairs(t) do n = n + 1 end "
        "return n, t.onset_ms, math.type(t.onset_ms), t.sup_floor, math.type(t.sup_beta)"
    ) == (32, 900, "integer", 0.15, "float")
    assert lua(
        "local t = frame.microphone.aec_tune{sup_beta=2, onset_ms=500} "
        "return t.sup_beta, t.onset_ms, t.sup_floor"
    ) == (2.0, 500, 0.15)
    # Values persist and merge
    assert lua("return frame.microphone.aec_tune{fd_mu=0.5}.sup_beta") == 2.0

    assert err(lua, "frame.microphone.aec_tune{nope=1}") == "aec_tune: unknown key 'nope'"
    assert err(lua, "frame.microphone.aec_tune{[1]=1}") == "aec_tune: unknown key '?'"
    assert err(lua, "frame.microphone.aec_tune{sup_beta='x'}") == "aec_tune: sup_beta must be a number"
    assert err(lua, "frame.microphone.aec_tune{sup_beta=21}") == "aec_tune: sup_beta must be in [0, 20]"
    assert err(lua, "frame.microphone.aec_tune{rearm_ms=1.5}") == (
        "aec_tune: rearm_ms must be an integer in [20, 60000]"
    )
    assert err(lua, "frame.microphone.aec_tune('x')") == "aec_tune: expected a table or 'defaults'"
    # All or nothing: a failed cross-check applies none of the table
    assert err(lua, "frame.microphone.aec_tune{sup_beta=3, onset_hold_ms=600}") == (
        "aec_tune: onset_hold_ms must be <= onset_ms"
    )
    assert lua("return frame.microphone.aec_tune().sup_beta") == 2.0
    assert err(lua, "frame.microphone.aec_tune{gate_band_hz=100}") == (
        "aec_tune: gate_band_hz must be 0 or in [500, 8000]"
    )
    assert err(lua, "frame.microphone.aec_tune{cap_hi_split_hz=700}") == (
        "aec_tune: cap_hi_split_hz must be 0 or above cap_split_hz"
    )
    assert err(lua, "frame.microphone.aec_tune{gate_hf_hz=600}") == "aec_tune: gate_hf_hz out of range"

    assert lua(
        "local t = frame.microphone.aec_tune('defaults') return t.sup_beta, t.onset_ms"
    ) == (1.0, 900)


# ------------------------------------------------------------ edge cases

def test_failed_microphone_start_stops_the_running_stream(lua):
    lua("frame.microphone.start{}")
    assert err(lua, "frame.microphone.start{sample_rate=1}") == (
        "Sample rate must be 8000 or 16000"
    )
    assert lua("return frame.microphone.status()") == "stopped"
    # aec/voice are applied before the LC3 checks
    lua("frame.microphone.start{}")
    err(lua, "frame.microphone.start{encoder='lc3', aec=true, duration=5}")
    assert lua("return frame.microphone.aec()") is True


def test_microphone_start_field_handling(lua):
    assert err(lua, "frame.microphone.start{encoder='opus'}") == (
        'Encoder must be "pcm" or "lc3"'
    )
    assert err(lua, "frame.speaker.start{encoder='opus'}") == (
        'Encoder must be "pcm" or "lc3"'
    )
    assert err(lua, "frame.microphone.start{channels=7}") == "Channels must be 1 or 2"
    assert err(lua, "frame.microphone.start{channels=0}") == "Channels must be 1 or 2"
    lua("frame.microphone.start{encoder=true, channels=2}")  # not a string: PCM
    assert lua("return frame.microphone.status()") == "streaming"
    lua("frame.microphone.start{gain='abc'}")  # not a number: ignored
    assert lua("return frame.microphone.gain()") == 1
    lua("frame.microphone.start{gain=2.5}")  # lua_tointeger gives 0
    assert lua("return frame.microphone.gain()") == 0
    assert err(lua, "frame.microphone.gain(2.5)") == (
        "bad argument #1 to 'gain' (number has no integer representation)"
    )


def test_microphone_gain_getter_follows_the_stream(lua):
    lua("frame.microphone.start{} frame.microphone.gain(-4)")
    lua("frame.microphone.start{gain=7}")
    assert lua("return frame.microphone.gain()") == 7  # this stream
    lua("frame.microphone.stop()")
    assert lua("return frame.microphone.gain()") == -4  # the saved one


def test_le_audio_minus_one_restores_the_default(lua):
    lua("frame.speaker.le_audio{budget=50, gain=3}")
    assert lua(
        "local t = frame.speaker.le_audio{budget=-1, gain=-1} return t.budget, t.gain"
    ) == (0, 6)
    lua("frame.microphone.le_audio{gain=5}")
    assert lua("return frame.microphone.le_audio{gain=-1}.gain") == 18
    assert err(lua, "frame.microphone.le_audio{gain=-2}") == "gain must be 0-30 dB"
    # A numeric string counts as a number
    assert lua("return frame.microphone.le_audio{gain='5'}.gain") == 5


def test_aec_tune_number_edge_cases(lua):
    assert err(lua, "frame.microphone.aec_tune{onset_ms=0/0}") == (
        "aec_tune: onset_ms must be an integer in [0, 10000]"
    )
    assert err(lua, "frame.microphone.aec_tune{onset_ms=1/0}") == (
        "aec_tune: onset_ms must be an integer in [0, 10000]"
    )
    # Compared as a 32-bit float: this rounds to 0.05 and is accepted
    assert lua(
        "return frame.microphone.aec_tune{dtd_init=0.04999999999}.dtd_init"
    ) == 0.05


def test_speaker_start_and_lc3_edge_cases(lua):
    assert err(lua, "frame.speaker.start(5)") == "Expected a configuration table"
    # A frame size of zero is an LC3 error, not PCM
    lua("frame.speaker.start{encoder='lc3', bitrate=0}")
    assert err(lua, "frame.speaker.play('abc')") == (
        "Invalid LC3 data size: 3 (expected multiple of 0)"
    )
    # PCM to LC3 on a running stream is a restart
    lua("frame.speaker.stop() frame.speaker.stats(true)")
    lua("frame.speaker.start{} frame.speaker.start{encoder='lc3'}")
    assert lua("local s = frame.speaker.stats() return s.starts, s.restarts") == (2, 1)


def test_sound_options_must_be_integers(lua):
    assert "number expected, got string" in err(lua, "frame.sound.play('blip', {gain='x'})")
    assert "number has no integer representation" in err(
        lua, "frame.sound.play('blip', {budget=2.5})"
    )
    assert "number expected, got string" in err(lua, "frame.sound.play('blip', {seed='x'})")
