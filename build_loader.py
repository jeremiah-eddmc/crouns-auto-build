#!/usr/bin/env python3
"""Build a single-file Cronus loader from the patched HTML and PAK outputs.

Default inputs (beside this script):
  index.html.new       (produced by build-offline.sh)
  cronus.pak.new       (produced by build-offline.sh)
  cronus-extra.pak     (the matching extra package)

Output:
  cronus-onefile.html

The main and extra PAKs are embedded as Base64. Package reads are served from
those embedded bytes, including HTTP Range requests, so no external PAK files
are needed after the HTML has been built.
"""

import argparse
import base64
import re
import sys
from pathlib import Path

CHUNK_SIZE = 3 * 1024 * 1024


def parse_args():
    here = Path(__file__).resolve().parent
    p = argparse.ArgumentParser(description="Pack Cronus HTML + PAK files into one HTML file.")
    p.add_argument("--html", type=Path, default=here / "index.html.new",
                   help="Patched HTML from build-offline.sh (default: index.html.new)")
    p.add_argument("--pak", type=Path, default=here / "cronus.pak.new",
                   help="Patched main PAK from build-offline.sh (default: cronus.pak.new)")
    p.add_argument("--extra", type=Path, default=here / "cronus-extra.pak",
                   help="Matching extra PAK (default: cronus-extra.pak)")
    p.add_argument("--output", type=Path, default=here / "cronus-onefile.html",
                   help="Output standalone HTML (default: cronus-onefile.html)")
    return p.parse_args()


def require_file(path: Path, label: str):
    if not path.is_file():
        raise SystemExit(f"Missing {label}: {path}\nPut it beside build_loader.py or pass its path with the matching option.")


def find_bootstrap(html: str):
    # Find the script that actually contains the package bootstrap. Do not rely
    # on script order: Cronus builds can add/remove inline scripts.
    matches = list(re.finditer(r"<script\b[^>]*>(.*?)</script\s*>", html, re.I | re.S))
    for m in matches:
        if 'const packageUrl = async (url, layout) =>' in m.group(1):
            return m
    raise SystemExit("Could not find Cronus package bootstrap (const packageUrl = async ...). Is this the matching index.html.new?")


def patch_bootstrap(html: str) -> str:
    m = find_bootstrap(html)
    js = m.group(1)

    marker = "  const packageUrl = async (url, layout) => {"
    setup = r'''
  // One-file PAK source. Keep the encoded text until a byte range is requested.
  const readEmbeddedPak = (id) => {
    const node = document.getElementById(id);
    if (!node) throw new Error(`[Cronus one-file] Missing embedded package: ${id}`);
    const value = node.textContent.replace(/\s+/g, "");
    node.remove();
    return value;
  };
  const embeddedPakData = readEmbeddedPak("embedded-cronus-pak");
  const embeddedExtraData = readEmbeddedPak("embedded-cronus-extra");
  const embeddedPakUrl = URL.createObjectURL(new Blob());
  const embeddedExtraUrl = URL.createObjectURL(new Blob());
  const embeddedPakMap = new Map([
    [embeddedPakUrl, embeddedPakData],
    [embeddedExtraUrl, embeddedExtraData]
  ]);

  const decodeBase64 = (s) => {
    if (typeof Uint8Array.fromBase64 === "function") return Uint8Array.fromBase64(s);
    const raw = atob(s);
    const out = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
    return out;
  };
  const decodeBase64Range = (encoded, start, end) => {
    // Decode complete Base64 quartets around the requested byte interval.
    const first = Math.floor(start / 3) * 4;
    const last = Math.ceil((end + 1) / 3) * 4;
    const decoded = decodeBase64(encoded.slice(first, last));
    const offset = start - Math.floor(start / 3) * 3;
    return decoded.slice(offset, offset + end - start + 1);
  };
  const originalFetch = self.fetch.bind(self);
  self.fetch = function(input, init) {
    const requestUrl = typeof input === "string" ? input :
      (input && typeof input.url === "string" ? input.url : "");
    const encoded = embeddedPakMap.get(requestUrl);
    if (encoded === undefined) return originalFetch(input, init);

    const total = Math.floor(encoded.length * 3 / 4) -
      (encoded.endsWith("==") ? 2 : encoded.endsWith("=") ? 1 : 0);
    const requestHeaders = input instanceof Request ? input.headers : undefined;
    const headers = new Headers((init && init.headers) || requestHeaders || undefined);
    const range = headers.get("Range");

    if (!range) {
      const bytes = decodeBase64(encoded);
      return Promise.resolve(new Response(bytes, {
        status: 200,
        headers: {"Content-Type":"application/octet-stream", "Content-Length":String(total), "Accept-Ranges":"bytes"}
      }));
    }

    const match = /^bytes=(\d*)-(\d*)$/i.exec(range.trim());
    if (!match) return Promise.resolve(new Response(null, {status:416, headers:{"Content-Range":`bytes */${total}`}}));
    let start, end;
    if (match[1] === "") {
      const suffix = Number(match[2]);
      if (!Number.isSafeInteger(suffix) || suffix <= 0) return Promise.resolve(new Response(null, {status:416}));
      start = Math.max(0, total - suffix);
      end = total - 1;
    } else {
      start = Number(match[1]);
      end = match[2] === "" ? total - 1 : Math.min(total - 1, Number(match[2]));
    }
    if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || start >= total || end < start) {
      return Promise.resolve(new Response(null, {status:416, headers:{"Content-Range":`bytes */${total}`}}));
    }
    const bytes = decodeBase64Range(encoded, start, end);
    return Promise.resolve(new Response(bytes, {
      status:206,
      headers:{
        "Content-Type":"application/octet-stream",
        "Content-Length":String(bytes.byteLength),
        "Content-Range":`bytes ${start}-${end}/${total}`,
        "Accept-Ranges":"bytes"
      }
    }));
  };
'''
    # Fix accidental leading marker in the raw JS string if edited in a text editor.
    setup = setup.replace("\n  const originalFetch", "\n  const originalFetch")
    if marker not in js:
        raise SystemExit("Package loader marker was not found in bootstrap script.")
    js = js.replace(marker, setup + marker, 1)

    # Package filenames differ between Cronus builds (cronus.pak vs
    # cronus-nothreads.pak). Match by query parameter, not a fixed filename.
    package_patterns = [
        (r"""new\s+URL\s*\(\s*q\.get\(\s*["']pak["']\s*\)\s*(?:\|\||\?\?)\s*["'][^"']+["']\s*,\s*location\.href\s*\)\.href""", "embeddedPakUrl", "main PAK"),
        (r"""new\s+URL\s*\(\s*q\.get\(\s*["']extra["']\s*\)\s*(?:\|\||\?\?)\s*["'][^"']+["']\s*,\s*location\.href\s*\)\.href""", "embeddedExtraUrl", "extra PAK"),
    ]
    for pattern, replacement, label in package_patterns:
        js, count = re.subn(pattern, replacement, js, count=1)
        if count != 1:
            nearby = [line.strip() for line in js.splitlines()
                      if "q.get(" in line and ("pak" in line or "extra" in line)]
            detail = "\n".join(nearby[:8]) or "(no q.get package URL lines found)"
            raise SystemExit(
                f"Could not identify the {label} URL expression in this HTML build.\n"
                f"Package-related lines found:\n{detail}"
            )

    # Keep the loader from stopping immediately on file://. This warning does
    # not enable SharedArrayBuffer or make threaded WASM work without COOP/COEP.
    guard = 'if (!crossOriginIsolated) throw new Error("this page needs to be served with cross-origin isolation (COOP and COEP)");'
    if guard in js:
        js = js.replace(guard, 'if (!crossOriginIsolated) console.warn("[Cronus one-file] file:// is not cross-origin isolated; threaded WASM may not run.");', 1)
    else:
        raise SystemExit("Could not find the expected cross-origin-isolation guard in the bootstrap.")

    reporting = 'let pending = [], timer = 0, reporting = true, reported = Promise.resolve();'
    if reporting in js:
        js = js.replace(reporting, 'let pending = [], timer = 0, reporting = location.protocol !== "file:", reported = Promise.resolve();', 1)

    return html[:m.start(1)] + js + html[m.end(1):]


def write_b64(out, path: Path):
    with path.open("rb") as src:
        while True:
            chunk = src.read(CHUNK_SIZE)
            if not chunk:
                break
            out.write(base64.b64encode(chunk))


def main():
    args = parse_args()
    require_file(args.html, "patched HTML")
    require_file(args.pak, "patched main PAK")
    require_file(args.extra, "matching extra PAK")

    try:
        html = args.html.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise SystemExit(f"HTML is not valid UTF-8: {exc}")

    # Fail early if the HTML metadata expects different package sizes.
    package_match = re.search(r'<script\b(?=[^>]*\bid=["\']cronus-package["\'])[^>]*>(.*?)</script\s*>', html, re.I | re.S)
    if not package_match:
        raise SystemExit("Could not find the cronus-package metadata in the input HTML.")
    import json
    try:
        metadata = json.loads(package_match.group(1))
    except Exception as exc:
        raise SystemExit(f"Invalid cronus-package metadata: {exc}")
    if metadata.get("size") != args.pak.stat().st_size:
        raise SystemExit(f"Main PAK size mismatch: HTML expects {metadata.get('size')} bytes, file has {args.pak.stat().st_size} bytes. Use the matching index.html.new and cronus.pak.new.")
    if metadata.get("extra") and metadata["extra"].get("size") != args.extra.stat().st_size:
        raise SystemExit(f"Extra PAK size mismatch: HTML expects {metadata['extra'].get('size')} bytes, file has {args.extra.stat().st_size} bytes. Use the matching cronus-extra.pak.")
    if not metadata.get("extra"):
        raise SystemExit("This loader expects an extra package, but cronus-package metadata has no 'extra' section.")

    html = patch_bootstrap(html)
    insertion = html.find("<script>\nfunction cronusHash")
    if insertion < 0:
        # Permit harmless whitespace/newline changes around the bootstrap script.
        m = re.search(r"<script\s*>\s*function\s+cronusHash\s*\(", html, re.I)
        if not m:
            raise SystemExit("Could not find the cronusHash insertion point in the HTML.")
        insertion = m.start()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    temp_output = args.output.with_suffix(args.output.suffix + ".tmp")
    try:
        with temp_output.open("wb") as out:
            out.write(html[:insertion].encode("utf-8"))
            out.write(b'<script type="application/octet-stream" id="embedded-cronus-pak">\n')
            write_b64(out, args.pak)
            out.write(b'\n</script>\n<script type="application/octet-stream" id="embedded-cronus-extra">\n')
            write_b64(out, args.extra)
            out.write(b'\n</script>\n')
            out.write(html[insertion:].encode("utf-8"))
        temp_output.replace(args.output)
    except Exception:
        temp_output.unlink(missing_ok=True)
        raise

    print(f"Created: {args.output.resolve()}")
    print(f"Output size: {args.output.stat().st_size / (1024 * 1024):.1f} MiB")
    print(f"Main PAK: {args.pak} ({args.pak.stat().st_size / (1024 * 1024):.1f} MiB)")
    print(f"Extra PAK: {args.extra} ({args.extra.stat().st_size / (1024 * 1024):.1f} MiB)")
    print("The output contains both PAK files; the separate PAK files are not needed at runtime.")
    print("Note: one HTML file does not bypass file:// cross-origin isolation or threaded-WASM restrictions.")


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        sys.exit(1)
