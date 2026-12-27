"""Offline check of a newly packaged runtime. Run with the output interpreter.

    <package>/python/python.exe -I -B check-account-runtime.py <release>/python

The argument is the original embedded runtime, before package-accounts.ps1.
No collector, desktop client or account is involved.
"""
from contextlib import closing
import hashlib
import io
from pathlib import Path
import sys


def _offline(event, args):
    if event.startswith(("socket.", "subprocess.", "os.system")):
        raise RuntimeError("Unexpected external operation")
    if event == "sqlite3.connect" and args[0] != ":memory:":
        raise RuntimeError("Only synthetic in-memory databases are allowed")


def _files(folder):
    return {path.relative_to(folder): path.stat().st_size for path in folder.rglob("*")
            if path.is_file() and path.suffix.lower() != ".pyc" and "__pycache__" not in path.parts}


def _compare(source, packaged):
    original = _files(source)
    output = _files(packaged)
    site = Path("Lib/site-packages")
    stubs = site / "cryptography/hazmat/bindings/_rust"
    optional = {site / "bin/cffi-gen-src.exe", site / "zstandard/__init__.pyi",
                site / "zstandard/py.typed", site / "cryptography/py.typed"}
    optional.update(p for p in original if p.parent in (stubs, stubs / "openssl") and p.suffix == ".pyi")
    if output.keys() != original.keys() - optional:
        raise RuntimeError("Unexpected runtime file set")
    for relative in output:
        with (source / relative).open("rb") as before, (packaged / relative).open("rb") as after:
            if hashlib.file_digest(before, "sha256").digest() != hashlib.file_digest(after, "sha256").digest():
                raise RuntimeError("Changed runtime file: " + str(relative))
    print(f"Runtime files {len(original)} -> {len(output)}, bytes {sum(original.values())} -> {sum(output.values())}")


def _exercise():
    import sqlite3
    import ssl
    import unicodedata
    import zoneinfo
    from cffi import FFI
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from zstandard import backend_c, backend_cffi

    ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ffi = FFI()
    ffi.cdef("typedef unsigned int quota_count;")
    if ffi.sizeof("quota_count") != 4 or not zoneinfo.ZoneInfo:
        raise RuntimeError("Unexpected runtime ABI")
    label = unicodedata.normalize("NFC", "\u4f59\u91cf")
    with closing(sqlite3.connect(":memory:")) as db:
        if db.execute("SELECT json_extract(json_array(?),'$[0]')", (label,)).fetchone() != (label,):
            raise RuntimeError("SQLite JSON round trip failed")
    data = label.encode("utf-8") * 1024
    box = AESGCM(AESGCM.generate_key(bit_length=256))
    nonce = bytes(12)
    if box.decrypt(nonce, box.encrypt(nonce, data, None), None) != data:
        raise RuntimeError("AES-GCM round trip failed")
    for backend in (backend_c, backend_cffi):
        frame = backend.ZstdCompressor().compress(data)
        if backend.get_frame_parameters(frame).content_size != len(data):
            raise RuntimeError("Zstandard frame size mismatch")
        with backend.ZstdDecompressor().stream_reader(io.BytesIO(frame)) as reader:
            if reader.read() != data:
                raise RuntimeError("Zstandard stream round trip failed")
    print("Verified SQLite JSON, Unicode, TLS context, zoneinfo, CFFI, AES-GCM and both zstandard backends")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.flags.isolated or not sys.dont_write_bytecode:
        raise SystemExit(__doc__)
    sys.addaudithook(_offline)
    output = Path(sys.executable).resolve().parent
    release = Path(sys.argv[1]).resolve(strict=True)
    if output == release or not (release / "python.exe").is_file():
        raise SystemExit(__doc__)
    _compare(release, output)
    _exercise()
