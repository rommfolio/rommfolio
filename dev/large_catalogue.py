"""Lazy synthetic RomM rows and a loopback-only browsing server. No ROM content."""

import argparse
import json
import re
import ssl
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

if __package__:
    from .mock_library import card
else:
    from mock_library import card

SLUGS = ("nes", "gb", "snes", "psx")


def platform_id(ident):
    return (ident - 1) % len(SLUGS) + 1


def rows(ids, *, files=False):
    """Iterate listing rows for any slice of the one-based ID space."""
    for ident in ids:
        platform = platform_id(ident)
        slug = SLUGS[platform - 1]
        title = f"Game {ident:06}"
        path = f"/assets/romm/resources/roms/{platform}/{ident}"
        row = {
            "id": ident, "platform_id": platform, "name": title,
            "fs_path": f"roms/{slug}", "fs_name": f"{title}.{slug}",
            "fs_size_bytes": 1024 * ident, "has_simple_single_file": True,
            "path_cover_small": f"{path}/cover/small.png",
            "regions": ["US" if ident % 3 else "EU"], "languages": ["English"],
            "metadatum": {"genres": ["Action" if ident % 5 else "Puzzle"],
                          "developers": [f"Studio {ident % 71}"],
                          "publishers": [f"Publisher {ident % 23}"],
                          "player_count": str(ident % 3 + 1), "average_rating": ident % 101},
            "hltb_metadata": {"main_story": 3600 * (ident % 80 + 1)},
        }
        if files:
            row["files"] = [{"id": ident, "file_name": row["fs_name"],
                             "file_path": row["fs_path"], "file_size_bytes": row["fs_size_bytes"]}]
        yield row


def listing(count, query):
    offset = int(query.get("offset", ["0"])[0])
    limit = int(query.get("limit", ["1000"])[0])
    if offset < 0 or not 1 <= limit <= 1000:
        raise ValueError
    ids = range(1, count + 1)
    if "rom_ids" in query:
        ids = sorted(i for i in set(map(int, query["rom_ids"])) if i in ids)
    if "platform_ids" in query:
        platforms = set(map(int, query["platform_ids"]))
        if len(platforms) == 1 and "rom_ids" not in query:
            first = platforms.pop()
            ids = range(first, count + 1, len(SLUGS)) if 1 <= first <= len(SLUGS) else ()
        else:
            ids = [i for i in ids if platform_id(i) in platforms]
    page = {"total": len(ids), "offset": offset, "limit": limit,
            "items": list(rows(ids[offset:offset + limit], files=query.get("with_files") == ["true"]))}
    if query.get("with_rom_id_index") == ["true"]:
        page["rom_id_index"] = list(ids)
    return page


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_request(self, *args):
        pass  # Don't benchmark terminal output.

    def send(self, data, content_type="application/json"):
        if content_type == "application/json":
            data = json.dumps(data, separators=(",", ":")).encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlsplit(self.path)
        count = self.server.count
        if url.path == "/api/platforms":
            return self.send([
                {"id": i, "fs_slug": slug, "slug": slug, "name": slug.upper(),
                 "rom_count": len(range(i, count + 1, len(SLUGS)))}
                for i, slug in enumerate(SLUGS, 1)])
        if url.path == "/api/roms":
            try:
                page = listing(count, parse_qs(url.query, keep_blank_values=True))
            except ValueError:
                return self.send_error(400)
            return self.send(page)
        if match := re.fullmatch(r"/api/roms/([1-9][0-9]{0,15})", url.path):
            ident = int(match[1])
            if ident <= count:
                row = next(rows([ident], files=True))
                row["summary"] = f"Synthetic description for {row['name']}."
                row["path_cover_large"] = row["path_cover_small"].replace("small.png", "big.png")
                return self.send(row)
        if match := re.fullmatch(r"/assets/romm/resources/roms/(\d)/([1-9][0-9]{0,15})/cover/(small|big)\.png",
                                 url.path):
            ident = int(match[2])
            if ident <= count and platform_id(ident) == int(match[1]):
                return self.send(card(str(ident), SLUGS[int(match[1]) - 1]), "image/png")
        match = re.fullmatch(r"/assets/platforms/([a-z]+)\.svg", url.path)
        if match and match[1] in SLUGS:
            icon = ('<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
                    f'<text x="4" y="36">{match[1]}</text></svg>')
            return self.send(icon.encode(), "image/svg+xml")
        self.send_error(404)


def server(count, port=0):
    if count < 1:
        raise ValueError("Expected a positive game count")
    http = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    http.count = count
    return http


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("count", type=int)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--tls", action="store_true", help="Use the test certificate from setup.py init")
    args = parser.parse_args()
    with server(args.count, args.port) as http:
        if args.tls:
            tls = Path(__file__).resolve().parent / ".local/tls"
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(tls / "server.crt", tls / "server.key")
            http.socket = context.wrap_socket(http.socket, server_side=True)
        scheme = "https" if args.tls else "http"
        print(f"{scheme}://127.0.0.1:{http.server_port}", flush=True)
        with suppress(KeyboardInterrupt):
            http.serve_forever()
