"""Take one frame from each finished video and add a play mark. Needs ffmpeg and Pillow."""
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw

MEDIA = Path(__file__).resolve().parents[1]
for name, at in (("trailer", 7.2), ("training", 5.0)):
    target = MEDIA / f"{name}.jpg"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(at), "-i", MEDIA / f"{name}.mp4", "-frames:v", "1", "-vf", "crop=1920:880:0:80,scale=1280:-2", target], check=True)
    image = Image.open(target).convert("RGB")
    big = Image.new("L", (image.width * 2, image.height * 2))
    draw, x, y = ImageDraw.Draw(big), image.width * 2 - 260, image.height * 2 - 240
    draw.ellipse((x - 130, y - 130, x + 130, y + 130), fill=255)
    draw.polygon([(x - 40, y - 64), (x - 40, y + 64), (x + 70, y)], fill=0)
    image.paste(Image.new("RGB", image.size, "#B99AF7"), mask=big.resize(image.size, Image.LANCZOS))
    image.save(target, quality=88)
