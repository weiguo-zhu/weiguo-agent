#!/usr/bin/env python3
"""生成 weiguo-agent 的 logo（PNG + SVG）。

风格参考 Claude 的字体标：暖橙色星芒图形 + 衬线体小写字标 + 米白/深棕配色。
用法：python3 assets/make_logo.py
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
TERRACOTTA = (217, 119, 87)      # #D97757 暖橙
CREAM = (240, 238, 230)          # #F0EEE6 米白
INK = (31, 30, 29)               # #1F1E1D 深棕黑
MUTED = (150, 146, 138)          # 次要文字

SERIF_BOLD = "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf"
SERIF_ITALIC = "/usr/share/fonts/truetype/liberation/LiberationSerif-Italic.ttf"

WORDMARK = "weiguo-agent"
TAGLINE = "local AI agent"
WORD_SIZE = 150
TAG_SIZE = 30

# 12 道星芒的长度比例（长短交错，模拟 Claude 星芒的不规则感）
RAY_LENGTHS = [1.0, 0.64, 0.86, 0.60, 0.98, 0.68, 0.82, 0.62, 0.94, 0.66, 0.88, 0.58]
RAY_WIDTH_RATIO = 0.20
MARK_RADIUS = 78


def ray_segments(cx: float, cy: float, r: float):
    """返回每道星芒的 (x1, y1, x2, y2)，从中心附近向外辐射。"""
    segs = []
    n = len(RAY_LENGTHS)
    for i, k in enumerate(RAY_LENGTHS):
        ang = math.radians(i * 360.0 / n - 90 + 8)
        ca, sa = math.cos(ang), math.sin(ang)
        segs.append((cx + ca * r * 0.17, cy + sa * r * 0.17, cx + ca * r * k, cy + sa * r * k))
    return segs


def layout():
    """计算画布尺寸与各元素位置，PNG 与 SVG 共用。"""
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    f_word = ImageFont.truetype(SERIF_BOLD, WORD_SIZE)
    f_tag = ImageFont.truetype(SERIF_ITALIC, TAG_SIZE)
    bx0, by0, bx1, by1 = probe.textbbox((0, 0), WORDMARK, font=f_word)
    word_w, word_h = bx1 - bx0, by1 - by0
    r = MARK_RADIUS
    left, right, gap = 64, 64, 30
    W = left + 2 * r + gap + word_w + right
    H = 300
    cy = 132
    mark_cx = left + r
    text_x = left + 2 * r + gap - bx0
    text_y = cy - word_h // 2 - by0
    ascent_word, _ = f_word.getmetrics()
    ascent_tag, _ = f_tag.getmetrics()
    tag_x = text_x + bx0 + 6
    tag_y = cy + word_h // 2 + 26
    return {
        "W": W, "H": H, "cy": cy, "r": r, "mark_cx": mark_cx,
        "text_x": text_x, "text_y": text_y, "word_w": word_w, "word_h": word_h,
        "baseline_word": text_y + ascent_word,
        "tag_x": tag_x, "tag_y": tag_y, "baseline_tag": tag_y + ascent_tag,
        "f_word": f_word, "f_tag": f_tag,
    }


def draw_png(L, bg, fg, tag_color, out_path: Path):
    img = Image.new("RGB", (L["W"], L["H"]), bg)
    d = ImageDraw.Draw(img)
    w = max(1, round(L["r"] * RAY_WIDTH_RATIO))
    for x1, y1, x2, y2 in ray_segments(L["mark_cx"], L["cy"], L["r"]):
        d.line([(x1, y1), (x2, y2)], fill=TERRACOTTA, width=w)
        for x, y in ((x1, y1), (x2, y2)):
            d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=TERRACOTTA)
    d.text((L["text_x"], L["text_y"]), WORDMARK, font=L["f_word"], fill=fg)
    d.text((L["tag_x"], L["tag_y"]), TAGLINE, font=L["f_tag"], fill=tag_color)
    img.save(out_path)
    return img


def write_svg(L, bg, fg, tag_color, out_path: Path):
    w = round(L["r"] * RAY_WIDTH_RATIO)
    lines = "\n".join(
        f'    <line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}"/>'
        for x1, y1, x2, y2 in ray_segments(L["mark_cx"], L["cy"], L["r"])
    )
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {L["W"]} {L["H"]}" width="{L["W"]}" height="{L["H"]}" role="img" aria-label="weiguo-agent">
  <rect width="{L["W"]}" height="{L["H"]}" fill="#{bg[0]:02X}{bg[1]:02X}{bg[2]:02X}"/>
  <g stroke="#{TERRACOTTA[0]:02X}{TERRACOTTA[1]:02X}{TERRACOTTA[2]:02X}" stroke-width="{w}" stroke-linecap="round">
{lines}
  </g>
  <text x="{L["text_x"] + 1}" y="{L["baseline_word"]:.1f}" font-family="'Liberation Serif', Georgia, 'Times New Roman', serif" font-weight="700" font-size="{WORD_SIZE}" letter-spacing="-1" fill="#{fg[0]:02X}{fg[1]:02X}{fg[2]:02X}">{WORDMARK}</text>
  <text x="{L["tag_x"]:.1f}" y="{L["baseline_tag"]:.1f}" font-family="'Liberation Serif', Georgia, 'Times New Roman', serif" font-style="italic" font-size="{TAG_SIZE}" fill="#{tag_color[0]:02X}{tag_color[1]:02X}{tag_color[2]:02X}">{TAGLINE}</text>
</svg>
'''
    out_path.write_text(svg, encoding="utf-8")


def main():
    L = layout()
    draw_png(L, INK, CREAM, TERRACOTTA, HERE / "logo.png")
    draw_png(L, CREAM, INK, TERRACOTTA, HERE / "logo-light.png")
    write_svg(L, INK, CREAM, TERRACOTTA, HERE / "logo.svg")
    write_svg(L, CREAM, INK, TERRACOTTA, HERE / "logo-light.svg")
    print(f"生成完成：{L['W']}x{L['H']}  logo.png / logo-light.png / logo.svg / logo-light.svg")


if __name__ == "__main__":
    main()
