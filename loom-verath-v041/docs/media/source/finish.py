"""Mix one video, then write its captions and transcript: finish.py VIDEO FRAMES_DIR VOICE_DIR"""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
name, frames, voice = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
plan = json.loads((frames / "plan.json").read_text())
text = {s["id"]: s["text"] for s in json.loads((HERE / "script.json").read_text(encoding="utf-8"))[name]}
total, scenes = plan["total"], plan["starts"]


def run(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


def stamp(t: float) -> str:
    ms = round(t * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


music = frames / "music.wav"
subprocess.run([sys.executable, HERE / "music.py", str(total), music, *(["pulse"] if name == "trailer" else [])], check=True)
clips = [arg for s in scenes for arg in ("-i", voice / f"{s['id']}.mp3")]
graph = "".join(f"[{i}]aresample=44100,adelay={round((s['start'] + s['lead']) * 1000)}:all=1[v{i}];" for i, s in enumerate(scenes))
graph += "".join(f"[v{i}]" for i in range(len(scenes))) + f"amix={len(scenes)}:normalize=0,apad,atrim=0:{total},asplit[voice][key];"
graph += f"[{len(scenes)}]volume={0.30 if name == 'trailer' else 0.17}[bed];[bed][key]sidechaincompress=threshold=0.03:ratio=3:attack=80:release=600[low];"
graph += "[voice]aformat=channel_layouts=stereo[wide];[wide][low]amix=2:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100[a]"
run(*clips, "-i", music, "-filter_complex", graph, "-map", "[a]", frames / "mix.wav")

chapters = [";FFMETADATA1", f"title=LOOM x VERATH {name}", "comment=The narration is an AI-generated voice."]
for i, s in enumerate(scenes if name == "training" else []):
    end = scenes[i + 1]["start"] if i + 1 < len(scenes) else total
    chapters += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={round(s['start'] * 1000)}", f"END={round(end * 1000)}", f"title={s['chapter']}"]
(frames / "meta.txt").write_text("\n".join(chapters) + "\n", encoding="utf-8")
run("-f", "concat", "-i", frames / "frames.txt", "-i", frames / "mix.wav", "-i", frames / "meta.txt", "-map", "0:v", "-map", "1:a", "-map_metadata", "2",
    "-vf", "fps=30,scale=in_range=full:in_color_matrix=bt601:out_range=tv:out_color_matrix=bt709,format=yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-tune", "animation", "-c:a", "aac", "-b:a", "128k",
    "-t", total, "-movflags", "+faststart", HERE.parent / f"{name}.mp4")

captions = [(s["start"] + c["from"], s["start"] + c["to"], c["text"]) for s in scenes for c in s["caps"]]
(HERE.parent / f"{name}.srt").write_text("\n".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{line}\n" for i, (a, b, line) in enumerate(captions, 1)), encoding="utf-8")
lines = [f"# {name.capitalize()} transcript", "", "The voice is AI-generated.", ""]
for s in scenes:
    at = f"{int(s['start'] // 60)}:{int(s['start'] % 60):02}"
    lines += [f"**{at}{' · ' + s['chapter'] if s.get('chapter') else ''}** {text[s['id']]}", ""]
(HERE.parent / f"{name}-transcript.md").write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
