"""生成内嵌单张纯色 RGB 图的最小 PDF；不读文件、时间或随机源。"""

import zlib


def build_image_pdf(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """返回单页单图的 PDF，图像像素与 build_png 的同参数输出一致。"""
    if width < 1 or height < 1 or len(rgb) != 3:
        raise ValueError("invalid image spec")
    if any(not 0 <= value <= 255 for value in rgb):
        raise ValueError("invalid image spec")
    samples = bytes(rgb) * (width * height)
    image = zlib.compress(samples, 9)
    content = b"q %d 0 0 %d 0 0 cm /Im0 Do Q\n" % (width, height)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        # Resources 必须是间接引用，且那个对象只能有 XObject 一个键。
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Rotate 0 "
        b"/Resources 6 0 R /Contents 5 0 R >>" % (width, height),
        b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceRGB "
        b"/BitsPerComponent 8 /Filter /FlateDecode /Length %d >>\nstream\n"
        % (width, height, len(image)) + image + b"\nendstream",
        b"<< /Length " + str(len(content)).encode("ascii") + b" >>\nstream\n" + content + b"endstream",
        b"<< /XObject << /Im0 4 0 R >> >>",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    )
    return bytes(output)
