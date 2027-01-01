"""tools/uv_cooldown.py edits pyproject.toml unattended, so every edit is checked
against a re-parse, and the guard itself is shown to fire on a damaged edit."""

import io
import re
import sys
import tarfile
import tomllib
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import uv_cooldown as uc

ROOT = Path(__file__).resolve().parent.parent

BASE = """\
[project]
name = "x"
dependencies = ["pillow==12.3.0"]

[dependency-groups]
dev = ["ruff==0.16.10", "pytest==9.1.1"]

[tool.uv]
exclude-newer = "7 days"

[tool.uv.exclude-newer-package]
# Header comment that must survive every edit.

[tool.ruff]
line-length = 100
"""

NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)


def _parsed(text: str) -> dict[str, str]:
    return uc.entries(tomllib.loads(text))


def test_add_then_remove_round_trips() -> None:
    added = uc.add_entries(BASE, {"ruff": ("2026-10-09T19:47:30Z", "ruff 0.17.0: fix")})
    assert _parsed(added) == {"ruff": "2026-10-09T19:47:30Z"}
    assert tomllib.loads(added)["tool"]["ruff"]["line-length"] == 100
    assert uc.remove_entries(added, ["ruff"]) == BASE


def test_replacing_an_entry_keeps_one_line_and_one_comment() -> None:
    once = uc.add_entries(BASE, {"ruff": ("2026-10-09T19:47:30Z", "first")})
    twice = uc.add_entries(once, {"ruff": ("2026-10-10T00:00:00Z", "second")})
    assert _parsed(twice) == {"ruff": "2026-10-10T00:00:00Z"}
    assert "first" not in twice
    assert "Header comment" in twice


def test_matured_uses_the_cooldown_and_skips_other_forms() -> None:
    current = {
        "old": (NOW - timedelta(days=7)).isoformat(),
        "young": (NOW - timedelta(days=6, hours=23)).isoformat(),
        "off": "false",
        "relative": "30 days",
    }
    assert uc.matured(current, timedelta(days=7), NOW) == ["old"]


def test_cutoff_is_one_second_past_the_last_upload() -> None:
    last = datetime(2026, 10, 9, 19, 47, 29, 248971, tzinfo=UTC)
    first = datetime(2026, 10, 9, 19, 46, 38, tzinfo=UTC)
    assert uc.cutoff_for([last, first]) == datetime(2026, 10, 9, 19, 47, 30, tzinfo=UTC)


def test_cooldown_formats() -> None:
    for value, expected in [("7 days", 7), ("1 week", 7), ("P7D", 7), ("168 hours", 7)]:
        data = {"tool": {"uv": {"exclude-newer": value}}}
        assert uc.cooldown(data) == timedelta(days=expected)
    with pytest.raises(ValueError):
        uc.cooldown({"tool": {"uv": {"exclude-newer": "2026-10-01T00:00:00Z"}}})


def test_changed_pins_includes_build_system_requires() -> None:
    base = tomllib.loads(BASE)
    head = tomllib.loads(BASE)

    base["build-system"] = {"requires": ["hatchling==1.32.0"]}
    head["build-system"] = {"requires": ["hatchling==1.33.0"]}

    assert uc.changed_pins(base, head) == {"hatchling": "1.33.0"}


def test_changed_pins_reports_only_moved_pins() -> None:
    head = BASE.replace("ruff==0.16.10", "ruff==0.17.0")
    assert uc.changed_pins(tomllib.loads(BASE), tomllib.loads(head)) == {"ruff": "0.17.0"}


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Foo_Bar.Baz", "foo-bar-baz"),
        ("FOO---bar___BAZ...QuX", "foo-bar-baz-qux"),
    ],
)
def test_normalize_uses_pep503_rules(name: str, expected: str) -> None:
    assert uc.normalize(name) == expected


def test_pins_includes_optional_dependencies_and_extras() -> None:
    project = tomllib.loads(
        """\
[project]
dependencies = ["requests==2.32.0"]

[project.optional-dependencies]
docs = ["Foo_Bar.Baz[extra]==1.2.3"]
"""
    )

    assert uc.pins(project) == {
        "requests": "2.32.0",
        "foo-bar-baz": "1.2.3",
    }


def test_changed_pins_cli_prints_updates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = tmp_path / "base.toml"
    head = tmp_path / "head.toml"
    base.write_text(BASE, encoding="utf-8")
    head.write_text(BASE.replace("ruff==0.16.10", "ruff==0.17.0"), encoding="utf-8")

    assert uc.main(["--pyproject", str(head), "changed-pins", str(base)]) == 0

    captured = capsys.readouterr()
    assert captured.out == "ruff==0.17.0\n"
    assert captured.err == ""


def test_prune_cli_removes_matured_entries(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "pyproject.toml"
    cutoff = (NOW - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    path.write_text(uc.add_entries(BASE, {"ruff": (cutoff, "matured fix")}), encoding="utf-8")

    assert uc.main(["--pyproject", str(path), "prune", "--now", NOW.isoformat()]) == 0

    captured = capsys.readouterr()
    assert captured.out == "ruff\n"
    assert captured.err == ""
    assert path.read_text(encoding="utf-8") == BASE


def test_same_versions_cli_exit_codes_and_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = tmp_path / "old.lock"
    new = tmp_path / "new.lock"
    old.write_text('[[package]]\nname = "ruff"\nversion = "0.16.10"\n', encoding="utf-8")
    new.write_text(old.read_text(encoding="utf-8"), encoding="utf-8")

    assert uc.main(["same-versions", str(old), str(new)]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""

    new.write_text('[[package]]\nname = "ruff"\nversion = "0.17.0"\n', encoding="utf-8")
    assert uc.main(["same-versions", str(old), str(new)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "versions changed: removed [('ruff', '0.16.10')], added [('ruff', '0.17.0')]\n"
    )


@pytest.mark.parametrize(
    ("old_pin", "new_pin", "requested", "exempted", "expected"),
    [
        ("1.32.0", "1.33.0", ["hatchling==1.33.0"], "hatchling", 1),
        ("1.32.0", "1.33.0", ["setuptools==80.0.0"], "setuptools", 0),
        ("1.33.0", "1.33.0", ["hatchling==1.33.0"], "hatchling", 0),
        ("1.32.0", "1.33.0", ["hatchling==1.33.0", "setuptools==80.0.0"], "setuptools", 0),
    ],
)
def test_same_versions_cli_checks_requested_build_system_pin(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    old_pin: str,
    new_pin: str,
    requested: list[str],
    exempted: str,
    expected: int,
) -> None:
    old_lock = tmp_path / "old.lock"
    new_lock = tmp_path / "new.lock"
    old_project = tmp_path / "old.toml"
    new_project = tmp_path / "new.toml"
    lock = '[[package]]\nname = "ruff"\nversion = "0.16.10"\n'
    old_lock.write_text(lock, encoding="utf-8")
    new_lock.write_text(lock, encoding="utf-8")
    base = BASE + f'\n[build-system]\nrequires = ["hatchling=={old_pin}"]\n'
    old_project.write_text(
        uc.add_entries(base, {"hatchling": ("2026-10-01T00:00:00Z", "older fix")}),
        encoding="utf-8",
    )
    head = BASE + f'\n[build-system]\nrequires = ["hatchling=={new_pin}"]\n'
    new_project.write_text(
        uc.add_entries(head, {exempted: ("2026-10-09T19:47:30Z", "test")}), encoding="utf-8"
    )

    assert (
        uc.main(
            [
                "same-versions",
                str(old_lock),
                str(new_lock),
                "--old-pyproject",
                str(old_project),
                "--new-pyproject",
                str(new_project),
                "--build-system-pins",
                *requested,
            ]
        )
        == expected
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    if expected:
        assert captured.err == "build requirements changed: [('hatchling', '1.33.0')]\n"
    else:
        assert captured.err == ""


@pytest.mark.parametrize(
    "entry",
    [
        "ruff = '2026-10-09T19:47:30Z'\n",
        'ruff = "2026-10-09T19:47:30Z" # temp\n',
    ],
)
def test_prune_handles_single_quotes_and_inline_comments(tmp_path: Path, entry: str) -> None:
    path = tmp_path / "pyproject.toml"

    original = BASE.replace(
        "# Header comment that must survive every edit.\n",
        "# Header comment that must survive every edit.\n\n# temporary entry\n" + entry,
    )

    path.write_text(original, encoding="utf-8")

    assert uc.prune(path, NOW + timedelta(days=5)) == ["ruff"]
    assert path.read_text(encoding="utf-8") == BASE


def test_cutoff_normalizes_upload_time_to_utc() -> None:
    last = datetime.fromisoformat("2026-10-09T21:47:29.248971+02:00")

    assert uc.cutoff_for([last]) == datetime(2026, 10, 9, 19, 47, 30, tzinfo=UTC)


def test_exempt_and_prune_end_to_end(tmp_path: Path) -> None:
    path = tmp_path / "pyproject.toml"
    original = "# Atualização — café ☕\n" + BASE
    path.write_text(original, encoding="utf-8")
    young = [datetime(2026, 10, 9, 19, 47, 29, tzinfo=UTC)]
    old = [datetime(2026, 9, 1, tzinfo=UTC)]
    times = {"ruff": young, "pytest": old}

    def lookup(name: str, version: str) -> list[datetime]:
        return times[name]

    assert uc.exempt(path, ["ruff==0.17.0", "pytest==9.1.1"], NOW, lookup, "fix") == ["ruff"]
    assert uc.prune(path, NOW) == []
    assert uc.prune(path, NOW + timedelta(days=5)) == ["ruff"]
    assert path.read_text(encoding="utf-8") == original


def test_outcome_guard_refuses_a_damaged_edit(tmp_path: Path) -> None:
    """The negative control: a remover that drops the header orphans the entries."""
    added = uc.add_entries(
        BASE, {"a": ("2026-10-01T00:00:00Z", "a"), "b": ("2026-10-02T00:00:00Z", "b")}
    )
    damaged = added.replace(uc.TABLE + "\n", "")
    with pytest.raises((SystemExit, tomllib.TOMLDecodeError, ValueError)):
        uc.assert_entries(damaged, {"b": "2026-10-02T00:00:00Z"})
    wrong = uc.remove_entries(added, ["a", "b"])
    with pytest.raises(SystemExit):
        uc.assert_entries(wrong, {"b": "2026-10-02T00:00:00Z"})


def renovate_writes_uv_exceptions(tarball: bytes) -> bool:
    """Flag the uv exception setting for review when it appears in the manager."""
    with tarfile.open(fileobj=io.BytesIO(tarball)) as tar:
        for member in tar.getmembers():
            if re.fullmatch(r"package/dist/modules/manager/pep621/.*\.js", member.name):
                handle = tar.extractfile(member)
                if handle and b"exclude-newer-package" in handle.read():
                    return True
    return False


def _tarball(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return out.getvalue()


def test_expiry_signal_fires_on_a_renovate_that_has_the_feature() -> None:
    uv_js = "package/dist/modules/manager/pep621/processors/uv.js"
    assert renovate_writes_uv_exceptions(
        _tarball({uv_js: b'uv["exclude-newer-package"] = entries;'})
    )
    # Renovate 45 uses this flag to pin upgrades without changing the cooldown.
    assert not renovate_writes_uv_exceptions(
        _tarball({uv_js: b"if (dep.isVulnerabilityAlert) deps.push(pinnedUpgrade(dep));"})
    )
    assert not renovate_writes_uv_exceptions(_tarball({uv_js: b"const cmd = 'uv lock';"}))


def test_renovate_still_lacks_uv_security_exceptions() -> None:
    """Workaround expiry for tools/uv_cooldown.py.

    Tracked in https://github.com/martinfrancois/guideprint/issues/40.

    When this fails, the Renovate version pinned in ci.yml mentions the uv
    exception setting. Confirm it writes the exceptions on a security PR,
    then delete tools/uv_cooldown.py, its workflows and this test.
    """
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    match = re.search(r"--package renovate@(\d+\.\d+\.\d+)", ci)
    assert match, "ci.yml no longer pins renovate; point this test at the new pin"
    version = match.group(1)
    url = f"https://registry.npmjs.org/renovate/-/renovate-{version}.tgz"
    with urllib.request.urlopen(url, timeout=60) as response:
        tarball = response.read()
    assert not renovate_writes_uv_exceptions(tarball), (
        f"Renovate {version} mentions uv cooldown exceptions. "
        "Check a security PR before removing the workaround."
    )


def test_prune_now_position(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[datetime] = []

    def record(path: Path, now: datetime) -> list[str]:
        seen.append(now)
        return []

    monkeypatch.setattr(uc, "prune", record)
    stamp = "2026-10-12T00:00:00Z"
    assert uc.main(["prune", "--now", stamp]) == 0
    assert uc.main(["--now", stamp, "prune"]) == 0
    assert seen == [datetime.fromisoformat(stamp)] * 2


@pytest.mark.parametrize(
    "args",
    [
        ["prune", "--now", "2026-10-12"],
        ["exempt", "a"],
        ["exempt", "a=="],
        ["exempt", "==1"],
        ["exempt", "a>=1"],
        ["exempt", "a==1", "b==2.*"],
        ["exempt", "a/b==1"],
        ["exempt", "a==1,"],
        ["exempt", "a==1..2"],
        ["exempt", "a==1+cpu+cu"],
    ],
)
def test_invalid_cli_input(args: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uc, "exempt", lambda *_: pytest.fail("looked up a malformed pin"))
    with pytest.raises(SystemExit) as exc:
        uc.main(args)
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "spec",
    [
        "ruff==0.17.0",
        "ruff==V1.2.3",
        "typing_extensions==5.0rc1",
        "a==1!2.0.post1.dev2",
        "a==1+cu.1",
    ],
)
def test_exempt_accepts_exact_pins(spec: str, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def record(path: Path, requested: list[str], *_: object) -> list[str]:
        seen.extend(requested)
        return []

    monkeypatch.setattr(uc, "exempt", record)
    assert uc.main(["exempt", spec]) == 0
    assert seen == [spec]
