"""Install the pinned Windows x64 PostgreSQL distribution without running npm scripts."""

import hashlib
import tarfile
import tempfile
import sys
from pathlib import Path

import httpx

from database import PG

PACKAGE = "https://registry.npmjs.org/@embedded-postgres/windows-x64/-/windows-x64-17.12.0-beta.19.tgz"
SHA512 = "0406d1d2746cc8966cff8c0eedbe5fc85dc7b2b8537af128ef8cd4af99e6152fb35f5b3b31bac83954a8b347c64282cd9a93f52e38fe262934077243cfac71f7"


def install():
    with tempfile.TemporaryDirectory() as temp:
        archive = Path(temp) / "pg.tgz"
        if len(sys.argv) == 2:
            archive = Path(sys.argv[1])
        elif (PG / "postgres.exe").is_file() and (PG / "initdb.exe").is_file():
            print("PostgreSQL is already available")
            return
        else:
            archive.write_bytes(
                httpx.get(PACKAGE, timeout=120).raise_for_status().content
            )
        if hashlib.sha512(archive.read_bytes()).hexdigest() != SHA512:
            raise ValueError("Archive checksum mismatch")
        with tarfile.open(archive) as package:
            package.extractall(Path(temp) / "stage", filter="data")
        native = Path(temp) / "stage/package/native"
        for name in ("postgres.exe", "initdb.exe"):
            if not (native / "bin" / name).is_file():
                raise FileNotFoundError(name)
        if PG.parent.exists():
            print("Archive verified, existing directory left intact")
            return
        if PG.name != "bin":
            raise ValueError("Expected a bin directory")
        import shutil

        shutil.copytree(native, PG.parent)
        print("Installed", PG)


if __name__ == "__main__":
    install()
