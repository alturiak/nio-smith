"""
Helps preparing a release: sets the version everywhere, builds the wheels of the Rust module `smith_matrix`, the container
image and the Debian packages, and attaches wheels and packages to the release on code.pack.rocks.

    python3 tools/release.py version 1.0.0   # set the version for the release commit
    python3 tools/release.py lock            # resolve the Python packages again, into requirements.lock
    python3 tools/release.py wheel           # build the wheels into dist/, from the release commit, and set their checksums
    python3 tools/release.py image           # build the container image nio-smith:<version> for all architectures
    python3 tools/release.py deb             # build the Debian packages into dist/
    python3 tools/release.py push            # publish the container image and the APT packages
    python3 tools/release.py upload v1.0.0   # attach wheels and packages to the release (draft or published) of the tag

All of them take `--arch x86_64` or `--arch aarch64` for only one architecture, except `version`, `lock` and `upload`.

`version` sets the version in pyproject.toml (the bot's), rust/Cargo.toml and rust/Cargo.lock (the module's, which has
to match the bot's), the URLs of the wheels in requirements.txt and pyproject.toml, and the tag in docs/SETUP.md.

`lock` resolves the newest versions of all packages the bot and its bundled plugins require, for the versions in PYTHONS on
Linux x86_64 and aarch64, and writes them to requirements.lock with the checksums of all their files on PyPI. `image` and
`deb` install exactly these. Run the release tests with them.

`wheel` builds abi3 wheels for Python 3.13 and later on Linux x86_64 and aarch64 (manylinux_2_28, glibc 2.28 and later)
with maturin in its container (ghcr.io/pyo3/maturin) under Podman, for aarch64 with zig as the cross compiler, and checks
that they import with the version of the bot. It adds their SHA-256 checksums to their URLs in requirements.txt and requirements.lock, which pip
checks when installing them: commit that before tagging the release. Cargo's downloads are kept in the Podman volume
`nio-smith-cargo`, its build in rust/target/manylinux.

`image` and `deb` contain the files of the current commit, the wheels in dist/ and all packages the bot and its plugins
require. `image` makes a manifest list with an image per architecture, see packaging/Containerfile. `deb` needs dpkg-deb.
The packages depend on Debian's Python packages (DEBIAN_PACKAGES) and only contain those Debian doesn't have, or only too old (BUNDLED).

aarch64 images and wheels are run with QEMU on x86_64 (Debian: qemu-user-binfmt).

`upload` attaches the files to the release of the tag, replacing earlier uploads of the same names. Attach them to the
draft before publishing the release, the workflow copying releases to GitHub copies them with it. Needs a token
of code.pack.rocks with write access to the repository in CODE_PACK_ROCKS_TOKEN, or in ~/.config/code.pack.rocks/token.

`push` publishes the image as <version>, <major> and latest in the container registry of code.pack.rocks, and the packages
in its APT repository, which it signs: only do that once the release is published. Its token needs write access to packages.
"""

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

REPOSITORY: Path = Path(__file__).resolve().parent.parent
DIST: Path = REPOSITORY / "dist"
SERVER: str = "https://code.pack.rocks"
OWNER: str = "alturiak"
# one distribution for all versions of Debian, as the package supports them all
APT_DISTRIBUTION: str = "stable"
APT_COMPONENT: str = "main"
MAINTAINER: str = "alturiak <alturiak@code.pack.rocks>"
RELEASE_URL: str = "https://code.pack.rocks/alturiak/nio-smith/releases/tag/v{version}"
PACKAGING: Path = REPOSITORY / "packaging"
LOCK: Path = REPOSITORY / "requirements.lock"
API: str = "https://code.pack.rocks/api/v1/repos/alturiak/nio-smith"
DOWNLOAD_URL: str = "https://code.pack.rocks/alturiak/nio-smith/releases/download/v{version}/{wheel}"
TOKEN_FILE: Path = Path.home() / ".config" / "code.pack.rocks" / "token"
IMAGE: str = "ghcr.io/pyo3/maturin"
# the architectures by the names Python uses, with those of Debian and containers
ARCHITECTURES: dict[str, str] = {"x86_64": "amd64", "aarch64": "arm64"}
# the versions of Python the Debian packages support: of Debian 13 (stable) and 14 (testing)
PYTHONS: list[str] = ["3.13", "3.14"]
# the Debian packages of the requirements, by their names on PyPI, with the versions in Debian stable, which the release
# tests are run with. They're older than the ones in requirements.txt, but Debian fixes their security issues
DEBIAN_PACKAGES: dict[str, tuple[str, str]] = {
    "aiohttp": ("python3-aiohttp", "3.11.16"),
    "certifi": ("python3-certifi", "2025.1.31"),
    "cryptography": ("python3-cryptography", "43.0.0"),
    "dnspython": ("python3-dnspython", "2.7.0"),
    "feedparser": ("python3-feedparser", "6.0.11"),
    "filelock": ("python3-filelock", "3.18.0"),
    "humanize": ("python3-humanize", "4.12.1"),
    "idna": ("python3-idna", "3.10"),
    "jsonpickle": ("python3-jsonpickle", "4.0.2"),
    "markdown-it-py": ("python3-markdown-it", "3.0.0"),
    "multidict": ("python3-multidict", "6.4.3"),
    "pillow": ("python3-pil", "11.1.0"),
    "pyyaml": ("python3-yaml", "6.0.2"),
    "rapidfuzz": ("python3-rapidfuzz", "3.12.2"),
    "requests": ("python3-requests", "2.32.3"),
    "soupsieve": ("python3-soupsieve", "2.7"),
    "uvloop": ("python3-uvloop", "0.21.0"),
    "yarl": ("python3-yarl", "1.19.0"),
}
# those Debian doesn't have, or only in a version the bot doesn't work with (dateparser: e.g. "next friday 8pm"), part of
# the package. Their own requirements are in BUNDLED_REQUIRE
BUNDLED: list[str] = ["dateparser", "howlongtobeatpy", "urlextract"]
BUNDLED_REQUIRE: str = "python3-bs4, python3-dateutil, python3-platformdirs, python3-regex (>= 0.1.20240911), python3-tz, python3-tzlocal, python3-uritools"
# the files of a commit the bot needs to run
APP_FILES: list[str] = ["LICENSE", "core", "main.py", "plugins", "pyproject.toml", "sample.config.yaml", "smith_api"]
# the comment in requirements.txt and pyproject.toml followed by the line of the wheel
WHEEL_COMMENT: str = "# the Matrix client, the module smith_matrix"
WHEEL_MARKER: str = 'sys_platform == "linux" and platform_machine == "{arch}"'


def wheel_name(version: str, arch: str) -> str:
    return f"smith_matrix-{version}-cp313-abi3-manylinux_2_28_{arch}.whl"


def deb_name(version: str, arch: str) -> str:
    return f"nio-smith_{version}-1_{ARCHITECTURES[arch]}.deb"


def checksum(wheel: Path) -> str:
    return hashlib.sha256(wheel.read_bytes()).hexdigest()


def wheel_url(version: str, arch: str) -> str:
    return DOWNLOAD_URL.format(version=version, wheel=wheel_name(version, arch))


def wheel_requirement(version: str, arch: str, sha256: str | None = None) -> str:
    """A wheel's line in requirements.txt, with its checksum once it's built"""
    return f"smith_matrix @ {wheel_url(version, arch)}{f'#sha256={sha256}' if sha256 else ''} ; {WHEEL_MARKER.format(arch=arch)}"


def bot_version() -> str:
    with open(REPOSITORY / "pyproject.toml", "rb") as f:
        return tomllib.load(f)["tool"]["poetry"]["version"]


def module_version() -> str:
    with open(REPOSITORY / "rust" / "Cargo.toml", "rb") as f:
        return tomllib.load(f)["package"]["version"]


def replace(path: Path, pattern: str, replacement: str, count: int = 1) -> None:
    """Replace a pattern in a file, which has to occur `count` times"""

    text = path.read_text()
    new, found = re.subn(pattern, replacement, text, flags=re.MULTILINE)
    if found != count:
        sys.exit(f"{path.relative_to(REPOSITORY)}: expected {count} occurrence(s) of {pattern!r}, found {found}")
    path.write_text(new)


def set_wheel_lines(path: Path, new: list[str]) -> None:
    """Set the lines of the wheels following WHEEL_COMMENT and the comment's further lines, adding them if they're missing"""

    lines = path.read_text().splitlines()
    try:
        index = next(i for i, text in enumerate(lines) if text.startswith(WHEEL_COMMENT))
    except StopIteration:
        sys.exit(f"{path.relative_to(REPOSITORY)} has no line starting with {WHEEL_COMMENT!r}")
    while index + 1 < len(lines) and lines[index + 1].startswith("#"):
        index += 1
    end = index + 1
    while end < len(lines) and lines[end].startswith("smith_matrix"):
        end += 1
    lines[index + 1 : end] = new
    path.write_text("\n".join(lines) + "\n")


def set_version(version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        sys.exit(f"{version!r} isn't a version like 0.2.0")

    replace(REPOSITORY / "pyproject.toml", r'^(version = )"[^"]*"', rf'\1"{version}"')
    replace(REPOSITORY / "rust" / "Cargo.toml", r'^(version = )"[^"]*"', rf'\1"{version}"')
    replace(REPOSITORY / "rust" / "Cargo.lock", r'^(name = "smith_matrix"\nversion = )"[^"]*"', rf'\1"{version}"')
    replace(REPOSITORY / "docs" / "SETUP.md", r"(--branch |git checkout |refs/tags/|raw/tag/)v\d+\.\d+\.\d+", rf"\1v{version}", count=5)

    # the lines following the comment are the wheels', without checksums until they're built
    for path in (REPOSITORY / "requirements.txt", LOCK):
        set_wheel_lines(path, [wheel_requirement(version, arch) for arch in ARCHITECTURES])
    urls = ", ".join(f"{{ url = \"{wheel_url(version, arch)}\", markers = '{WHEEL_MARKER.format(arch=arch)}' }}" for arch in ARCHITECTURES)
    set_wheel_lines(REPOSITORY / "pyproject.toml", [f"smith_matrix = [{urls}]"])
    print(f"Set the version to {version}: pyproject.toml, rust/Cargo.toml, rust/Cargo.lock, requirements.txt, docs/SETUP.md")


def git(*args: str, check: bool = True) -> str:
    return subprocess.run(["git", "-C", str(REPOSITORY), *args], check=check, capture_output=True, text=True).stdout.strip()


def run(*command: str | Path) -> None:
    print("Running:", " ".join(str(word) for word in command), flush=True)
    subprocess.run([str(word) for word in command], check=True)


def build_wheel(arch: str, version: str) -> None:
    command = ["build", "--release", "--locked", "--compatibility", "manylinux_2_28", "--out", "/io/target/manylinux/wheels"]
    entrypoint: list[str] = []
    if arch != os.uname().machine:
        target = f"{arch}-unknown-linux-gnu"
        maturin = " ".join(["maturin", *command, "--zig", "--target", target, "--interpreter", "python3.13"])
        python = "/opt/python/cp313-cp313/bin"
        script = f"set -e; {python}/python -m pip install -q --root-user-action=ignore ziglang; rustup target add {target}; PATH={python}:$PATH {maturin}"
        entrypoint, command = ["--entrypoint", "bash"], ["-c", script]
    volumes = ["--volume", f"{REPOSITORY / 'rust'}:/io:Z", "--volume", "nio-smith-cargo:/root/.cargo/registry"]
    run("podman", "run", "--rm", "--pull=newer", *volumes, "--env", "CARGO_TARGET_DIR=/io/target/manylinux", *entrypoint, IMAGE, *command)

    built = REPOSITORY / "rust" / "target" / "manylinux" / "wheels" / wheel_name(version, arch)
    if not built.exists():
        sys.exit(f"maturin didn't build {built.name}")
    DIST.mkdir(exist_ok=True)
    wheel = DIST / built.name
    built.replace(wheel)

    # it has to import with the bot's version, in the image the bot's is based on
    script = f"pip install -q --root-user-action=ignore --disable-pip-version-check /dist/{wheel.name} && python -I -c 'import smith_matrix; print(smith_matrix.__version__)'"
    platform = f"linux/{ARCHITECTURES[arch]}"
    imported = subprocess.run(
        ["podman", "run", "--rm", "--platform", platform, "--volume", f"{DIST}:/dist:ro,z", base_image(), "sh", "-c", script],
        check=True,
        capture_output=True,
        text=True,
    )
    if imported.stdout.strip() != version:
        sys.exit(f"The wheel imports as version {imported.stdout.strip()!r}, expected {version}")
    print(f"Built {wheel.relative_to(REPOSITORY)} ({wheel.stat().st_size // 2**20} MB), it imports as version {version}")


def base_image() -> str:
    match = re.search(r"^FROM (\S+)", (PACKAGING / "Containerfile").read_text(), re.MULTILINE)
    assert match
    return match[1]


def build_wheels(architectures: list[str], allow_dirty: bool) -> None:
    version = bot_version()
    if module_version() != version:
        sys.exit(f"rust/Cargo.toml has version {module_version()}, the bot {version}: set both with `tools/release.py version`")
    if not allow_dirty and git("status", "--porcelain", "--", "rust", "pyproject.toml"):
        sys.exit("rust/ or pyproject.toml has uncommitted changes (--allow-dirty to build anyway)")
    print(f"Building from {git('rev-parse', '--short', 'HEAD')}")
    for arch in architectures:
        build_wheel(arch, version)
    set_checksums(version)
    print("Set the checksums in requirements.txt and requirements.lock: commit them before tagging the release")


def set_checksums(version: str) -> None:
    wheels = {arch: DIST / wheel_name(version, arch) for arch in ARCHITECTURES}
    lines = [wheel_requirement(version, arch, checksum(wheel) if wheel.exists() else None) for arch, wheel in wheels.items()]
    for path in (REPOSITORY / "requirements.txt", LOCK):
        set_wheel_lines(path, lines)


def export(folder: Path, version: str) -> None:
    """Write the bot's files of the current commit to a folder, with the file BUILD naming it (core/version.py)"""

    if git("status", "--porcelain", "--", *APP_FILES, "requirements.txt", "requirements.lock", "packaging"):
        print("Warning: uncommitted changes aren't included")
    folder.mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(REPOSITORY), "archive", "HEAD", *APP_FILES], check=True, capture_output=True)
    subprocess.run(["tar", "--extract", "--directory", str(folder)], input=archive.stdout, check=True)
    for tests in folder.glob("plugins/*/tests"):
        shutil.rmtree(tests)
    # the commit the release's tag is going to be on isn't tagged yet while it's prepared
    released = git("rev-parse", "HEAD") == git("rev-parse", "--quiet", "--verify", f"v{version}^{{commit}}", check=False)
    (folder / "BUILD").write_text(f"v{version}-0-g{git('rev-parse', '--short=7', 'HEAD')}\n" if released else git("rev-parse", "--short=7", "HEAD") + "\n")


def requirements() -> str:
    """The requirements of the bot and of all bundled plugins, without smith_matrix"""

    files = [REPOSITORY / "requirements.txt", *sorted(REPOSITORY.glob("plugins/*/requirements.txt"))]
    lines = {line.strip() for file in files for line in file.read_text().splitlines()}
    return "\n".join(sorted(line for line in lines if line and not line.startswith(("#", "smith_matrix")))) + "\n"


def locked() -> str:
    """The packages in requirements.lock with their checksums, without smith_matrix"""

    lines = LOCK.read_text().splitlines()
    return "\n".join(line for line in lines if not line.startswith(("#", "smith_matrix"))) + "\n"


def pip_platforms(arch: str) -> list[str]:
    tags = [f"manylinux_{tag}_{arch}" for tag in ("2_17", "2_28", "2_34")] + [f"manylinux2014_{arch}"]
    return [option for tag in tags for option in ("--platform", tag)]


def pip_python(python: str) -> list[str]:
    return ["--python-version", python, "--implementation", "cp", "--abi", f"cp{python.replace('.', '')}", "--abi", "abi3", "--abi", "none"]


def checksums(name: str, version: str) -> list[str]:
    """The SHA-256 checksums of all files of a package's version on PyPI"""

    request = urllib.request.Request(f"https://pypi.org/pypi/{name}/{version}/json", headers={"User-Agent": "nio-smith release tool"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return sorted({file["digests"]["sha256"] for file in json.load(response)["urls"]})


def lock() -> None:
    versions: dict[str, set[str]] = {}
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        (folder / "requirements.txt").write_text(requirements())
        subprocess.run([sys.executable, "-m", "venv", folder / "venv"], check=True)
        for arch in ARCHITECTURES:
            for python in PYTHONS:
                report = folder / f"{arch}-{python}.json"
                pip = [folder / "venv/bin/python", "-m", "pip", "--disable-pip-version-check", "install", "--quiet", "--dry-run", "--ignore-installed"]
                target = ["--only-binary=:all:", "--target", folder / "target", *pip_python(python), *pip_platforms(arch)]
                run(*pip, *target, "--report", report, "--requirement", folder / "requirements.txt")
                for package in json.loads(report.read_text())["install"]:
                    name = re.sub(r"[-_.]+", "-", package["metadata"]["name"]).lower()
                    versions.setdefault(name, set()).add(package["metadata"]["version"])
    if different := {name: found for name, found in versions.items() if len(found) > 1}:
        sys.exit(f"Different versions for the architectures or versions of Python: {different}")
    lines = [
        "# All packages the bot and its bundled plugins require, with their checksums, for Linux x86_64 and aarch64 and Python",
        f"# {' and '.join(PYTHONS)}. Written by `tools/release.py lock`: pip install --require-hashes -r requirements.lock",
    ]
    for name, (version,) in sorted(versions.items()):
        lines.append(f"{name}=={version} \\")
        lines += [f"    --hash=sha256:{sha256} \\" for sha256 in checksums(name, version)]
        lines[-1] = lines[-1].removesuffix(" \\")
    wheels = [line for line in (REPOSITORY / "requirements.txt").read_text().splitlines() if line.startswith("smith_matrix")]
    LOCK.write_text("\n".join([*lines, f"{WHEEL_COMMENT} of the release", *wheels]) + "\n")
    print(f"Locked {len(versions)} packages in {LOCK.name}")


def existing_wheel(version: str, arch: str) -> Path:
    wheel = DIST / wheel_name(version, arch)
    if not wheel.exists():
        sys.exit(f"{wheel.relative_to(REPOSITORY)} doesn't exist, build it with `tools/release.py wheel`")
    return wheel


def build_image(architectures: list[str]) -> None:
    version = bot_version()
    name = f"localhost/nio-smith:{version}"
    with tempfile.TemporaryDirectory() as temporary:
        context = Path(temporary)
        export(context / "app", version)
        (context / "requirements.lock").write_text(locked())
        for arch in architectures:
            wheels = context / "wheels" / ARCHITECTURES[arch]
            wheels.mkdir(parents=True)
            shutil.copy(existing_wheel(version, arch), wheels)
        subprocess.run(["podman", "manifest", "rm", name], capture_output=True)
        labels = {
            "title": "nio-smith",
            "description": "A modular Matrix bot",
            "version": version,
            "revision": git("rev-parse", "HEAD"),
            "source": "https://code.pack.rocks/alturiak/nio-smith",
            "licenses": "Apache-2.0",
        }
        options = [option for key, value in labels.items() for option in ("--label", f"org.opencontainers.image.{key}={value}")]
        platforms = ",".join(f"linux/{ARCHITECTURES[arch]}" for arch in architectures)
        run("podman", "build", "--pull=newer", "--platform", platforms, "--manifest", name, *options, "--file", PACKAGING / "Containerfile", context)
    print(f"Built {name} for {platforms}: push it with `tools/release.py push`")


def push(server: str) -> None:
    """
    Push the image of all architectures, as <version>, <major> and latest, and the Debian packages to the APT repository.
    Both belong to the owner of the repository on code.pack.rocks. The token needs write access to packages
    """

    version = bot_version()
    local = f"localhost/nio-smith:{version}"
    inspected = json.loads(subprocess.run(["podman", "manifest", "inspect", local], check=True, capture_output=True, text=True).stdout)
    built = {image["platform"]["architecture"] for image in inspected["manifests"]}
    if built != set(ARCHITECTURES.values()):
        sys.exit(f"{local} only has {', '.join(sorted(built))}, build it with `tools/release.py image`")
    packages = [DIST / deb_name(version, arch) for arch in ARCHITECTURES]
    if missing := [str(package.relative_to(REPOSITORY)) for package in packages if not package.exists()]:
        sys.exit(f"{', '.join(missing)} missing, build with `tools/release.py deb`")

    for package in packages:
        url = f"{server}/api/packages/{OWNER}/debian/pool/{APT_DISTRIBUTION}/{APT_COMPONENT}/upload"
        headers = {"Content-Type": "application/octet-stream"}
        try:
            send(urllib.request.Request(url, data=package.read_bytes(), method="PUT", headers=headers), timeout=600)
            print(f"Added {package.name} to the APT repository")
        except urllib.error.HTTPError as e:
            # a version can't be replaced, so that pushing again after a failure continues with the rest
            if e.code != 409:
                sys.exit(f"Uploading {package.name} failed: {reason(e)}")
            print(f"{package.name} is in the APT repository already")

    registry = urllib.parse.urlsplit(server).netloc
    insecure = [] if server.startswith("https://") else ["--tls-verify=false"]
    with tempfile.TemporaryDirectory() as temporary:
        login = ["--authfile", f"{temporary}/auth.json", *insecure]
        subprocess.run(["podman", "login", *login, "--username", OWNER, "--password-stdin", registry], input=token(), text=True, check=True)
        for tag in (version, version.split(".")[0], "latest"):
            run("podman", "manifest", "push", *login, "--all", local, f"docker://{registry}/{OWNER}/nio-smith:{tag}")


def debian_dependencies() -> str:
    """Debian's packages for the requirements of the bot and its plugins, with the versions of Debian stable"""

    names = {re.split(r"[^A-Za-z0-9_.-]", line)[0].lower() for line in requirements().splitlines()}
    if unknown := names - set(DEBIAN_PACKAGES) - set(BUNDLED):
        sys.exit(f"Add Debian's packages of {', '.join(sorted(unknown))} to DEBIAN_PACKAGES, or those it doesn't have to BUNDLED")
    return ", ".join(f"{package} (>= {version})" for package, version in sorted(DEBIAN_PACKAGES[name] for name in names if name in DEBIAN_PACKAGES))


def bundle(folder: Path, arch: str, wheel: Path) -> None:
    """Install smith_matrix and the packages of BUNDLED, which run with any version of Python, into <folder>/python3/"""

    downloads = folder.parent / "wheels"
    subprocess.run([sys.executable, "-m", "venv", folder.parent / "venv"], check=True)
    pip = [folder.parent / "venv/bin/python", "-m", "pip", "--disable-pip-version-check"]
    # the entries of BUNDLED in requirements.lock, with their checksums
    entries = re.findall(r"^[^\s#].*(?:\n    .*)*", locked(), re.MULTILINE)
    listed = folder.parent / "requirements.lock"
    listed.write_text("\n".join(entry for entry in entries if entry.split("==")[0] in BUNDLED) + "\n")
    options = ["--require-hashes", "--no-deps", "--only-binary=:all:", *pip_python(PYTHONS[0]), *pip_platforms(arch)]
    run(*pip, "download", "--quiet", *options, "--dest", downloads, "--requirement", listed)
    files = sorted(downloads.iterdir())
    if len(files) != len(BUNDLED) or any(not file.name.endswith("-none-any.whl") for file in files):
        sys.exit(f"Expected a pure Python wheel for each of {', '.join(BUNDLED)}, got {', '.join(file.name for file in files)}")
    for file in [*files, wheel]:
        subprocess.run([sys.executable, "-m", "zipfile", "-e", str(file), str(folder / "python3")], check=True)


def build_deb(arch: str) -> None:
    version = bot_version()
    debian = PACKAGING / "debian"
    epoch = git("log", "-1", "--format=%ct")
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary) / "root"
        app = root / "usr/lib/nio-smith"
        export(app, version)
        bundle_folder = Path(temporary) / "bundle"
        bundle(bundle_folder, arch, existing_wheel(version, arch))
        shutil.copytree(bundle_folder, app, dirs_exist_ok=True)

        examples = root / "usr/share/doc/nio-smith/examples"
        examples.mkdir(parents=True)
        shutil.move(app / "sample.config.yaml", examples)
        for sample in app.glob("plugins/*/*.sample.yaml"):
            (examples / "plugins" / sample.parent.name).mkdir(parents=True)
            shutil.copy(sample, examples / "plugins" / sample.parent.name)
        (app / "LICENSE").unlink()
        for source, target in {
            "nio-smith": "usr/bin/nio-smith",
            "nio-smith.service": "usr/lib/systemd/system/nio-smith.service",
            "sysusers.conf": "usr/lib/sysusers.d/nio-smith.conf",
            "README.Debian": "usr/share/doc/nio-smith/README.Debian",
            "copyright": "usr/share/doc/nio-smith/copyright",
        }.items():
            (root / target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(debian / source, root / target)
        date = subprocess.run(["date", "--utc", "--rfc-email", f"--date=@{epoch}"], check=True, capture_output=True, text=True).stdout.strip()
        changelog = (
            f"nio-smith ({version}-1) stable; urgency=medium\n\n  * Release {version}: {RELEASE_URL.format(version=version)}\n\n -- {MAINTAINER}  {date}\n"
        )
        (root / "usr/share/doc/nio-smith/changelog.Debian.gz").write_bytes(gzip.compress(changelog.encode(), mtime=0))
        (root / "etc/nio-smith").mkdir(parents=True)
        for path in root.rglob("*"):
            path.chmod(0o755 if path.is_dir() or path == root / "usr/bin/nio-smith" else 0o644)

        control = root / "DEBIAN"
        control.mkdir(mode=0o755)
        for script in ("postinst", "prerm", "postrm"):
            shutil.copy(debian / script, control / script)
        size = sum(path.stat().st_size for path in root.rglob("*") if path.is_file()) // 1024
        fields = {
            "Package": "nio-smith",
            "Version": f"{version}-1",
            "Architecture": ARCHITECTURES[arch],
            "Maintainer": MAINTAINER,
            "Installed-Size": str(size),
            "Depends": f"python3 (>= {PYTHONS[0]}), {debian_dependencies()}, {BUNDLED_REQUIRE}, libc6 (>= 2.28), libgcc-s1, ca-certificates, tzdata, "
            "systemd | systemd-standalone-sysusers | systemd-sysusers",
            "Section": "net",
            "Priority": "optional",
            "Homepage": "https://code.pack.rocks/alturiak/nio-smith",
            "Description": "modular Matrix bot\n nio-smith is a bot for Matrix rooms, with end-to-end encryption and\n plugins, e.g. for quotes, dates, dice, RSS feeds and polls about ideas.\n"
            " It runs as a systemd service.\n .\n It uses Debian's Python packages, which are updated with the system.",
        }
        (control / "control").write_text("".join(f"{key}: {value}\n" for key, value in fields.items()))
        DIST.mkdir(exist_ok=True)
        deb = DIST / deb_name(version, arch)
        environment = {**os.environ, "SOURCE_DATE_EPOCH": epoch}
        subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(root), str(deb)], check=True, env=environment)
    print(f"Built {deb.relative_to(REPOSITORY)} ({deb.stat().st_size // 2**20} MB)")


def token() -> str:
    """The token, only if it's a single word: http.client's error for a header with a line break would show it"""

    source, value = "CODE_PACK_ROCKS_TOKEN", os.environ.get("CODE_PACK_ROCKS_TOKEN")
    if not value:
        try:
            source, value = str(TOKEN_FILE), TOKEN_FILE.read_text(errors="replace")
        except OSError:
            sys.exit(f"No token: set CODE_PACK_ROCKS_TOKEN, or put it in {TOKEN_FILE}")
    value = value.strip()
    if not re.fullmatch(r"[!-~]+", value):
        sys.exit(f"The token in {source} isn't a single word, save it again as one line (not shown here)")
    return value


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Makes a redirect an error, as urllib would send the token on, to other servers and without encryption as well"""

    def redirect_request(self, *_: object) -> None:
        return None


def send(request: urllib.request.Request, timeout: int) -> bytes:
    """Send a request with the token, only to the server it's for. :return: the answer"""

    request.add_header("Authorization", f"token {token()}")
    with urllib.request.build_opener(NoRedirect).open(request, timeout=timeout) as response:
        return response.read()


def reason(e: urllib.error.HTTPError) -> str:
    """What the server says about an error, with the address if it's a redirect, which send() doesn't follow"""

    moved = f" (redirected to {e.headers['Location']}, not followed)" if e.code in (301, 302, 303, 307, 308) else ""
    return f"{e.code}{moved} {e.read().decode(errors='replace')[:500]}"


def call(method: str, path: str, data: bytes | None = None, content_type: str | None = None) -> object:
    headers = {"Accept": "application/json"}
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        body = send(request, timeout=300)
    except urllib.error.HTTPError as e:
        sys.exit(f"{method} {path} failed: {reason(e)}")
    return json.loads(body) if body else None


def upload(tag: str) -> None:
    version = tag.removeprefix("v")
    if version != bot_version():
        sys.exit(f"The tag {tag} doesn't match the bot's version {bot_version()}")
    requirements_files = {name: git("show", f"{tag}:{name}").splitlines() for name in ("requirements.txt", LOCK.name)}
    files: list[Path] = []
    for arch in ARCHITECTURES:
        wheel = existing_wheel(version, arch)
        for name, lines in requirements_files.items():
            if wheel_requirement(version, arch, checksum(wheel)) not in lines:
                sys.exit(f"{name} of {tag} doesn't have the checksum of {wheel.relative_to(REPOSITORY)}, set by `tools/release.py wheel`")
        deb = DIST / deb_name(version, arch)
        if not deb.exists():
            sys.exit(f"{deb.relative_to(REPOSITORY)} doesn't exist, build it with `tools/release.py deb`")
        files += [wheel, deb]

    # drafts aren't found by their tag, look through the latest releases
    releases = call("GET", "/releases?limit=50")
    release = next((r for r in releases if r["tag_name"] == tag), None)
    if release is None:
        sys.exit(f"There's no release (or draft) for the tag {tag} on code.pack.rocks, create it first")

    for file in files:
        attach(release, file)
    print("Attached to the draft, publish it to copy it to GitHub" if release["draft"] else "Attached to the published release")


def attach(release: dict, file: Path) -> None:
    for asset in release["assets"]:
        if asset["name"] == file.name:
            call("DELETE", f"/releases/{release['id']}/assets/{asset['id']}")
            print(f"Removed the earlier upload of {file.name}")

    boundary = uuid.uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="attachment"; filename="{file.name}"\r\n' "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    body += file.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    asset = call("POST", f"/releases/{release['id']}/assets?name={urllib.parse.quote(file.name)}", body, f"multipart/form-data; boundary={boundary}")
    print(f"Attached {asset['browser_download_url']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare a release: set the version, build and attach wheels, container image and Debian packages")
    commands = parser.add_subparsers(dest="command", required=True)
    version = commands.add_parser("version", help="set the version for the release commit")
    version.add_argument("version", help="the new version, e.g. 1.0.0")
    commands.add_parser("lock", help="resolve the Python packages again, into requirements.lock")
    wheel = commands.add_parser("wheel", help="build the wheels of smith_matrix into dist/ and set their checksums")
    wheel.add_argument("--allow-dirty", action="store_true", help="build with uncommitted changes in rust/, e.g. to try the build")
    image = commands.add_parser("image", help="build the container image")
    deb = commands.add_parser("deb", help="build the Debian packages into dist/")
    for command in (wheel, image, deb):
        command.add_argument("--arch", choices=list(ARCHITECTURES), action="append", help="only for this architecture (default: all)")
    push_command = commands.add_parser("push", help="publish the container image and the Debian packages in the APT repository")
    push_command.add_argument("--server", default=SERVER, help=f"the Forgejo server, e.g. for a test (default: {SERVER})")
    attach_command = commands.add_parser("upload", help="attach wheels and Debian packages to the release of a tag")
    attach_command.add_argument("tag", help="the tag of the release, e.g. v1.0.0")
    args = parser.parse_args()

    # leave through `finally` and `with` as after Ctrl-C, so that no folder with the token or half a package stays
    for number in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(number) == signal.SIG_DFL:
            signal.signal(number, lambda received, _: sys.exit(128 + received))

    if args.command == "version":
        set_version(args.version)
    elif args.command == "lock":
        lock()
    elif args.command == "wheel":
        build_wheels(args.arch or list(ARCHITECTURES), args.allow_dirty)
    elif args.command == "image":
        build_image(args.arch or list(ARCHITECTURES))
    elif args.command == "push":
        push(args.server)
    elif args.command == "deb":
        for arch in args.arch or list(ARCHITECTURES):
            build_deb(arch)
    else:
        upload(args.tag)


if __name__ == "__main__":
    main()
