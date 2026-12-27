"""Prepare the Windows x64 runtime. Does not access account files or change system Python."""
import hashlib
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

SCRIPTS = Path(__file__).resolve().parent
TARGET = SCRIPTS.parent / "src-tauri" / "python"
URL = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip"
SHA256 = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"


def check(folder):
    subprocess.run([str(folder / "python.exe"), "-I", "-B", "-c",
                    "import sys,sqlite3,ssl,zstandard,cryptography,cffi,pycparser;"
                    "from cryptography.hazmat.primitives.ciphers.aead import AESGCM;"
                    "from importlib.metadata import version;"
                    "assert sys.version_info[:3]==(3,12,10);"
                    "assert [version(x) for x in ('zstandard','cryptography','cffi','pycparser')]"
                    "==['0.26.0','50.0.1','2.1.1','3.12'];"
                    "print('Windows runtime checked',sys.version.split()[0])"], check=True)


def main():
    if sys.platform != "win32":
        raise SystemExit("Build this runtime on Windows x64.")
    if TARGET.exists():
        check(TARGET)
        return
    with TemporaryDirectory(dir=TARGET.parent, prefix=".runtime-") as root:
        archive = Path(root, "runtime.zip")
        with urlopen(URL, timeout=90) as response:
            data = response.read(20 * 1024 * 1024)
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise SystemExit("Embedded Python checksum mismatch.")
        archive.write_bytes(data)
        folder = Path(root, "python")
        with ZipFile(archive) as z:
            z.extractall(folder)
        site = folder / "Lib" / "site-packages"
        subprocess.run([sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
                        "install", "--only-binary=:all:", "--require-hashes", "--no-deps", "--no-compile",
                        "--platform", "win_amd64", "--python-version", "3.12", "--implementation", "cp",
                        "--target", str(site), "-r", str(SCRIPTS / "embedded-requirements.txt")], check=True)
        (folder / "python312._pth").write_text(
            "python312.zip\n.\nLib\\site-packages\nimport site\n", encoding="ascii")
        check(folder)
        folder.rename(TARGET)


if __name__ == "__main__":
    main()
