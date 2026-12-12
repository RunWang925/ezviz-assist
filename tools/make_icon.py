"""生成程序图标：深蓝圆角底 + 白色四宫格（对应全屏四宫格监控）。"""
from PIL import Image, ImageDraw

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# 圆角方底：竖向渐变 #2F6BFF -> #1B3FA8
r = int(S * 0.22)
grad = Image.new("RGBA", (S, S))
gd = ImageDraw.Draw(grad)
for y in range(S):
    t = y / (S - 1)
    c = (int(47 + (27 - 47) * t), int(107 + (63 - 107) * t), int(255 + (168 - 255) * t), 255)
    gd.line([(0, y), (S, y)], fill=c)
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=r, fill=255)
img.paste(grad, (0, 0), mask)

# 四宫格：2x2 白色圆角方块，中间留缝
pad = int(S * 0.20)
gap = int(S * 0.075)
cell = (S - pad * 2 - gap) // 2
rad = int(cell * 0.26)
for i in range(2):
    for j in range(2):
        x = pad + j * (cell + gap)
        y = pad + i * (cell + gap)
        d.rounded_rectangle([x, y, x + cell, y + cell], radius=rad, fill=(255, 255, 255, 255))
# 第二格画成「播放三角」，暗示画面在播
x = pad + (cell + gap)
y = pad
tri = [(x + int(cell * 0.34), y + int(cell * 0.24)),
       (x + int(cell * 0.34), y + int(cell * 0.76)),
       (x + int(cell * 0.78), y + int(cell * 0.50))]
d.polygon(tri, fill=(47, 107, 255, 255))

img.save("assets/app.png")
sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]
img.save("assets/app.ico", sizes=sizes)
print("ok", img.size, "-> assets/app.png, assets/app.ico")
