
"""Tests de construction, de contenu et d'installation des distributions."""

import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def build_distributions(output_dir: Path) -> tuple[Path, Path]:
    """Build wheel and source distribution."""
    subprocess.run(
        [
            sys.executable,
            "-m",
            "build",
            "--sdist",
            "--wheel",
            "--outdir",
            str(output_dir),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    wheels = list(output_dir.glob("*.whl"))
    sdists = list(output_dir.glob("*.tar.gz"))

    assert len(wheels) == 1, f"Wheel attendu, trouvés : {wheels}"
    assert len(sdists) == 1, f"Sdist attendu, trouvés : {sdists}"

    return wheels[0], sdists[0]


def install_and_check(archive: Path, target: Path, workdir: Path) -> None:
    """Install an archive and import the package outside the source tree."""
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--no-build-isolation",
            "--target",
            str(target),
            str(archive),
        ],
        cwd=workdir,
        check=True,
        capture_output=True,
        text=True,
    )

    check_code = (
        "import sys; "
        f"sys.path.insert(0, {str(target)!r}); "
        "import irrigation_edge_ai; "
        "from pathlib import Path; "
        "package = Path(irrigation_edge_ai.__file__).resolve(); "
        f"assert package.is_relative_to(Path({str(target)!r}).resolve()), package; "
        "print(package)"
    )

    result = subprocess.run(
        [sys.executable, "-I", "-c", check_code],
        cwd=workdir,
        check=True,
        capture_output=True,
        text=True,
    )

    assert "irrigation_edge_ai" in result.stdout


def test_wheel_contains_python_package(tmp_path: Path) -> None:
    """The wheel must contain the importable Python package."""
    wheel, _ = build_distributions(tmp_path / "dist")

    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()

    assert "irrigation_edge_ai/__init__.py" in names
    assert "irrigation_edge_ai/__main__.py" in names


def test_sdist_contains_python_sources(tmp_path: Path) -> None:
    """The source distribution must contain the package sources."""
    _, sdist = build_distributions(tmp_path / "dist")

    with tarfile.open(sdist, "r:gz") as archive:
        names = archive.getnames()

    assert any(
        name.endswith("/src/irrigation_edge_ai/__init__.py")
        for name in names
    )
    assert any(
        name.endswith("/src/irrigation_edge_ai/__main__.py")
        for name in names
    )


def test_wheel_can_be_installed_and_imported(tmp_path: Path) -> None:
    """The built wheel must work outside the repository."""
    wheel, _ = build_distributions(tmp_path / "dist")

    install_and_check(
        wheel,
        tmp_path / "wheel-install",
        tmp_path,
    )


def test_sdist_can_be_installed_and_imported(tmp_path: Path) -> None:
    """The built source archive must be installable."""
    _, sdist = build_distributions(tmp_path / "dist")

    install_and_check(
        sdist,
        tmp_path / "sdist-install",
        tmp_path,
    )
