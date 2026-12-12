"""Genera desktop/icon.ico (logo: cuadrado degradado azul-violeta con flecha de descarga)."""
from pathlib import Path

from PIL import Image, ImageDraw


def logo(size: int) -> Image.Image:
    s = size * 4  # dibujar grande y reducir = bordes suaves
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    grad = Image.new("RGBA", (s, s))
    px = grad.load()
    a, b = (59, 130, 246), (139, 92, 246)
    for y in range(s):
        for x in range(s):
            t = (x + y) / (2 * s)
            px[x, y] = tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3)) + (255,)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, s - 1, s - 1], radius=int(s * 0.24), fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    w = max(4, int(s * 0.1))
    c = s // 2
    d.line([(c, int(s * 0.2)), (c, int(s * 0.62))], fill="white", width=w)
    d.line([(int(s * 0.32), int(s * 0.46)), (c, int(s * 0.64)), (int(s * 0.68), int(s * 0.46))], fill="white",
           width=w, joint="curve")
    d.line([(int(s * 0.26), int(s * 0.8)), (int(s * 0.74), int(s * 0.8))], fill="white", width=w)
    return img.resize((size, size), Image.LANCZOS)


if __name__ == "__main__":
    out = Path(__file__).with_name("icon.ico")
    logo(256).save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(out)
