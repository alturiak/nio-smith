#!/usr/bin/env python3
"""
Checks what the release tools do with their tokens, with made-up ones against local servers: nothing is published. Run it
with the bot's virtualenv:

    .venv/bin/python tests/tool_tests.py              # the tools of this checkout
    .venv/bin/python tests/tool_tests.py <folder>     # those of another one, e.g. of a branch without these tests
"""

import contextlib
import http.server
import importlib.util
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import types
import urllib.parse
from collections.abc import Iterator
from pathlib import Path

import yaml

REPO: Path = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent.parent).resolve()
# in two halves, as an error may show only the part before or after a line break
HALVES: tuple[str, str] = ("MADEUPtoken01", "23456789abcdef")
TOKEN: str = "".join(HALVES)
# value and whether it's still a token once blanks around it are gone
TOKENS: dict[str, tuple[str, bool]] = {
    "a line break at the end": (f"{TOKEN}\n", True),
    "a Windows line break at the end": (f"{TOKEN}\r\n", True),
    "a line break at the start": (f"\n{TOKEN}", True),
    "a no-break space at the end": (f"{TOKEN}\u00a0", True),
    "a line break inside": ("\n".join(HALVES), False),
    "a carriage return inside": ("\r".join(HALVES), False),
    "a second line": (f"{TOKEN}\nnote", False),
    "a blank inside": (" ".join(HALVES), False),
    "an umlaut": ("ä".join(HALVES), False),
    "a zero width space at the end": (f"{TOKEN}\u200b", False),
    "nothing but blanks": ("  ", False),
}

failed: list[str] = []


def check(name: str, passed: bool, details: object = "") -> None:
    print(f"{'ok  ' if passed else 'FAIL'}  {name}" + (f": {details}" if details and not passed else ""), flush=True)
    if not passed:
        failed.append(name)


def shown(text: str) -> bool:
    return any(half in text for half in HALVES)


class Server(http.server.ThreadingHTTPServer):
    """Notes method, path and token of each request. `answers`: status and body or address to redirect to, by method and path"""

    def __init__(self, host: str = "127.0.0.1") -> None:
        super().__init__((host, 0), Handler)
        self.url: str = f"http://{host}:{self.server_port}"
        self.requests: list[tuple[str, str, str | None]] = []
        self.answers: dict[tuple[str, str], tuple[int, object]] = {}
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def __exit__(self, *args: object) -> None:
        self.shutdown()
        super().__exit__(*args)

    def tokens(self) -> list[str]:
        return [token for _, _, token in self.requests if token]


class Handler(http.server.BaseHTTPRequestHandler):
    server: Server

    def log_message(self, *_: object) -> None:
        pass

    def answer(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = urllib.parse.urlsplit(self.path).path
        self.server.requests.append((self.command, path, self.headers.get("Authorization")))
        status, content = self.server.answers.get((self.command, path), (200, []))
        redirect = status in (301, 302, 303, 307, 308)
        body = b"" if redirect else content if isinstance(content, bytes) else json.dumps(content).encode()
        self.send_response(status)
        if redirect:
            self.send_header("Location", str(content))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer


def load_release_tool() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("release", REPO / "tools" / "release.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["release"] = module
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def token_variable(value: str | None) -> Iterator[None]:
    before = os.environ.pop("CODE_PACK_ROCKS_TOKEN", None)
    if value is not None:
        os.environ["CODE_PACK_ROCKS_TOKEN"] = value
    try:
        yield
    finally:
        os.environ.pop("CODE_PACK_ROCKS_TOKEN", None)
        if before is not None:
            os.environ["CODE_PACK_ROCKS_TOKEN"] = before


def outcome(function: types.FunctionType, *args: object) -> tuple[bool, str]:
    """:return: whether it went through, and all it says"""

    output = io.StringIO()
    try:
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            function(*args)
    except (Exception, SystemExit) as e:
        return False, f"{output.getvalue()}{type(e).__name__}: {e}"
    return True, output.getvalue()


def test_release_token(release: types.ModuleType) -> None:
    """tools/release.py never shows the token, and only sends it as a single word"""

    with Server() as server, tempfile.TemporaryDirectory() as folder:
        release.API = f"{server.url}/api"
        release.TOKEN_FILE = Path(folder) / "token"

        with token_variable(None):
            done, said = outcome(release.call, "GET", "/releases")
        check("release.py: says that there's no token", not done and "No token" in said, said)

        for source in ("variable", "file"):
            for name, (value, usable) in {"a proper token": (TOKEN, True), **TOKENS}.items():
                server.requests.clear()
                release.TOKEN_FILE.write_text(value if source == "file" else "wrong", newline="")
                with token_variable(value if source == "variable" else None):
                    done, said = outcome(release.call, "GET", "/releases")
                check(f"release.py: {source} with {name} isn't shown", not shown(said), said)
                expected = [f"token {TOKEN}"] if usable else []
                passed = done == usable and server.tokens() == expected and (usable or "isn't a single word" in said)
                check(f"release.py: {source} with {name} is {'used' if usable else 'refused'}", passed, (said, server.requests))


def test_release_redirects(release: types.ModuleType) -> None:
    """tools/release.py doesn't follow redirects: urllib would send the token on"""

    with Server() as server, Server("127.0.0.2") as other, token_variable(TOKEN):
        release.API = f"{server.url}/api"
        for method in ("GET", "POST", "DELETE"):
            for status in (301, 302, 303, 307, 308):
                server.answers = {(method, "/api/releases"): (status, f"{other.url}/elsewhere")}
                done, said = outcome(release.call, method, "/releases", b"data" if method == "POST" else None)
                passed = not done and not other.requests and other.url in said and not shown(said)
                check(f"release.py: {method} redirected with {status} ends with the address", passed, (said, other.requests))
                other.requests.clear()

        server.answers = {("GET", "/api/releases"): (200, [{"id": 1}]), ("DELETE", "/api/releases"): (204, b""), ("POST", "/api/releases"): (500, b"broken")}
        check("release.py: answers are read", release.call("GET", "/releases") == [{"id": 1}])
        check("release.py: an empty answer is fine", release.call("DELETE", "/releases") is None)
        done, said = outcome(release.call, "POST", "/releases", b"data")
        check("release.py: errors name status and answer", not done and "500 broken" in said, said)


def test_release_push(release: types.ModuleType) -> None:
    """The same for the packages `push` uploads, without Podman"""

    podman: list[list[str]] = []

    def pretend(command: list[str], **_: object) -> subprocess.CompletedProcess:
        podman.append([str(part) for part in command])
        images = {"manifests": [{"platform": {"architecture": arch}} for arch in release.ARCHITECTURES.values()]}
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(images))

    run, folder_before, repository_before = release.subprocess.run, release.DIST, release.REPOSITORY
    version = release.bot_version()
    try:
        with Server() as server, Server("127.0.0.2") as other, tempfile.TemporaryDirectory() as folder, token_variable(f"{TOKEN}\n"):
            release.subprocess.run, release.DIST, release.REPOSITORY = pretend, Path(folder), Path(folder)
            release.bot_version, bot_version = lambda: version, release.bot_version
            for arch in release.ARCHITECTURES:
                (Path(folder) / release.deb_name(version, arch)).write_bytes(b"package")
            path = f"/api/packages/{release.OWNER}/debian/pool/{release.APT_DISTRIBUTION}/{release.APT_COMPONENT}/upload"
            count = len(release.ARCHITECTURES)

            for status, text in ((201, "Added"), (409, "is in the APT repository already")):
                server.requests.clear()
                server.answers = {("PUT", path): (status, b"")}
                done, said = outcome(release.push, server.url)
                passed = done and said.count(text) == count and server.tokens() == [f"token {TOKEN}"] * count and not shown(said)
                check(f"release.py: push goes on after {status}", passed, (said, server.requests))
            check("release.py: no token in the command line of podman", not shown(str(podman)), podman)

            server.answers = {("PUT", path): (307, f"{other.url}/elsewhere")}
            done, said = outcome(release.push, server.url)
            passed = not done and not other.requests and other.url in said and not shown(said)
            check("release.py: push ends if it's redirected", passed, (said, other.requests))
            release.bot_version = bot_version
    finally:
        release.subprocess.run, release.DIST, release.REPOSITORY = run, folder_before, repository_before


def test_release_signals() -> None:
    """No folder with the token stays if `push` is ended by a signal, e.g. as the terminal is closed"""

    script = """
import sys, tempfile, time
sys.path.insert(0, sys.argv.pop(1))
import release
def push(server):
    with tempfile.TemporaryDirectory() as folder:
        print(folder, flush=True)
        time.sleep(30)
release.push = push
release.main()
"""
    for number in (signal.SIGTERM, signal.SIGHUP):
        # Python leaves an ignored SIGHUP (nohup) ignored, and so does the tool
        process = subprocess.Popen(
            [sys.executable, "-c", script, str(REPO / "tools"), "push"],
            stdout=subprocess.PIPE,
            text=True,
            preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL),
        )
        assert process.stdout
        folder = Path(process.stdout.readline().strip())
        process.send_signal(number)
        code = process.wait(20)
        process.stdout.close()
        stays = folder.exists()
        check(f"release.py: nothing stays after {number.name}", code == 128 + number and not stays, (code, stays))
        if stays:
            folder.rmdir()


# tokens of the workflow, made up as well
WORKFLOW_TOKENS: dict[str, str] = {"FORGEJO_TOKEN": "MADEUPforgejo", "GH_TOKEN": TOKEN}
COMMIT: str = "c0ffee" * 6


def workflow_script(github: str) -> str:
    """:return: the script of the release workflow, with the address it has for GitHub's uploads replaced"""

    workflow = yaml.safe_load((REPO / ".forgejo" / "workflows" / "github-release.yml").read_text(encoding="utf-8"))
    script = workflow["jobs"]["copy"]["steps"][0]["run"].replace("https://uploads.github.com", github)
    if addresses := re.findall(r"https?://[^/\s\"']*\w", script.replace(github, "")):
        sys.exit(f"The workflow has other addresses, which these tests must not reach: {addresses}")
    return script


class Copy:
    """A release with one file, and what the workflow does to copy it from a made-up Forgejo to a made-up GitHub"""

    def __init__(self, forgejo: Server, github: Server) -> None:
        self.forgejo, self.github = forgejo, github
        self.asset: dict[str, str] = {"name": "a.whl", "type": "attachment", "browser_download_url": f"{forgejo.url}/files/a.whl"}
        release = {"name": "v1", "body": "", "draft": False, "prerelease": False, "assets": [self.asset]}
        created = {"id": 7, "html_url": "made up", "assets": []}
        forgejo.requests.clear()
        github.requests.clear()
        forgejo.answers = {
            ("GET", "/api/releases/tags/v1"): (200, release),
            ("GET", "/api/tags/v1"): (200, {"commit": {"sha": COMMIT}}),
            ("GET", "/files/a.whl"): (200, b"wheel"),
        }
        github.answers = {
            ("GET", "/api/git/ref/tags/v1"): (200, {"object": {"type": "commit", "sha": COMMIT}}),
            ("GET", "/api/releases/tags/v1"): (404, {}),
            ("POST", "/api/releases"): (201, created),
            ("POST", "/repos/alturiak/nio-smith/releases/7/assets"): (201, {}),
        }

    def run(self, **tokens: str) -> tuple[bool, str]:
        environment = {"PATH": os.environ["PATH"], "TAG": "v1", "FORGEJO_API": f"{self.forgejo.url}/api", "GITHUB_API": f"{self.github.url}/api"}
        environment |= {"PYTHONIOENCODING": "utf-8"} | WORKFLOW_TOKENS | tokens
        result = subprocess.run([sys.executable, "-c", workflow_script(self.github.url)], env=environment, capture_output=True, text=True, timeout=60)
        return result.returncode == 0, result.stdout + result.stderr

    def copied(self) -> bool:
        return any(method == "POST" and path.endswith("/assets") for method, path, _ in self.github.requests)


def test_workflow_servers() -> None:
    """The release workflow sends each token only to the server it's for"""

    with Server() as forgejo, Server() as github, Server("127.0.0.2") as other, tempfile.TemporaryDirectory() as folder:
        copy = Copy(forgejo, github)
        done, said = copy.run()
        check("workflow: copies a release with its file", done and copy.copied(), said)
        api = [token for _, path, token in forgejo.requests if path.startswith("/api/")]
        check("workflow: Forgejo's API gets its token", api == [f"token {WORKFLOW_TOKENS['FORGEJO_TOKEN']}"] * 2, forgejo.requests)
        check("workflow: GitHub gets its token", {token for _, _, token in github.requests} == {f"token {TOKEN}"}, github.requests)
        downloads = [token for _, path, token in forgejo.requests if path.startswith("/files/")]
        check("workflow: files are downloaded without a token", downloads == [None], downloads)

        copy = Copy(forgejo, github)
        copy.asset |= {"type": "external", "browser_download_url": f"{other.url}/a.whl"}
        done, said = copy.run()
        passed = not done and "only a link" in said and not other.requests and not github.requests
        check("workflow: a link to a file elsewhere ends it before anything is changed", passed, (said, other.requests, github.requests))

        other.requests.clear()
        copy = Copy(forgejo, github)
        copy.asset["browser_download_url"] = f"{other.url}/a.whl"
        copy.run()
        check("workflow: a link that isn't marked as one gets no token", len(other.requests) == 1 and not other.tokens(), other.requests)

        copy = Copy(forgejo, github)
        local = Path(folder) / "secret"
        local.write_text("local file")
        copy.asset["browser_download_url"] = local.as_uri()
        done, said = copy.run()
        check("workflow: files of the runner aren't published", not done and not copy.copied() and "isn't a web address" in said, said)
        check("workflow: an address that isn't on the web ends it before anything is changed", not github.requests, github.requests)

        for name, server, request, status in (
            ("a download", forgejo, ("GET", "/files/a.whl"), 302),
            ("a download, method kept,", forgejo, ("GET", "/files/a.whl"), 307),
            ("Forgejo's API", forgejo, ("GET", "/api/releases/tags/v1"), 301),
            ("a request to GitHub", github, ("GET", "/api/git/ref/tags/v1"), 301),
            ("creating the release on GitHub", github, ("POST", "/api/releases"), 302),
            ("an upload to GitHub", github, ("POST", "/repos/alturiak/nio-smith/releases/7/assets"), 302),
        ):
            other.requests.clear()
            copy = Copy(forgejo, github)
            server.answers[request] = (status, f"{other.url}/elsewhere")
            done, said = copy.run()
            check(f"workflow: {name} redirected elsewhere: no token is sent on", bool(other.requests) and not other.tokens(), (said, other.requests))
            if request[1].startswith("/files/"):
                check(f"workflow: {name} redirected elsewhere is still copied", done and copy.copied(), said)


def test_workflow_tokens() -> None:
    """The release workflow never shows its tokens in its log, and only sends them as single words"""

    with Server() as forgejo, Server() as github:
        copy = Copy(forgejo, github)
        done, said = copy.run(GH_TOKEN="")
        check("workflow: says that the secret is missing", not done and "GH_RELEASE_TOKEN is missing" in said, said)
        for variable, server in (("GH_TOKEN", github), ("FORGEJO_TOKEN", forgejo)):
            for name, (value, usable) in TOKENS.items():
                copy = Copy(forgejo, github)
                done, said = copy.run(**{variable: value})
                check(f"workflow: {variable} with {name} isn't shown", not shown(said), said)
                if usable:
                    passed = done and copy.copied() and set(server.tokens()) == {f"token {TOKEN}"}
                else:
                    passed = not done and f"{variable} isn't a single word" in said and not forgejo.requests and not github.requests
                check(f"workflow: {variable} with {name} is {'used' if usable else 'refused'}", passed, (said, server.requests))


def main() -> None:
    test_workflow_servers()
    test_workflow_tokens()
    release = load_release_tool()
    test_release_token(release)
    test_release_redirects(release)
    # 0.3 publishes neither image nor packages
    if hasattr(release, "push"):
        test_release_push(release)
        test_release_signals()


main()
print(f"\n{len(failed)} failed: {', '.join(failed)}" if failed else "\nall passed")
sys.exit(bool(failed))
