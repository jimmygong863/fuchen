"""用 Pillow 画拂尘图标（青绿圆角方块 + 一柄拂尘扫过），生成多尺寸 icon.ico。原创图形，无版权问题。"""
import math
import os
import sys

from PIL import Image, ImageDraw

BG = (31, 122, 92, 255)       # 青绿
HANDLE = (244, 235, 208, 255)  # 竹柄米色
WHITE = (255, 255, 255, 255)


def _bezier(p0, p1, p2, p3, n=40):
    out = []
    for i in range(n + 1):
        t = i / n
        a, b, c, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out


def whisk(size: int) -> Image.Image:
    s = size * 4  # 先画大图再缩小，边缘更平滑
    k = s / 160.0  # 设计稿是 160×160
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, s - 1, s - 1], radius=int(36 * k), fill=BG)
    P = lambda x, y: (x * k, y * k)
    small = size <= 24  # 小图标：线条加粗、丝少一点，才看得清
    hw = (14 if small else 10) * k
    d.line([P(38, 130), P(78, 70)], fill=HANDLE, width=int(hw))
    for c in (P(38, 130), P(78, 70)):
        d.ellipse([c[0] - hw / 2, c[1] - hw / 2, c[0] + hw / 2, c[1] + hw / 2], fill=HANDLE)
    strands = [((90, 40), (110, 30), (132, 28)), ((95, 48), (115, 42), (134, 44)),
               ((98, 58), (118, 58), (132, 62)), ((96, 68), (114, 74), (126, 82))]
    if small:
        strands = strands[::2] + strands[-1:]
    sw = int((8 if small else 5) * k)
    for c1, c2, end in strands:
        pts = _bezier(P(78, 70), P(*c1), P(*c2), P(*end))
        d.line(pts, fill=WHITE, width=sw, joint="curve")
    if not small:
        for (x, y, r) in ((30, 40, 5), (50, 26, 3), (22, 66, 3)):
            d.ellipse([(x - r) * k, (y - r) * k, (x + r) * k, (y + r) * k], fill=HANDLE)
    return im.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "icon.ico")
    sizes = [16, 24, 32, 48, 64, 128, 256]
    imgs = [whisk(n) for n in sizes]
    imgs[-1].save(out, sizes=[(n, n) for n in sizes], append_images=imgs[:-1])
    print("已生成", out)
