# Videos

**The voice in both videos is AI-generated.** It is a stock ElevenLabs narrator, not a copy of a real person. The music is original, made by [`source/music.py`](source/music.py).

| | Trailer | Training |
|---|---|---|
| Watch | [![Trailer: who gave AI agents permission, and could you prove it?](trailer.jpg)](trailer.mp4) | [![Training: your first agent, in five minutes](training.jpg)](training.mp4) |
| Length | 1:15 | 4:22, in 14 chapters |
| For | Someone seeing the project for the first time | Someone running it for the first time |
| Captions | [trailer.srt](trailer.srt) | [training.srt](training.srt) |
| Transcript | [trailer-transcript.md](trailer-transcript.md) | [training-transcript.md](training-transcript.md) |

If a video doesn't play on GitHub, download the file. Captions are also drawn into the picture.

## What you see

- Terminal output was recorded from the program on 25 December 2026 (version 0.5.0), and is kept in [`source/recording.json`](source/recording.json). It is shortened: three dots mark each cut, and long lines are wrapped. The demo folder's path is shown as `~/demo`.
- **Changed since:** `ring-init` now asks for two passphrases, and later commands ask for the one that protects this computer's keys. See [Protected keys](../AGENT_REGISTRY.md#protected-keys). The videos show the older version without them.
- The install commands in chapter 2 are shown without their output.
- Diagrams come from [`../diagrams/build.py`](../diagrams/build.py).
- The videos claim no more than the [claims register](../CLAIMS_REGISTER.md): a tested prototype for one person on one computer.

## Rebuild

This needs Python with NumPy and Pillow, Node with Playwright, and ffmpeg. None of them is needed to run LOOM × VERATH, and nothing in this folder ships in the package. The voice clips are not stored here: make one per line of [`source/script.json`](source/script.json), named `t1.mp3`, `v01.mp3` and so on, and put their word timings in `source/words.json`.

```bash
cd docs/media/source
python data.py work/data.json
node render.js work/data.json trailer work/trailer
python finish.py trailer work/trailer VOICE_FOLDER
python thumbnails.py
```

Use `training` in place of `trailer` for the other video. To record the terminal again, run `python record.py PATH_TO_LOOM_VERATH`.
