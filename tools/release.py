"""
Helps preparing a release: sets the version everywhere, builds the wheel of the Rust module `smith_matrix` and attaches
it to the release on code.pack.rocks.

    python3 tools/release.py version 0.2.0   # set the version for the release commit
    python3 tools/release.py lock            # resolve the Python packages again, into requirements.lock
    python3 tools/release.py wheel           # build the wheel into dist/, from the release commit, and set its checksum
    python3 tools/release.py upload v0.2.0   # attach it to the release (draft or published) of the tag

`version` sets the version in pyproject.toml (the bot's), rust/Cargo.toml and rust/Cargo.lock (the module's, which has
to match the bot's), the URL of the wheel in requirements.txt and pyproject.toml, and the tag in docs/SETUP.md.

`lock` resolves the newest versions of all packages the bot and its bundled plugins require, for this system's version of
Python, and writes them to requirements.lock with the checksums of all their files on PyPI. Run the release tests with them.

`wheel` builds an abi3 wheel for Python 3.13 and later on Linux x86_64 (manylinux_2_28, glibc 2.28 and later) with
maturin in its container (ghcr.io/pyo3/maturin) under Podman, and checks that it imports with the version of the bot.
It adds the wheel's SHA-256 checksum to its URL in requirements.txt and requirements.lock, which pip checks when installing it: commit that before
tagging the release.
Cargo's downloads are kept in the Podman volume `nio-smith-cargo`, its build in rust/target/manylinux.

`upload` attaches the wheel to the release of the tag, replacing an earlier upload of the same name. Attach it to the
draft before publishing the release, the workflow copying releases to GitHub copies the wheel with it. Needs a token
of code.pack.rocks with write access to the repository in CODE_PACK_ROCKS_TOKEN, or in ~/.config/code.pack.rocks/token.
"""

import argparse
import hashlib
import json
import os
import re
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
LOCK: Path = REPOSITORY / "requirements.lock"
DIST: Path = REPOSITORY / "dist"
API: str = "https://code.pack.rocks/api/v1/repos/alturiak/nio-smith"
DOWNLOAD_URL: str = "https://code.pack.rocks/alturiak/nio-smith/releases/download/v{version}/{wheel}"
TOKEN_FILE: Path = Path.home() / ".config" / "code.pack.rocks" / "token"
IMAGE: str = "ghcr.io/pyo3/maturin"
PLATFORM: str = "manylinux_2_28_x86_64"
# the comment in requirements.txt and pyproject.toml followed by the line of the wheel
WHEEL_COMMENT: str = "# the Rust client (matrix.backend: rust)"
WHEEL_MARKER: str = 'sys_platform == "linux" and platform_machine == "x86_64"'


def wheel_name(version: str) -> str:
    return f"smith_matrix-{version}-cp313-abi3-{PLATFORM}.whl"


def checksum(wheel: Path) -> str:
    return hashlib.sha256(wheel.read_bytes()).hexdigest()


def wheel_requirement(version: str, sha256: str | None = None) -> str:
    """The wheel's line in requirements.txt, with its checksum once it's built"""

    url = DOWNLOAD_URL.format(version=version, wheel=wheel_name(version)) + (f"#sha256={sha256}" if sha256 else "")
    return f"smith_matrix @ {url} ; {WHEEL_MARKER}"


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


def set_wheel_line(path: Path, line: str) -> None:
    """Set the line of the wheel following WHEEL_COMMENT and the comment's further lines, adding it if it's missing"""

    lines = path.read_text().splitlines()
    try:
        index = next(i for i, text in enumerate(lines) if text.startswith(WHEEL_COMMENT))
    except StopIteration:
        sys.exit(f"{path.relative_to(REPOSITORY)} has no line starting with {WHEEL_COMMENT!r}")
    while index + 1 < len(lines) and lines[index + 1].startswith("#"):
        index += 1
    if index + 1 < len(lines) and lines[index + 1].startswith("smith_matrix"):
        lines[index + 1] = line
    else:
        lines.insert(index + 1, line)
    path.write_text("\n".join(lines) + "\n")


def set_version(version: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        sys.exit(f"{version!r} isn't a version like 0.2.0")

    replace(REPOSITORY / "pyproject.toml", r'^(version = )"[^"]*"', rf'\1"{version}"')
    replace(REPOSITORY / "rust" / "Cargo.toml", r'^(version = )"[^"]*"', rf'\1"{version}"')
    replace(REPOSITORY / "rust" / "Cargo.lock", r'^(name = "smith_matrix"\nversion = )"[^"]*"', rf'\1"{version}"')
    replace(REPOSITORY / "docs" / "SETUP.md", r"(--branch |git checkout )v\d+\.\d+\.\d+", rf"\1v{version}", count=2)

    # the line following the comment is the wheel's, added by the first release
    url = DOWNLOAD_URL.format(version=version, wheel=wheel_name(version))
    set_wheel_line(REPOSITORY / "requirements.txt", wheel_requirement(version))
    set_wheel_line(LOCK, wheel_requirement(version))
    set_wheel_line(REPOSITORY / "pyproject.toml", f"smith_matrix = {{ url = \"{url}\", markers = '{WHEEL_MARKER}' }}")
    print(f"Set the version to {version}: pyproject.toml, rust/Cargo.toml, rust/Cargo.lock, requirements.txt, docs/SETUP.md")


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPOSITORY), *args], check=True, capture_output=True, text=True).stdout.strip()


def build_wheel(allow_dirty: bool) -> None:
    version = bot_version()
    if module_version() != version:
        sys.exit(f"rust/Cargo.toml has version {module_version()}, the bot {version}: set both with `tools/release.py version`")
    if not allow_dirty:
        if git("status", "--porcelain", "--", "rust", "pyproject.toml"):
            sys.exit("rust/ or pyproject.toml has uncommitted changes (--allow-dirty to build anyway)")
        print(f"Building from {git('rev-parse', '--short', 'HEAD')}")

    command = [
        "podman",
        "run",
        "--rm",
        "--pull=newer",
        "--volume",
        f"{REPOSITORY / 'rust'}:/io:Z",
        "--volume",
        "nio-smith-cargo:/root/.cargo/registry",
        "--env",
        "CARGO_TARGET_DIR=/io/target/manylinux",
        IMAGE,
        "build",
        "--release",
        "--locked",
        "--compatibility",
        "manylinux_2_28",
        "--out",
        "/io/target/manylinux/wheels",
    ]
    print("Building:", " ".join(command))
    subprocess.run(command, check=True)

    built = REPOSITORY / "rust" / "target" / "manylinux" / "wheels" / wheel_name(version)
    if not built.exists():
        sys.exit(f"maturin didn't build {built.name}")
    DIST.mkdir(exist_ok=True)
    wheel = DIST / built.name
    built.replace(wheel)

    # it has to import with the bot's version, in a virtualenv of its own
    with tempfile.TemporaryDirectory() as venv:
        subprocess.run([sys.executable, "-m", "venv", venv], check=True)
        python = str(Path(venv) / "bin" / "python")
        subprocess.run([python, "-m", "pip", "install", "--quiet", str(wheel)], check=True)
        imported = subprocess.run([python, "-I", "-c", "import smith_matrix; print(smith_matrix.__version__)"], check=True, capture_output=True, text=True)
    if imported.stdout.strip() != version:
        sys.exit(f"The wheel imports as version {imported.stdout.strip()!r}, expected {version}")
    print(f"Built {wheel.relative_to(REPOSITORY)} ({wheel.stat().st_size // 2**20} MB), it imports as version {version}")
    set_wheel_line(REPOSITORY / "requirements.txt", wheel_requirement(version, checksum(wheel)))
    set_wheel_line(LOCK, wheel_requirement(version, checksum(wheel)))
    print("Set its checksum in requirements.txt: commit it before tagging the release")


def requirements() -> str:
    """The requirements of the bot and of all bundled plugins, without smith_matrix"""

    files = [REPOSITORY / "requirements.txt", *sorted(REPOSITORY.glob("plugins/*/requirements.txt"))]
    lines = {line.strip() for file in files for line in file.read_text().splitlines()}
    return "\n".join(sorted(line for line in lines if line and not line.startswith(("#", "smith_matrix")))) + "\n"


def checksums(name: str, version: str) -> list[str]:
    """The SHA-256 checksums of all files of a package's version on PyPI"""

    request = urllib.request.Request(f"https://pypi.org/pypi/{name}/{version}/json", headers={"User-Agent": "nio-smith release tool"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return sorted({file["digests"]["sha256"] for file in json.load(response)["urls"]})


def lock() -> None:
    """Resolve the packages for this system and version of Python, the checksums are of the files for all systems"""

    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        (folder / "requirements.txt").write_text(requirements())
        subprocess.run([sys.executable, "-m", "venv", folder / "venv"], check=True)
        report = folder / "report.json"
        pip = [folder / "venv/bin/python", "-m", "pip", "--disable-pip-version-check", "install", "--quiet", "--dry-run"]
        subprocess.run([*pip, "--report", report, "--requirement", folder / "requirements.txt"], check=True)
        packages = [package["metadata"] for package in json.loads(report.read_text())["install"]]
    lines = [
        "# All packages the bot and its bundled plugins require, with their checksums, for Linux and Python "
        f"{sys.version_info.major}.{sys.version_info.minor}.",
        "# Written by `tools/release.py lock`: pip install --require-hashes -r requirements.lock",
    ]
    for name, version in sorted((re.sub(r"[-_.]+", "-", package["name"]).lower(), package["version"]) for package in packages):
        lines.append(f"{name}=={version} \\")
        lines += [f"    --hash=sha256:{sha256} \\" for sha256 in checksums(name, version)]
        lines[-1] = lines[-1].removesuffix(" \\")
    wheels = [line for line in (REPOSITORY / "requirements.txt").read_text().splitlines() if line.startswith("smith_matrix")]
    LOCK.write_text("\n".join([*lines, f"{WHEEL_COMMENT}, the wheel of the release", *wheels]) + "\n")
    print(f"Locked {len(packages)} packages in {LOCK.name}")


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
    wheel = DIST / wheel_name(version)
    if not wheel.exists():
        sys.exit(f"{wheel.relative_to(REPOSITORY)} doesn't exist, build it with `tools/release.py wheel`")

    if wheel_requirement(version, checksum(wheel)) not in git("show", f"{tag}:requirements.txt").splitlines():
        sys.exit(f"requirements.txt of {tag} doesn't have the checksum of {wheel.relative_to(REPOSITORY)}, set by `tools/release.py wheel`")

    # drafts aren't found by their tag, look through the latest releases
    releases = call("GET", "/releases?limit=50")
    release = next((r for r in releases if r["tag_name"] == tag), None)
    if release is None:
        sys.exit(f"There's no release (or draft) for the tag {tag} on code.pack.rocks, create it first")

    for asset in release["assets"]:
        if asset["name"] == wheel.name:
            call("DELETE", f"/releases/{release['id']}/assets/{asset['id']}")
            print(f"Removed the earlier upload of {wheel.name}")

    boundary = uuid.uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="attachment"; filename="{wheel.name}"\r\n' "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    body += wheel.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    asset = call("POST", f"/releases/{release['id']}/assets?name={urllib.parse.quote(wheel.name)}", body, f"multipart/form-data; boundary={boundary}")
    print(f"Attached {asset['browser_download_url']}" + (" to the draft, publish it to copy it to GitHub" if release["draft"] else ""))


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare a release: set the version, build and attach the wheel of smith_matrix")
    commands = parser.add_subparsers(dest="command", required=True)
    version = commands.add_parser("version", help="set the version for the release commit")
    version.add_argument("version", help="the new version, e.g. 0.2.0")
    commands.add_parser("lock", help="resolve the Python packages again, into requirements.lock")
    wheel = commands.add_parser("wheel", help="build the wheel into dist/")
    wheel.add_argument("--allow-dirty", action="store_true", help="build with uncommitted changes in rust/, e.g. to try the build")
    attach = commands.add_parser("upload", help="attach the wheel to the release of a tag")
    attach.add_argument("tag", help="the tag of the release, e.g. v0.2.0")
    args = parser.parse_args()

    if args.command == "version":
        set_version(args.version)
    elif args.command == "lock":
        lock()
    elif args.command == "wheel":
        build_wheel(args.allow_dirty)
    else:
        upload(args.tag)


if __name__ == "__main__":
    main()
