"""重建拾秒的 24 秒静音样片与字幕。需要 Python 3.9+、Pillow 10+、FFmpeg (libx264)。
运行 python build.py。可用 FFMPEG 和 SHIMIAO_FONT 指定程序和简体中文字体。
全部图形由本脚本绘制，无需网络。重建会覆盖同目录的 clip.mp4 和 captions.srt。
"""

from functools import lru_cache
from math import sin, cos
from pathlib import Path
import os
import subprocess

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent
W, H, FPS = 960, 540, 24
GREEN, JADE, GOLD, PAPER = "#132f2d", "#096859", "#fdcb5c", "#faf9f5"
MUTED, BORDER = "#57706a", "#cbd7d1"
CUES = [
    (0, 4, "给片子做最后一次检查。"),
    (4, 8, "画面里是麦田，字幕却写成了“稻田”。"),
    (8, 16, "要批量改字幕，先核对两处匹配，再点“全部替换”。"),
    (16, 20, "两处都改成了“麦田”。"),
    (20, 24, "回放一遍，确认字幕和画面对得上。"),
]


def find_fonts():
    custom = os.getenv("SHIMIAO_FONT")
    if custom:
        return (custom, 0), (custom, 0)
    for path, reg, bold in [
        ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0, 2),
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2, 2),
        ("C:/Windows/Fonts/msyh.ttc", 0, 0),
    ]:
        if Path(path).exists():
            heavier = path.replace("Regular", "Bold").replace("msyh.ttc", "msyhbd.ttc")
            return (path, reg), (heavier if Path(heavier).exists() else path, bold)
    raise SystemExit("请用 SHIMIAO_FONT 指定支持简体中文的字体文件。")


FONTS = find_fonts()


@lru_cache(None)
def font(size, bold):
    path, index = FONTS[bold]
    return ImageFont.truetype(path, size * 2, index=index)


# 两倍分辨率绘制，导出时抗锯齿。
def text(x, y, s, size, fill=GREEN, bold=False, anchor="l"):
    f = font(size, bold)
    left, top, right, bottom = f.getbbox(s)
    x = 2 * x - {"l": left, "m": (right + left) / 2, "r": right}[anchor]
    draw.text((x, 2 * y - (top + bottom) / 2), s, fill=fill, font=f)


def box(x, y, w, h, r, fill, outline=None, width=1):
    draw.rounded_rectangle(
        (2 * x, 2 * y, 2 * (x + w), 2 * (y + h)), 2 * r, fill, outline, 2 * width
    )


def line(points, fill, width=2):
    draw.line([(2 * x, 2 * y) for x, y in points], fill, 2 * width, joint="curve")


def polygon(points, fill):
    draw.polygon([(2 * x, 2 * y) for x, y in points], fill)


def circle(x, y, r, fill):
    draw.ellipse((2 * (x - r), 2 * (y - r), 2 * (x + r), 2 * (y + r)), fill)


def wheat(x, y, angle, scale):
    def p(a, b):
        return x + scale * (a * cos(angle) + b * sin(angle)), y + scale * (
            a * sin(angle) - b * cos(angle)
        )

    line([p(0, -220), p(0, 100)], GOLD, 3)
    for side in (-1, 1):
        for b in range(0, 94, 21):
            polygon(
                [
                    p(0, b),
                    p(side * 14, b + 9),
                    p(side * 18, b + 29),
                    p(side * 5, b + 18),
                ],
                GOLD,
            )
            line([p(side * 17, b + 27), p(side * 21, b + 45)], GOLD, 1)
    polygon([p(0, 87), p(-6, 109), p(0, 138), p(6, 109)], GOLD)


def birds(t, scale=1, ox=0, oy=0):
    for x, y, s in [(569, 107, 14), (613, 79, 10), (639, 106, 8)]:
        height = s * (0.4 + 0.35 * sin(6 * t + x))
        x, y = ox + (x + 19 * t) * scale, oy + (y - 5 * t + 2 * sin(t)) * scale
        line(
            [
                (x - s * scale, y - height * scale),
                (x, y),
                (x + s * scale, y - height * scale),
            ],
            PAPER,
            3 if scale == 1 else 1,
        )


def landscape():
    circle(708, 245, 127, "#ffe39a")
    polygon(
        [
            (0, 365),
            (304, 343),
            (475, 276),
            (519, 288),
            (615, 237),
            (709, 293),
            (818, 229),
            (960, 273),
            (960, 540),
            (0, 540),
        ],
        "#377c6d",
    )
    polygon(
        [
            (0, 374),
            (376, 288),
            (541, 324),
            (679, 301),
            (800, 321),
            (960, 243),
            (960, 540),
            (0, 540),
        ],
        "#22534e",
    )
    for x, h in [(614, 48), (637, 77), (766, 63), (791, 43)]:
        box(x - 2, 289, 4, 48, 0, GREEN)
        polygon([(x - 14, 317), (x, 317 - h), (x + 14, 317)], GREEN)
    box(664, 298, 79, 36, 0, "#df9952")
    polygon([(663, 298), (686, 273), (734, 273), (748, 298)], "#b75e35")
    polygon([(661, 332), (661, 298), (682, 273), (703, 298), (703, 332)], "#fdf4d7")
    line([(657, 300), (682, 272), (706, 300)], GREEN, 5)
    box(677, 307, 11, 25, 0, GREEN)
    box(718, 306, 10, 10, 0, GREEN)
    # 弯曲的田埂和斜向的麦垄。
    for y, slope, bend, color in [
        (364, -0.04, 0.00004, "#f2b34d"),
        (395, 0.04, -0.00011, "#d78639"),
        (449, -0.11, 0.00003, GOLD),
    ]:
        edge = [(x, y + slope * x + bend * (x - 485) ** 2) for x in range(0, W + 1, 8)]
        polygon(edge + [(W, H), (0, H)], color)
    for x in range(-30, 500, 104):
        polygon([(x, 540), (x + 32, 540), (593 + x / 4, 380 - x / 34)], "#e89e42")
    polygon([(0, 426), (340, 540), (0, 540)], "#204a40")
    polygon([(377, 540), (695, 390), (870, 293), (960, 268), (960, 540)], GREEN)
    for args in [
        (798, 482, -0.52, 0.89),
        (855, 452, -0.26, 1.00),
        (885, 388, 0.09, 1.4),
        (908, 482, 0.34, 0.9),
    ]:
        wheat(*args)


def mark(x, y):
    box(x, y - 14, 36, 28, 6, None, GOLD, 3)
    line([(x + 9, y), (x + 16, y + 6), (x + 27, y - 6)], GOLD, 3)
    text(x + 50, y, "剪辑练习", 20, PAPER, True)


def cursor(t):
    keys = [
        (4.1, 540, 415),
        (5.1, 639, 204),
        (7.2, 639, 204),
        (8.7, 631, 269),
        (10.1, 631, 269),
        (11.1, 741, 359),
        (11.9, 741, 359),
        (12.5, 650, 427),
        (13.2, 650, 427),
        (14.3, 892, 272),
        (16.6, 892, 272),
        (17.8, 708, 361),
        (18.5, 708, 361),
        (19.7, 67, 438),
        (20.3, 67, 438),
    ]
    for (a, x, y), (b, u, v) in zip(keys, keys[1:]):
        if a <= t <= b:
            f = (t - a) / (b - a)
            f = f * f * (3 - 2 * f)
            x, y = x + (u - x) * f, y + (v - y) * f
            for click in (5.2, 8.8, 14.8, 20):
                if 0 <= t - click < 0.32:
                    r = 12 + 65 * (t - click)
                    box(x - r, y - r, r * 2, r * 2, r, None, GOLD, 2)
            corners = [
                (x + dx, y + dy)
                for dx, dy in [
                    (0, 0),
                    (0, 26),
                    (7, 19),
                    (13, 30),
                    (18, 27),
                    (12, 17),
                    (22, 17),
                    (0, 0),
                ]
            ]
            polygon(corners, GREEN)
            line(corners, "white", 2)
            break


def editor(t, photo):
    done, play = t >= 15, t >= 20
    step = 0 if t < 8 else 1 if t < 16 else 2
    title = ["找出写错的字幕", "批量改字幕", "检查替换结果"][step]
    box(0, 0, W, 100, 0, GREEN)
    text(48, 50, f"0{step + 1}", 36, GOLD, True)
    text(116, 50, title if not play else "回放核对字幕", 34, PAPER, True)
    mark(782, 50)
    text(48, 139, "画面预览", 22, GREEN, True)
    text(490, 139, "字幕编辑", 22, GREEN, True)
    text(912, 139, "共 2 条", 17, MUTED, anchor="r")
    word = "麦田" if done else "稻田"
    rows = [("风吹过", word, ""), ("", word, "泛起金色的波浪")]
    now = max(0, t - 20)
    i = int(now >= 2)
    canvas.paste(photo, (96, 340))
    birds(now, 400 / W, 48, 170)
    line_text = "".join(rows[i])
    w = len(line_text) * 22 + 30
    box(248 - w / 2, 338, w, 39, 6, GREEN)
    text(248, 357, line_text, 22, "white", True, "m")
    if play:
        for x in (53, 63):
            box(x, 427, 5, 20, 1, JADE)
    else:
        polygon([(51, 426), (51, 448), (70, 437)], JADE)
    box(89, 435, 200, 4, 2, BORDER)
    box(89, 435, now * 50, 4, 2, JADE)
    circle(89 + now * 50, 437, 6, JADE)
    text(448, 437, f"00:0{int(now)} / 00:04", 17, MUTED, anchor="r")
    search = "" if t < 5.5 else "稻" if t < 6 else "稻田"
    replace = "" if t < 9.2 else "麦" if t < 9.8 else "麦田"
    for j, (label, value) in enumerate([("查找", search), ("替换为", replace)]):
        y = 170 + 66 * j
        active = (5.2 <= t < 8.8) if j == 0 else (8.8 <= t < 10.5)
        box(490, y, 264, 52, 8, "white", JADE if active else BORDER, 2 if active else 1)
        text(508, y + 26, label, 18, MUTED)
        text(596, y + 26, value, 22, GREEN, True)
        if active and int(t * 3) % 2 == 0:
            box(599 + len(value) * 22, y + 14, 2, 24, 0, JADE)
    if search and not done:
        text(839, 196, "匹配 2 处", 18, MUTED, anchor="m")
    ready = len(replace) == 2
    color = "#d9eee3" if done else GOLD if 14.3 <= t < 15 else JADE if ready else BORDER
    box(768, 236, 144, 52, 8, color)
    text(
        840,
        262,
        "已替换 2 处" if done else "全部替换",
        19,
        "white" if color == JADE else GREEN,
        True,
        "m",
    )
    for j, (before, word, after) in enumerate(rows):
        y = 341 + 68 * j
        if play and i == j:
            box(480, y - 30, 442, 60, 7, "#e4f1e9")
        text(494, y, f"00:0{j * 2}", 17, MUTED)
        if search:
            x = 590 + 22 * len(before)
            box(x - 2, y - 16, len(search) * 22 + 4, 32, 4, "#b9e6d2" if done else GOLD)
        text(590, y, before + word + after, 22)
        line([(490, y + 34), (912, y + 34)], BORDER, 1)
    cursor(t)


def build():
    global canvas, draw
    canvas = Image.new("RGB", (2 * W, 2 * H), GREEN)
    draw = ImageDraw.Draw(canvas)
    landscape()
    photo = canvas.resize((800, 450), Image.Resampling.LANCZOS)
    mark(60, 72)
    text(56, 172, "给片子做", 62, PAPER, True)
    text(56, 256, "最后一次检查", 62, GOLD, True)
    title = canvas.copy()
    cmd = [
        os.getenv("FFMPEG", "ffmpeg"),
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{W}x{H}",
        "-r",
        str(FPS),
        "-i",
        "-",
        "-map_metadata",
        "-1",
        "-an",
        "-c:v",
        "libx264",
        "-g",
        str(4 * FPS),
        "-crf",
        "17",
        "-vf",
        "setsar=1",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-force_key_frames",
        ",".join(str(a) for a, _, _ in CUES),
        "-fflags",
        "+bitexact",
        "-bsf:v",
        "filter_units=remove_types=6",
        str(OUT / "clip.mp4"),
    ]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as ffmpeg:
        for k in range(CUES[-1][1] * FPS):
            if k < 4 * FPS:
                canvas.paste(title)
                birds(k / FPS)
            else:
                draw.rectangle((0, 0, 2 * W, 2 * H), PAPER)
                editor(k / FPS, photo)
            ffmpeg.stdin.write(
                canvas.resize((W, H), Image.Resampling.LANCZOS).tobytes()
            )
        ffmpeg.stdin.close()
        if ffmpeg.wait():
            raise SystemExit("FFmpeg 编码失败。")
    srt = "\n".join(
        f"{i}\n00:00:{a:02},000 --> 00:00:{b:02},000\n{s}\n"
        for i, (a, b, s) in enumerate(CUES, 1)
    )
    (OUT / "captions.srt").write_text(srt, encoding="utf-8")


if __name__ == "__main__":
    build()
