"""Small deterministic seed inputs, including two playable NES fixtures."""

import base64
import zlib
from pathlib import Path
from struct import pack
from tempfile import NamedTemporaryFile

DEV = Path(__file__).resolve().parent
ROOT = DEV / ".mock-library"
# One byte beyond a stream block to exercise cancellation before EOF.
PAYLOAD = b"x" * (256 * 1024 + 1)
MANUAL = b"%PDF-1.4\nMock manual\n%%EOF\n"


def manual():
    """One-page PDF with a single line of instructions."""
    text = b"BT /F 14 Tf 16 60 Td (Use the D-pad to move.) Tj ET"
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for body in (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 120] /Contents 4 0 R "
        b"/Resources << /Font << /F << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text),
    ):
        offsets.append(len(pdf))
        pdf.extend(b"%d 0 obj\n%s\nendobj\n" % (len(offsets), body))
    start = len(pdf)
    pdf.extend(b"xref\n0 5\n0000000000 65535 f \n")
    for offset in offsets:
        pdf.extend(b"%010d 00000 n \n" % offset)
    pdf.extend(b"trailer << /Size 5 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % start)
    return bytes(pdf)


MEDIA = {
    "backcovers": "box2d_back", "3dboxes": "box3d", "fanart": "fanart", "marquees": "marquee",
    "miximages": "miximage", "physicalmedia": "physical", "screenshots": "screenshot",
    "titlescreens": "title_screen", "manuals": "manual", "videos": "video",
}

# Three pixels per row, shared by PNG labels and NES character tiles.
FONT = dict(zip(" ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789É", [
    "00000", "25755", "65656", "34443", "65556", "74647", "74644", "34553",
    "55755", "72227", "11152", "55655", "44447", "57755", "57775", "25552",
    "65644", "25573", "65655", "34216", "72222", "55557", "55552", "55775",
    "55255", "55222", "71247", "75557", "26227", "71647", "71617", "55711",
    "74617", "34752", "71122", "75757", "25716", "27467",
], strict=True))


def card(title, platform, label=""):
    """Two-color indexed PNG. No host fonts, timestamps or display needed."""
    width, height = (192, 108) if label else (120, 160)
    pixels = [bytearray(width) for _ in range(height)]
    for text, y, scale in [(platform, 16, 2), (title, height // 2 - 8, 3), (label, height - 24, 2)]:
        x = (width - (4 * len(text) - 1) * scale) // 2
        for char in text.upper():
            for row, bits in enumerate(FONT[char]):
                for col in range(3):
                    if int(bits) & (4 >> col):
                        start = x + col * scale
                        for dy in range(scale):
                            pixels[y + row * scale + dy][start:start + scale] = b"\1" * scale
            x += 4 * scale

    def chunk(kind, data):
        return pack(">I", len(data)) + kind + data + pack(">I", zlib.crc32(kind + data))

    seed = zlib.crc32((platform + title + label).encode())
    color = bytes(32 + n % 112 for n in pack(">I", seed)[:3])
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0))
            + chunk(b"PLTE", color + b"\xff" * 3)
            + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + row for row in pixels), 9))
            + chunk(b"IEND", b""))


def cartridge(title, color):
    """iNES mapper 0: 16 KiB program, 8 KiB tiles, no battery or save data."""
    # 6502 reset: disable interrupts/rendering, wait for two vertical blanks.
    code = bytearray.fromhex("""
        78 d8 a2 ff 9a e8 8e 00 20 8e 01 20
        2c 02 20 2c 02 20 10 fb 2c 02 20 10 fb
    """)

    def write(address, value):
        code.extend(pack("<BBBH", 0xa9, value, 0x8d, address))  # LDA #value; STA address

    def point(address):
        write(0x2006, address >> 8)
        write(0x2006, address & 255)

    # Clear the nametable and hide all sprites, then center the title.
    point(0x2000)
    code.extend(bytes.fromhex("a0 04 a9 00 8d 07 20 e8 d0 fa 88 d0 f7"))
    write(0x2003, 0)
    code.extend(bytes.fromhex("a9 ff 8d 04 20 e8 d0 fa"))
    point(0x210c)
    for char in title:
        write(0x2007, ord(char))
    point(0x3f00)
    write(0x2007, 0x0f)
    write(0x2007, 0x30)
    point(0x3f11)
    write(0x2007, color)
    write(0x00, 124)  # x
    write(0x01, 140)  # y
    loop = 0xc000 + len(code)
    write(0x4016, 1)
    write(0x4016, 0)
    code.extend(bytes.fromhex("a2 04 ad 16 40 ca d0 fa"))  # skip A, B, Select, Start
    for operation, axis in [(0xc6, 1), (0xe6, 1), (0xc6, 0), (0xe6, 0)]:
        # Up, down, left, right: DEC/INC the coordinate if pressed.
        code.extend(bytes.fromhex("ad 16 40 29 01 f0 02"))
        code.extend((operation, axis))
    # At vblank write sprite zero (y, tile, attributes, x), reset scroll and render.
    code.extend(bytes.fromhex("2c 02 20 10 fb"))
    write(0x2003, 0)
    code.extend(bytes.fromhex("a5 01 8d 04 20"))
    write(0x2004, 1)
    write(0x2004, 0)
    code.extend(bytes.fromhex("a5 00 8d 04 20"))
    write(0x2000, 0)
    write(0x2005, 0)
    write(0x2005, 0)
    write(0x2001, 0x1e)
    code.extend(pack("<BH", 0x4c, loop))

    tiles = bytearray(8192)
    tiles[16:24] = b"\xff" * 8
    for char in title:
        start = ord(char) * 16
        tiles[start:start + 5] = bytes(int(row) << 3 for row in FONT[char])
    header = b"NES\x1a\x01\x01" + bytes(10)
    return header + code.ljust(16384 - 6, b"\0") + pack("<HHH", 0xc000, 0xc000, 0xc000) + tiles


# One second, two 64x48 MPEG-4 frames (blue, then a white rectangle on blue).
# Store the compressed sample here so generating the library needs no encoder.
# Reproduce the MP4 with FFmpeg:
# ffmpeg -f lavfi -i color=blue:s=64x48:r=2:d=1 \
#   -vf 'drawbox=16:12:32:24:white:fill:enable=gte(t\,0.5)' \
#   -c:v mpeg4 -fflags +bitexact -flags:v +bitexact sample.mp4
VIDEO = zlib.decompress(base64.b64decode(
    b"eNp9U01ME1EQftsW2pSFrbGYJlStxihRSKpB4LBAhagciGKCEKORXditNHRp010qcmlxCUETI97wQIImHtSDGEKN"
    b"FynlJzFeOJioIbG9GDiZIkEl/DnvLYTlR1523sybmTfzzcxbhJDTq9wL+uSAhJABYQ50TgoWnUUIWbwhUUSIeiwJ"
    b"vAJ8GNnMwGKHMhyn87iOjLex5NRMJE9aRmjwyf1nMXP0Zp60Ir2bjyVHEYrvVlGxRoP7pRqvymSMiw62iOHmG7+o"
    b"s56HDEU7WOYzl54uUycjt5kBQz5r/sWl3ZfVeKSYyaJ62YYV1xg6WrJW201beIs99aqeLrD2syY3l664po57fjO5"
    b"qx3limUwbRtT46uXmGzjV7ZhMbU0fRxinGSMpg7WvMClhxyQIUHbqIXID4sn3mPrumJ9wSU+QQ19UzmxZE/xDNQT"
    b"7xvWYFr/siXp1Hxtvjob6SQw6TOpdHJcnfQ8ZwZW5wjMivcazLVets6EYRZT0wDzgsUef11PF2aVEpjuN+p4JIfJ"
    b"NfSW3/2jwUx8YLJXStk6q2sp+V2DudxPYI7OQYZKDJM7DDC7bV011hEuMYOQ8ZQUCIRhPH4p3CKgbcs4R4hC+Nta"
    b"1HavnWcP2ncZ4AsrIb4V5FtKK8lp3B0N594/z5558eYmxxOioMjAnaJfVrZubMQld6mfkuDjQXBJws7aPYSuT5BD"
    b"YYvgD21awj5B1HvWwzlQzbcJfhH7UE8lX5sXBHtYIkH1ME8Ims0phESvrgy6PeR3aTJ1Q1aa/CB/kxVZ0Pl8hP8o"
    b"/J9WYKxuVA28etPDWsOHm11SULxTtPcgHOvrsF8VZUEmDY9Go+UQ2ATc7TpAVNnQBbo0AzRHIOIQRjfy4KCWnnKh"
    b"iUe9KNdgyrRXZYILBZNFtiAvBzcAYrI3KSGt+xvBcGJZIZPZLATu4dqRHQrW6zE5Qde8Q2fQ2Tq3vyxUCaaLWqzm"
    b"gO5eAVBZu6DgaZ+XRMLxOqafLLyGEB8M+vVdsvjg+fwDIBcLVw=="
))


def create(root):
    if root.is_symlink():
        raise SystemExit(f"Refusing linked mock library: {root}")
    root.mkdir(exist_ok=True)
    icon = (DEV.parent / "data/icons/io.github.rommfolio.rommfolio.png").read_bytes()

    def put(path, data):
        target = root / path
        parent = root
        for part in Path(path).parts[:-1]:
            parent /= part
            if parent.is_symlink():
                raise SystemExit(f"Refusing linked mock directory: {parent}")
            if not parent.exists():
                parent.mkdir()
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise SystemExit(f"Not a regular file: {target}")
        if not target.exists():
            with target.open("xb") as output:
                output.write(data)
        elif (target.suffix == ".png" and target.stat().st_size == len(icon)
              and target.read_bytes() == icon):
            # Replace only the old generator's exact placeholder, never local edits.
            with NamedTemporaryFile(dir=parent, delete=False) as tmp:
                tmp.write(data)
            Path(tmp.name).replace(target)

    for platform in ("nes", "snes", "gb"):
        for number in range(1, 6):
            title = f"Mock {number}"
            name = f"roms/{platform}/{title}.{platform}"
            put(name, PAYLOAD if number == 1 and platform == "nes" else name.encode())
            if number != 5:
                put(f"covers/{platform}/{title}.{platform}.png", card(title, platform))
        put(f"roms/{platform}/Café.bin", platform.encode())
        put(f"covers/{platform}/Café.bin.png", card("Café", platform))

    put("roms/nes/Folder.nes/Folder.nes", b"directory fixture")
    for title, discs in (("Mock Single", 1), ("Mock Set", 2)):
        folder = f"roms/psx/{title}"
        for disc in range(1, discs + 1):
            put(f"{folder}/Disc {disc}.bin", f"{title} {disc}".encode())
            put(f"{folder}/Disc {disc}.cue",
                f'FILE "Disc {disc}.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n'.encode())
    put("roms/psx/Mock Set/Launch.m3u", b"Disc 1.cue\nDisc 2.cue\n")
    put("roms/psx/Mock Set/manuals/Guide.pdf", MANUAL)
    put("roms/psx/Mock Set/Alternate.png", card("Mock Set", "psx", "Alternate"))
    for number in (1, 2):
        put(f"roms/psx/Mock Set/screenshots/{number}.png", card("Mock Set", "psx", f"Shot {number}"))
    put("covers/psx/Mock Set.png", card("Mock Set", "psx"))

    for title, color in [("Dot East", 0x28), ("Dot West", 0x2a)]:
        put(f"roms/nes/{title}.nes", cartridge(title.upper(), color))
        put(f"covers/nes/{title}.nes.png", card(title, "nes"))

    # RomM imports these platform-level sidecars via its local gamelist provider.
    put("roms/nes/gamelist.xml", b"<gameList><game><path>./Dot East.nes</path>"
        b"<name>Dot East</name><players>1</players></game></gameList>")
    for kind in sorted(MEDIA.keys() - {"videos", "manuals"}):
        put(f"roms/nes/{kind}/Dot East.png", card("Dot East", "nes", kind))
    put("roms/nes/manuals/Dot East.pdf", manual())
    put("roms/nes/videos/Dot East.mp4", VIDEO)


if __name__ == "__main__":
    create(ROOT)
    print(f"Mock library: {ROOT}")
