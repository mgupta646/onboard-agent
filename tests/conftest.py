import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def acme(tmp_path) -> Path:
    dst = tmp_path / "acme_corp"
    shutil.copytree(ROOT / "data" / "customers" / "acme_corp", dst, ignore=shutil.ignore_patterns("specs", "out"))
    return dst


@pytest.fixture
def globex(tmp_path) -> Path:
    dst = tmp_path / "globex_gmbh"
    shutil.copytree(ROOT / "data" / "customers" / "globex_gmbh", dst, ignore=shutil.ignore_patterns("specs", "out"))
    return dst
