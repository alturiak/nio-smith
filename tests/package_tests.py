#!/usr/bin/env python3
"""
Runs the release tests against a package of the release, the container image or the Debian package, also of another
architecture: the bot then runs emulated by QEMU, the homeservers and the test users natively. See docs/TESTING.md,
"Packages and arm64". Needs Linux, Podman, unprivileged user namespaces and, for another architecture, QEMU with
binfmt_misc (Debian: qemu-user-binfmt). Run it with the bot's virtualenv, from a checkout of the release:

    .venv/bin/python tests/package_tests.py image              # the image built by tools/release.py image
    .venv/bin/python tests/package_tests.py deb                # the package built by tools/release.py deb, on Debian 13
    .venv/bin/python tests/package_tests.py image --use <id>   # another image, by its ID or name
    .venv/bin/python tests/package_tests.py deb --use <file>   # another package

The architecture is arm64 unless --arch amd64 is given. Both kinds can run at the same time.
"""

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

REPO: Path = Path(__file__).resolve().parent.parent
DEBIAN = "docker.io/library/debian:trixie"
# the first digits of the ports (homeservers' client API, federation, everything else) and the command in the package
KINDS = {
    "image": ("828", "868", "869", "python /app/main.py"),
    "deb": ("838", "878", "879", "/usr/bin/nio-smith"),
}
# Runs the bot in the package's system, as the same process, so that testenv.py can stop it. The home and /tmp are the
# machine's, for the environment's files, and so is the network.
WRAPPER = r"""#!/bin/sh
exec unshare --user --map-root-user --mount sh -c 'R=$1; D=$2; shift 2
for d in home proc dev tmp; do mount --rbind /$d "$R/$d" || exit 1; done
for f in resolv.conf hosts; do mount --bind /etc/$f "$R/etc/$f" || exit 1; done
exec /usr/sbin/chroot "$R" /usr/bin/env -C "$D" -u PYTHONPATH -u SSL_CERT_FILE TZ=@TZ@ PATH=/usr/local/bin:/usr/bin:/bin @COMMAND@ "$@"' \
sh @ROOT@ "$(pwd)" "$@"
"""


def time_zone() -> str:
    """The machine's time zone, which the package's system doesn't know: the tests expect the bot to use it"""

    return os.environ.get("TZ") or os.path.realpath("/etc/localtime").partition("/zoneinfo/")[2] or "UTC"


def podman(*args: str) -> str:
    result = subprocess.run(["podman", *args], stdout=subprocess.PIPE, text=True)
    if result.returncode:
        sys.exit(f"podman {args[0]} failed, see its output above.")
    return result.stdout.strip()


def inspect(image: str) -> dict:
    return json.loads(podman("image", "inspect", image))[0]


def built_image(version: str, arch: str) -> str:
    """
    The ID of the image built from the current commit. It's looked up by its labels, as podman takes the image of the
    machine's architecture from a manifest list, whatever --platform says
    """

    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, check=True, capture_output=True, text=True).stdout.strip()
    ids = podman("images", "--all", "--quiet", "--no-trunc", "--filter", f"label=org.opencontainers.image.revision={commit}").split()
    for image in dict.fromkeys(ids):
        details = inspect(image)
        # the images of the build's steps don't have the final command
        if details["Architecture"] == arch and details["Config"].get("Cmd") == ["python", "/app/main.py"]:
            return details["Id"]
    sys.exit(f"There's no {arch} image of {version} built from {commit[:7]}: build it with tools/release.py image, or name one with --use.")


def debian_image(arch: str) -> str:
    """The ID of Debian's image for the architecture. Pulling it moves the tag, which is set back"""

    before = subprocess.run(["podman", "image", "inspect", DEBIAN, "--format", "{{.Id}}"], capture_output=True, text=True)
    image = podman("pull", "--quiet", "--platform", f"linux/{arch}", DEBIAN).splitlines()[-1]
    if before.returncode == 0:
        podman("tag", before.stdout.strip(), DEBIAN)
    return image


def export(image: str, arch: str, root: Path, deb: Path | None) -> None:
    """Unpack the image's files into root, with the Debian package installed if there's one"""

    if (found := inspect(image)["Architecture"]) != arch:
        sys.exit(f"The image {image} is for {found}, not for {arch}: name it by its ID.")
    install = "apt-get update -q && DEBIAN_FRONTEND=noninteractive apt-get install -q -y --no-install-recommends /package.deb"
    if deb:
        container = podman("create", "--volume", f"{deb}:/package.deb:ro", image, "sh", "-c", install)
    else:
        container = podman("create", image)
    try:
        if deb:
            print(f"Installing {deb.name} on Debian ({arch})", flush=True)
            result = subprocess.run(["podman", "start", "--attach", container], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if result.returncode:
                sys.exit(f"Installing {deb.name} failed:\n{result.stdout[-3000:]}")
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        with subprocess.Popen(["podman", "export", container], stdout=subprocess.PIPE) as exported:
            subprocess.run(["tar", "-x", "--no-same-owner", "--exclude=dev/*", "-C", root], stdin=exported.stdout, check=True)
        if exported.returncode:
            sys.exit("podman export failed, see its output above.")
        # the wrapper mounts the machine's over them. Not created there: the tests run several bots in the same system, and
        # deleting a file ends the mounts over it for the others
        for name in ("resolv.conf", "hosts"):
            (root / "etc" / name).unlink(missing_ok=True)
            (root / "etc" / name).touch()
    finally:
        podman("rm", "--force", container)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kind", choices=list(KINDS))
    parser.add_argument("--arch", choices=["arm64", "amd64"], default="arm64", help="(default: %(default)s)")
    parser.add_argument("--use", help="the image's ID or name, or the Debian package's file (default: the one built from this checkout)")
    parser.add_argument("--dir", help="directory of the test environment (default: ~/nio-smith-test-<kind>-<arch>)")
    parser.add_argument("--key-backup", choices=["on", "off"], default="on", help="(default: %(default)s)")
    parser.add_argument("--store-passphrase", help="as for testenv.py setup, only for a new environment")
    args = parser.parse_args()

    client, federation, other, command = KINDS[args.kind]
    environment = Path(args.dir or f"~/nio-smith-test-{args.kind}-{args.arch}").expanduser().resolve()
    if not environment.is_relative_to("/home") and not environment.is_relative_to("/tmp"):
        sys.exit("The test environment has to be below /home or /tmp, which the bot sees in the package's system.")
    root = environment / "root"
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["poetry"]["version"]

    testenv = [sys.executable, str(REPO / "tests" / "testenv.py")]
    if (environment / "testenv.json").exists():
        subprocess.run([*testenv, "stop", "--dir", str(environment)], check=True)

    deb = None
    if args.kind == "deb":
        deb = Path(args.use or REPO / "dist" / f"nio-smith_{version}-1_{args.arch}.deb").resolve()
        if not deb.is_file():
            sys.exit(f"{deb} doesn't exist: build it with tools/release.py deb, or name one with --use.")
        image = debian_image(args.arch)
    else:
        image = args.use or built_image(version, args.arch)
    environment.mkdir(parents=True, exist_ok=True)
    export(image, args.arch, root, deb)

    # Synapse and MAS of the usual environment are the same
    for path in Path("~/nio-smith-test").expanduser().glob("*"):
        if (path.name == "synapse-venv" or path.name.startswith("mas-")) and path.is_dir() and not (environment / path.name).exists():
            (environment / path.name).symlink_to(path)

    wrapper = environment / "bot"
    wrapper.write_text(WRAPPER.replace("@COMMAND@", command).replace("@TZ@", time_zone()).replace("@ROOT@", shlex.quote(str(root))))
    wrapper.chmod(0o755)
    env = {**os.environ, "NIO_SMITH_TEST_BOT": shlex.quote(str(wrapper))}
    ports = [f"--hs{i}-{kind}-port={prefix}{i}" for i in (1, 2, 3) for kind, prefix in (("client", client), ("federation", federation))]
    names = ("uptimerobot", "frontends", "federation-tester", "mas", "postgres")
    ports += [f"--{name}-port={other}{i}" for i, name in enumerate(names)]
    passphrase = ["--store-passphrase", args.store_passphrase] if args.store_passphrase else []
    subprocess.run([*testenv, "setup", "--dir", str(environment), *ports, *passphrase], env=env, check=True)
    try:
        subprocess.run([*testenv, "start", "--dir", str(environment), "--key-backup", args.key_backup], env=env, check=True)
        tests = subprocess.run([*testenv, "command", "--dir", str(environment)], env=env, check=True, capture_output=True, text=True).stdout
        result = subprocess.run(["sh", "-c", tests], env=env).returncode
    finally:
        subprocess.run([*testenv, "stop", "--dir", str(environment)], env=env)
    sys.exit(result)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as err:
        sys.exit(f"{shlex.join(map(str, err.cmd))} failed, see its output above.")
