import codecs
import re
import tomllib
from collections.abc import Iterable, Iterator
from importlib.metadata import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPO_ROOT = Path(__file__).resolve().parents[3]
SCANNED_DIRS = ("server/src", "server/migrations", "server/evals", "web", "contracts", "examples", "deploy", ".github")
SCANNED_FILES = (
    "compose.dev.yml",
    "Makefile",
    "Procfile.dev",
    ".env.example",
    "server/Dockerfile",
    "server/.dockerignore",
    "server/pyproject.toml",
    "server/.env.example",
    "server/alembic.ini",
    "server/.importlinter",
)
WEB_SKIPPED_DIRS = {"node_modules", ".next", "test-results", "playwright-report", ".lighthouse"}
LOCALES_DIR = "server/src/kahiye/locales"
PATTERNS = [codecs.decode(p, "rot13") for p in (REPO_ROOT / "server/tests/guard_patterns.txt").read_text().split()]
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
S3_KEY_MARKERS = ("{tenant_id}/",)
EMAIL_MARKERS = ("smtplib", "send_email(")
FAULTS_MARKERS = ("policies.faults",)
FAULTS_READER = "server/src/kahiye/engine/faults.py"
VOICE_URL_PATTERNS = ["wss://", "ws://", "https://voice.", "voice.{", ".voice_base_url"]
VOICE_URL_OWNERS = ("server/src/kahiye/core/urls.py", "server/src/kahiye/core/settings.py")


def scanned_files(root: Path = REPO_ROOT) -> Iterator[Path]:
    paths = [root / name for name in SCANNED_FILES]
    paths += [path for name in SCANNED_DIRS for path in sorted((root / name).rglob("*"))]
    for path in paths:
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(root).parts
        if rel[0] == "web" and WEB_SKIPPED_DIRS.intersection(rel[1:]):
            continue
        try:
            path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        yield path


def find_literals(files: Iterable[Path], patterns: list[str], root: Path = REPO_ROOT) -> list[str]:
    hits = []
    for path in files:
        text = path.read_text(encoding="utf-8").lower()
        hits += [f"{path.relative_to(root).as_posix()}: {p}" for p in patterns if p.lower() in text]
    return hits


def find_devanagari(files: Iterable[Path], allowed_prefix: str, root: Path = REPO_ROOT) -> list[str]:
    return [
        rel
        for path in files
        if not (rel := path.relative_to(root).as_posix()).startswith(allowed_prefix + "/")
        and DEVANAGARI.search(path.read_text(encoding="utf-8"))
    ]


def find_outside(markers: tuple[str, ...], allowed: str, root: Path = REPO_ROOT) -> list[str]:
    return [
        rel
        for path in sorted((root / "server/src").rglob("*.py"))
        if (rel := path.relative_to(root).as_posix()) != allowed
        and any(marker in path.read_text(encoding="utf-8") for marker in markers)
    ]


def find_voice_urls(files: Iterable[Path], root: Path = REPO_ROOT) -> list[str]:
    owners = {root / path for path in VOICE_URL_OWNERS}
    src = root / "server/src"
    return find_literals([f for f in files if f.is_relative_to(src) and f not in owners], VOICE_URL_PATTERNS, root)


def test_guards_catch_planted_literals_and_devanagari(tmp_path):
    src = tmp_path / "server/src/kahiye"
    (src / "locales").mkdir(parents=True)
    (src / "__pycache__").mkdir()
    (tmp_path / "docs").mkdir()
    planted = PATTERNS[0].upper()
    (src / "planted.py").write_text(f'NAME = "{planted}"\n', encoding="utf-8")
    (src / "greeting.py").write_text('HELLO = "नमस्ते"\n', encoding="utf-8")
    (src / "locales/starter.json").write_text('{"hello": "नमस्ते"}\n', encoding="utf-8")
    (src / "__pycache__/cached.txt").write_text(f"{planted} नमस्ते\n", encoding="utf-8")
    (src / "blob.bin").write_bytes(b"\xff\xfe" + planted.encode())
    (tmp_path / "docs/notes.md").write_text(f"{planted} नमस्ते\n", encoding="utf-8")
    (tmp_path / "compose.dev.yml").write_text(f"# {planted}\n", encoding="utf-8")
    (tmp_path / ".env").write_text(f"NAME={planted}\n", encoding="utf-8")

    files = list(scanned_files(tmp_path))

    assert find_literals(files, PATTERNS, tmp_path) == [
        f"compose.dev.yml: {PATTERNS[0]}",
        f"server/src/kahiye/planted.py: {PATTERNS[0]}",
    ]
    assert find_devanagari(files, LOCALES_DIR, tmp_path) == ["server/src/kahiye/greeting.py"]


def test_guard_scan_skips_web_build_and_dependency_dirs(tmp_path):
    for name in (*WEB_SKIPPED_DIRS, "app"):
        (tmp_path / "web" / name).mkdir(parents=True)
        (tmp_path / "web" / name / "x.js").write_text(f"{PATTERNS[0]}\n", encoding="utf-8")
    scanned = [p.relative_to(tmp_path).as_posix() for p in scanned_files(tmp_path)]
    assert scanned == ["web/app/x.js"]
    assert find_literals(scanned_files(tmp_path), PATTERNS, tmp_path) == [f"web/app/x.js: {PATTERNS[0]}"]


def test_no_tenant_literals_in_shipped_code():
    assert find_literals(scanned_files(), PATTERNS) == []


def test_devanagari_only_under_locales():
    assert find_devanagari(scanned_files(), LOCALES_DIR) == []


def test_every_pinned_extra_exists():
    project = tomllib.loads((REPO_ROOT / "server/pyproject.toml").read_text())
    pins = [Requirement(line) for line in project["project"]["dependencies"] + project["dependency-groups"]["dev"]]
    missing = [
        f"{pin.name}[{extra}]"
        for pin in pins
        for extra in pin.extras
        if canonicalize_name(extra)
        not in {canonicalize_name(e) for e in metadata(pin.name).get_all("Provides-Extra") or []}
    ]
    assert missing == []


def test_code_guards_catch_planted_usages(tmp_path):
    src = tmp_path / "server/src/kahiye"
    (src / "core").mkdir(parents=True)
    (src / "core/storage.py").write_text('KEY = f"{tenant_id}/exports"\n', encoding="utf-8")
    (src / "core/email.py").write_text("client.send_email(**message)\n", encoding="utf-8")
    (src / "engine").mkdir()
    (src / "engine/faults.py").write_text("faults = compiled.policies.faults\n", encoding="utf-8")
    (src / "rogue.py").write_text(
        'import smtplib\nKEY = f"{tenant_id}/copy.wav"\nif call.policies.faults:\n    pass\n', encoding="utf-8"
    )
    assert find_outside(S3_KEY_MARKERS, "server/src/kahiye/core/storage.py", tmp_path) == ["server/src/kahiye/rogue.py"]
    assert find_outside(EMAIL_MARKERS, "server/src/kahiye/core/email.py", tmp_path) == ["server/src/kahiye/rogue.py"]
    assert find_outside(FAULTS_MARKERS, FAULTS_READER, tmp_path) == ["server/src/kahiye/rogue.py"]


def test_s3_keys_are_built_only_by_core_storage():
    assert find_outside(S3_KEY_MARKERS, "server/src/kahiye/core/storage.py") == []


def test_email_is_sent_only_by_core_email():
    assert find_outside(EMAIL_MARKERS, "server/src/kahiye/core/email.py") == []


def test_policies_faults_is_read_only_in_engine_faults():
    assert find_outside(FAULTS_MARKERS, FAULTS_READER) == []


def test_voice_urls_are_built_only_by_core_urls(tmp_path):
    core = tmp_path / "server/src/kahiye/core"
    engine = tmp_path / "server/src/kahiye/engine"
    migrations = tmp_path / "server/migrations"
    for directory in (core, engine, migrations):
        directory.mkdir(parents=True)
    (core / "urls.py").write_text('SCHEMES = {"https://": "wss://", "http://": "ws://"}\n')
    (core / "settings.py").write_text('DEFAULT = "https://voice.{base_domain}"\n')
    (engine / "answer.py").write_text('STREAM = f"wss://{host}/plivo/media"\n')
    (engine / "hangup.py").write_text('URL = f"https://voice.{domain}/plivo/hangup"\n')
    (migrations / "0001_x.py").write_text('URL = "wss://example.test"\n')

    assert find_voice_urls(scanned_files(tmp_path), tmp_path) == [
        "server/src/kahiye/engine/answer.py: wss://",
        "server/src/kahiye/engine/hangup.py: https://voice.",
        "server/src/kahiye/engine/hangup.py: voice.{",
    ]
    assert find_voice_urls(scanned_files()) == []


def test_voice_url_guard_flags_raw_voice_base_url_access(tmp_path):
    core = tmp_path / "server/src/kahiye/core"
    engine = tmp_path / "server/src/kahiye/engine"
    for directory in (core, engine):
        directory.mkdir(parents=True)
    (core / "urls.py").write_text('url = settings.voice_base_url.rstrip("/") + path\n')
    (engine / "answer.py").write_text('url = f"{settings.voice_base_url}/plivo/answer"\n')

    assert find_voice_urls(scanned_files(tmp_path), tmp_path) == ["server/src/kahiye/engine/answer.py: .voice_base_url"]
    assert find_voice_urls(scanned_files()) == []
