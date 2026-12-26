# /// script
# requires-python = ">=3.12"
# dependencies = ["ptts==0.10.1", "lameenc==1.8.1", "numpy==2.5.5"]
# ///
"""Persistent local speech worker. One JSON request and reply per line."""

import base64
import json
import os
import sys

import lameenc
import numpy as np
import ptts

RATE = 24_000


def synthesize(tts, voice: str, parts: list[str]) -> bytes:
    if not isinstance(voice, str) or not voice.strip():
        raise ValueError("A voice name is required.")
    if (
        not isinstance(parts, list)
        or not parts
        or not all(isinstance(part, str) and part.strip() for part in parts)
    ):
        raise ValueError("Expected a list of non-empty text parts.")

    # Match the audition clips, including the margins around quiet consonants.
    chunks = [np.zeros(1600)]
    for index, text in enumerate(parts):
        samples = tts.synth(text, voice=voice)
        if samples.ndim != 1 or not samples.size or not np.isfinite(samples).all():
            raise ValueError(f"Invalid audio for part {index + 1}.")
        peak = np.max(np.abs(samples))
        if peak <= 0.005:
            raise ValueError(f"Silent audio for part {index + 1}.")
        active = np.flatnonzero(np.abs(samples) > 0.002)
        clip = samples[max(0, active[0] - 2200) : active[-1] + 3400]
        if index:
            chunks.append(np.zeros(7600))
        chunks.append(clip / peak)
    chunks.append(np.zeros(2000))

    pcm = (np.concatenate(chunks) * 29300).astype("<i2").tobytes()
    encoder = lameenc.Encoder()
    encoder.set_channels(1)
    encoder.set_in_sample_rate(RATE)
    encoder.set_bit_rate(112)
    encoder.set_quality(2)
    mp3 = encoder.encode(pcm) + encoder.flush()
    if not mp3:
        raise ValueError("MP3 encoding produced no audio.")
    return mp3


def main() -> None:
    # Keep any native library diagnostics away from the response pipe.
    with os.fdopen(os.dup(1), "w", encoding="utf-8") as replies:
        os.dup2(2, 1)
        tts = None
        for line in sys.stdin.buffer:
            try:
                request = json.loads(line.decode("utf-8"))
                if tts is None:
                    print('{"status":"model"}', file=replies, flush=True)
                    tts = ptts.TTS(lang="en", device="cpu")
                if tts.sample_rate != RATE:
                    raise RuntimeError(f"Unexpected sample rate: {tts.sample_rate}")
                print('{"status":"speech"}', file=replies, flush=True)
                mp3 = synthesize(tts, request["voice"], request["parts"])
                response = {"audio": base64.b64encode(mp3).decode("ascii")}
            except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
                # Abort on setup/download failures instead of retrying for every note.
                key = (
                    "error"
                    if tts is not None and isinstance(exc, ValueError)
                    else "fatal"
                )
                response = {key: f"{type(exc).__name__}: {exc}"}
            print(json.dumps(response), file=replies, flush=True)


if __name__ == "__main__":
    main()
