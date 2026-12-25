"""An original, quiet backing track, made from sine waves: music.py SECONDS OUTPUT.wav [pulse]"""
import sys
import wave

import numpy as np

RATE, seconds, pulse = 44100, float(sys.argv[1]), len(sys.argv) > 3
CHORDS = [(45, 57, 60, 64, 71), (41, 57, 60, 65, 72), (48, 55, 60, 64, 67), (43, 55, 59, 62, 69)]
BAR = 6.0
count = int(seconds * RATE)
mix = np.zeros((count + RATE * 8, 2))


def tone(midi: float, length: float, attack: float, release: float, harmonics=(1, .35, .12)) -> np.ndarray:
    t = np.arange(int(length * RATE)) / RATE
    wave_ = sum(level * np.sin(2 * np.pi * 440 * 2 ** ((midi - 69) / 12) * (n + 1) * t) for n, level in enumerate(harmonics))
    return wave_ * np.minimum(1, t / attack) * np.minimum(1, np.maximum(0, (length - t) / release))


def add(sound: np.ndarray, start: float, level: float, pan: float = .5) -> None:
    at = int(start * RATE)
    part = sound[:len(mix) - at, None]
    mix[at:at + len(part)] += part * level * np.array([np.sqrt(1 - pan), np.sqrt(pan)])


for bar in range(int(seconds / BAR) + 1):
    chord, start = CHORDS[bar % 4], bar * BAR
    for i, note in enumerate(chord):
        for detune in (-.04, .04):
            add(tone(note + detune, BAR + 2, 1.8, 2.2), start, .10 if i else .16, .3 + .1 * i)
    for step, i in enumerate((1, 3, 2, 4, 3, 2, 4, 3) if pulse else (1, 3, 4, 2)):
        gap = BAR / (8 if pulse else 4)
        t = np.arange(int(1.6 * RATE)) / RATE
        pluck = tone(chord[i] + 12, 1.6, .012, .4, (1, .2)) * np.exp(-3.2 * t)
        for echo in range(3):
            add(pluck, start + step * gap + echo * gap * .75, .11 * .45 ** echo, .25 if (step + echo) % 2 else .75)
mix = mix[:count]
mix /= np.abs(mix).max() * 1.4
edge = np.arange(count) / RATE
mix *= (np.minimum(1, edge / 1.5) * np.minimum(1, (seconds - edge) / 3))[:, None]
with wave.open(sys.argv[2], "wb") as out:
    out.setnchannels(2), out.setsampwidth(2), out.setframerate(RATE)
    out.writeframes((mix * 32767).astype("<i2").tobytes())
