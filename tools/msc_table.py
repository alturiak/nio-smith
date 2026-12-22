"""
Generates docs/MSCs.md: the accepted Matrix Spec Change Proposals (MSCs), whether they're relevant for the bot, whether
it supports them and where they're implemented. Relevant MSCs are grouped by the version of the Matrix specification they
went into, sorted by relevance, support and number, irrelevant ones follow in a collapsed table.

The accepted MSCs are fetched from GitHub (merged pull requests labelled "proposal" in matrix-org/matrix-spec-proposals),
their classification is kept below. To add newly accepted MSCs, run the script: those not reviewed yet are listed and shown
with relevance "?" in the table. Classify them in CLASSIFICATION (relevance, support, note; leaving them out means "only
concerns homeservers etc."), add supported ones to IMPLEMENTED_IN, the commits implementing them in nio-smith to COMMITS,
how matrix-rust-sdk supports them to RUST (unless as on matrix-nio, implemented in nio-smith alone), add them to
REVIEWED, and run it again. Patches to matrix-rust-sdk (rust/vendor/) are listed in SDK_PATCHES.

The spec version of an MSC is the first one whose changelog (content/changelog/ in matrix-org/matrix-spec) mentions it.
MSCs mentioned in none of them were accepted before v1.1, when the APIs were still versioned separately (r0), if they
were merged before its release, otherwise they're upcoming. Corrections go to SPEC_VERSIONS.

    python3 tools/msc_table.py           # write docs/MSCs.md
    python3 tools/msc_table.py --check   # only list MSCs not reviewed yet, exit with 1 if there are any

Uses the GitHub API without authentication (10 searches and 60 other requests an hour), which is enough for the 4 requests
it makes, the changelogs are downloaded from raw.githubusercontent.com.
"""

import argparse
import datetime
import html
import json
import os
import re
import subprocess
import sys
import urllib.request

REPOSITORY: str = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT: str = os.path.join(REPOSITORY, "docs", "MSCs.md")
SEARCH_URL: str = "https://api.github.com/search/issues?q=repo:matrix-org/matrix-spec-proposals+is:pr+is:merged+label:proposal&per_page=100&page={page}"
PROPOSAL_URL: str = "https://github.com/matrix-org/matrix-spec-proposals/pull/{number}"
COMMIT_URL: str = "https://code.pack.rocks/alturiak/nio-smith/commit/{commit}"
CHANGELOGS_URL: str = "https://api.github.com/repos/matrix-org/matrix-spec/contents/content/changelog"
CHANGELOG_URL: str = "https://raw.githubusercontent.com/matrix-org/matrix-spec/main/content/changelog/{version}.md"
CHANGELOG_LINK: str = "https://github.com/matrix-org/matrix-spec/blob/main/content/changelog/{version}.md"
BEFORE_V1_1, UPCOMING = "before v1.1", "upcoming"

H, M, L, N = "high", "medium", "low", "none"
Y, P, X, D = "✔", "◐", "❌", "–"
UNREVIEWED: str = "?"
RELEVANCE_ORDER: dict[str, int] = {UNREVIEWED: -1, H: 0, M: 1, L: 2, N: 3}
SUPPORT_ORDER: dict[str, int] = {Y: 0, P: 1, X: 2, D: 3, "": 4}

# MSC: (relevance, support, note); every reviewed MSC not listed only concerns homeservers, identity servers, application
# services, federation or the spec process: (none, –)
CLASSIFICATION: dict[int, tuple[str, str, str]] = {
    # encryption and verification
    1756: (H, Y, "the bot's cross-signing keys, `core/crosssigning.py`"),
    1717: (H, Y, "emoji verification, `core/verification.py`"),
    2241: (H, Y, "verification in direct chats only"),
    2366: (H, Y, ""),
    2630: (H, Y, ""),
    3783: (H, Y, "`hkdf-hmac-sha256.v2`"),
    3122: (H, Y, "verifications started without a request are refused"),
    4153: (H, Y, "on by default, `matrix.exclude_insecure_devices`; reactions sent unencrypted are accepted, `matrix.accept_unencrypted_reactions`"),
    4147: (H, Y, "added to matrix-nio's Olm machine"),
    1719: (H, Y, "matrix-nio"),
    3700: (H, P, "matrix-nio still sends the sender key and needs it to decrypt"),
    4381: (H, X, "matrix-nio can't decrypt messages without the plaintext sender key"),
    2732: (H, X, "matrix-nio: a bot offline for long can run out of one-time keys"),
    2399: (M, X, "matrix-nio neither sends nor understands withheld notices"),
    1946: (
        M,
        P,
        "secret storage of the bot's cross-signing keys and backup key, from which the bot restores them with its recovery key; matrix-nio: `core/keybackup.py`, no secret sharing",
    ),
    2472: (M, X, ""),
    2874: (M, X, ""),
    2526: (M, X, "matrix-nio: the bot replaces key backups it can't read, but doesn't delete them"),
    4287: (L, X, "the bot backs up its keys unless `matrix.key_backup` is false; matrix-nio neither reads nor sets the preference"),
    4268: (L, X, "the bot can't read messages from before it joined"),
    1544: (L, X, "emoji only"),
    # messages and relations
    2674: (H, Y, ""),
    2677: (H, Y, "the bot reacts, plugins use reactions as buttons"),
    3267: (H, Y, "verification events"),
    2530: (H, Y, "images with captions"),
    2676: (H, Y, "the bot edits its messages with a fallback, recognizes edits by their relation and doesn't run commands from them"),
    4041: (H, Y, "the bot waits as long as the `Retry-After` header says, otherwise `retry_after_ms`"),
    2781: (M, Y, "the bot doesn't send replies, commands in replies work with and without fallback"),
    3676: (M, Y, ""),
    2801: (M, Y, "HTML from users isn't rendered or executed"),
    4095: (M, Y, "`m.url_previews: []` to suppress link previews"),
    3266: (M, Y, "checking invites to direct chats, `core/roomsummary.py`"),
    3952: (M, Y, "linked users are mentioned unless a plugin turns it off (`mention_users`), the room only if asked for (`mention_room`)"),
    4210: (M, Y, "the bot's messages always carry `m.mentions`"),
    3440: (M, X, "commands in threads are answered in the main timeline"),
    # room versions and room handling
    4289: (H, Y, "power levels of room creators, `core/powerlevels.py`"),
    4291: (H, Y, "room ids without server names, also for room upgrades"),
    4304: (H, Y, ""),
    4156: (L, Y, "joins upgraded rooms with `via`"),
    4213: (L, Y, ""),
    4126: (L, Y, "matrix-nio sends the access token in a header"),
    4127: (L, Y, ""),
    3916: (L, Y, "matrix-nio downloads media from the authenticated endpoints, the bot only uploads"),
    1767: (L, X, ""),
    2010: (L, X, ""),
    2557: (L, X, ""),
    2191: (L, X, ""),
    2545: (L, X, ""),
    3381: (L, X, ""),
    3765: (L, X, ""),
    2285: (L, X, "the bot sends no read receipts"),
    2244: (L, X, ""),
    2246: (L, X, ""),
    4230: (L, X, ""),
    3030: (L, X, ""),
    2403: (L, X, "the bot neither knocks nor handles knocks"),
    4140: (L, X, ""),
    4354: (L, X, ""),
    4115: (L, X, ""),
    4133: (L, X, ""),
    4175: (L, X, "e.g. for the dates plugin"),
    4151: (L, X, "no reporting, e.g. for moderation plugins"),
    4260: (L, X, ""),
    4277: (L, X, ""),
    2414: (L, X, ""),
    2313: (L, X, "no moderation policies"),
    3784: (L, X, ""),
    3823: (L, X, "suspension and locking of the bot's account aren't detected"),
    3939: (L, X, ""),
    2666: (L, X, ""),
    # Matrix 2.0: authentication and sync
    3861: (H, X, "matrix-nio logs in with a password only, which homeservers using OAuth 2.0 don't offer"),
    2964: (H, X, ""),
    2965: (H, X, ""),
    2966: (H, X, ""),
    2967: (H, X, ""),
    4341: (H, X, "the login suited for bots without a browser"),
    2918: (M, X, "matrix-nio"),
    3824: (M, X, ""),
    4191: (L, X, ""),
    4254: (L, X, ""),
    4312: (M, X, "on matrix-nio, the bot's cross-signing keys are uploaded with its password"),
    4186: (M, X, "matrix-nio uses `/sync`, which is still supported"),
    4508: (M, X, ""),
    4538: (M, X, ""),
    4543: (M, X, ""),
    4548: (M, X, ""),
    4551: (M, X, ""),
    4222: (M, X, "not supported yet"),
}

# where supported MSCs are implemented: in nio-smith itself, as matrix-nio doesn't cover them, in matrix-nio, or both
NS, NIO, BOTH = "nio-smith", "matrix-nio", "both"
IMPLEMENTED_IN: dict[int, str] = {
    1756: NS,
    1717: NS,
    2241: NS,
    2366: NS,
    2630: NS,
    3783: NS,
    3122: NS,
    4153: NS,
    4147: NS,
    1946: NS,
    1719: NIO,
    3700: NIO,
    4126: NIO,
    4127: NIO,
    3916: NIO,
    2674: BOTH,
    2677: BOTH,
    3267: NS,
    2530: NS,
    2676: NS,
    4041: BOTH,
    2781: NS,
    3676: NS,
    2801: NS,
    4095: NS,
    3266: NS,
    3952: NS,
    4210: NS,
    4289: NS,
    4291: BOTH,
    4304: BOTH,
    4156: NS,
    4213: NS,
}
IMPLEMENTATION_NOTES: dict[int, str] = {
    2677: "matrix-nio sends reactions unencrypted, nio-smith encrypts them in encrypted rooms",
    4291: "matrix-nio handles the room ids, nio-smith joins upgraded rooms through their server",
    4304: "matrix-nio doesn't know the power levels of room creators yet, `core/powerlevels.py`",
    4041: "matrix-nio reads `retry_after_ms`, nio-smith the header, `core/membership.py`",
}
# matrix-rust-sdk (`matrix.backend: rust`): MSC: (support, implemented in, note). MSCs not listed are
# supported as on matrix-nio, where nio-smith implements them alike or they aren't supported at all, see rust_support()
SDK, SDK_NS = "matrix-rust-sdk", "matrix-rust-sdk + nio-smith"
RUST: dict[int, tuple[str, str, str]] = {
    # encryption and verification
    1756: (Y, SDK_NS, "matrix-rust-sdk creates and uploads them, nio-smith takes over matrix-nio's when switching"),
    1717: (Y, SDK, ""),
    2241: (Y, SDK_NS, ""),
    2366: (Y, SDK, ""),
    2630: (Y, SDK, ""),
    3783: (Y, SDK, ""),
    3122: (Y, SDK, ""),
    3267: (Y, SDK, ""),
    4153: (Y, SDK_NS, "matrix-rust-sdk shares room keys only with cross-signed devices (`IdentityBasedStrategy`), nio-smith ignores events from others"),
    4147: (Y, SDK, ""),
    1719: (Y, SDK, ""),
    3700: (Y, SDK, "matrix-rust-sdk ignores the sender key and device ID, and still sends them, as the MSC asks for"),
    4381: (
        P,
        SDK,
        "the bot decrypts messages without the sender key and device ID, but still sends them, which the MSC advises against without "
        "forbidding it. Not changed yet, as leaving them out needs a patch to the encryption in matrix-rust-sdk, and clients still needing "
        "them, like those on matrix-nio, couldn't read the bot's messages anymore. The bot follows once matrix-rust-sdk leaves them out",
    ),
    2732: (Y, SDK, ""),
    2399: (Y, SDK, "on matrix-rust-sdk, the reason is logged with messages the bot can't decrypt"),
    1946: (Y, SDK, ""),
    2472: (Y, SDK, ""),
    2874: (Y, SDK, ""),
    2526: (Y, SDK, "on matrix-rust-sdk, replacing secret storage deletes the old key backup"),
    4287: (P, SDK, "matrix-rust-sdk sets the unstable `m.org.matrix.custom.backup_disabled` when the backup is turned on, the bot doesn't read it"),
    # messages and relations
    2674: (Y, SDK_NS, ""),
    2677: (Y, SDK_NS, "matrix-rust-sdk sends reactions unencrypted, patched to encrypt them in encrypted rooms (see above)"),
    4041: (Y, SDK_NS, "matrix-rust-sdk reads `Retry-After` and `retry_after_ms`, nio-smith's own requests too"),
    # room versions and room handling
    4289: (Y, SDK, ""),
    4291: (Y, SDK_NS, ""),
    4304: (Y, SDK, ""),
    4126: (Y, SDK, ""),
    4127: (Y, SDK, ""),
    3916: (Y, SDK, ""),
    # Matrix 2.0: authentication and sync
    3861: (
        P,
        SDK_NS,
        "with `matrix.login: device_code`, the bot logs in to OAuth 2.0 homeservers with a device code (MSC4341). Logging in with a browser (MSC2964) is "
        "planned for [1.1.0](https://code.pack.rocks/alturiak/nio-smith/milestone/10) ([#72](https://code.pack.rocks/alturiak/nio-smith/issues/72))",
    ),
    4341: (Y, SDK_NS, "`matrix.login: device_code`: the bot logs a URL and a code, an admin approves the login in a browser"),
    2964: (
        P,
        SDK,
        "the refresh token grant, the bot logs in with a device code instead of the authorization code grant, which is "
        "planned for [1.1.0](https://code.pack.rocks/alturiak/nio-smith/milestone/10) ([#72](https://code.pack.rocks/alturiak/nio-smith/issues/72))",
    ),
    2967: (Y, SDK, "requested with every login with a device code"),
    2965: (Y, SDK, ""),
    2966: (Y, SDK_NS, "the bot registers itself as a native client, once per OAuth 2.0 server"),
    4312: (Y, SDK_NS, "after logging in with a device code, the bot logs the URL to approve replacing its keys and tries again"),
    2918: (X, "", "matrix-rust-sdk supports them, the bot doesn't request them"),
    4186: (X, "", "matrix-rust-sdk supports it, the bot uses `/sync`"),
}
# commits implementing the MSCs on matrix-rust-sdk
RUST_COMMITS: dict[int, list[str]] = {
    2677: ["6fcdb40"],
    4153: ["4fb10a3", "bc13b2f"],
    2966: ["7fb4362"],
    3861: ["7fb4362"],
    4312: ["7fb4362"],
    4341: ["7fb4362"],
}

# the backends, each with its own section of what nio-smith implements and patches: (name, SDK, note on the SDK)
NIO_BACKEND, RUST_BACKEND = "matrix-nio", "matrix-rust-sdk"
# matrix-nio was removed in 1.0.0: its classification (CLASSIFICATION, IMPLEMENTED_IN, COMMITS) is kept, as RUST only
# lists where matrix-rust-sdk differs, but only matrix-rust-sdk is shown
BACKENDS: list[tuple[str, str, str]] = [
    (
        RUST_BACKEND,
        "matrix-rust-sdk",
        "The patches to matrix-rust-sdk (`rust/vendor/`) are checked with every new release of matrix-sdk, see "
        "[rust/vendor/README.md](../rust/vendor/README.md).",
    ),
]
# patches to the SDKs, by backend: (what it changes, MSCs, commits)
SDK_PATCHES: dict[str, list[tuple[str, list[int], list[str]]]] = {
    RUST_BACKEND: [
        (
            "Encrypt reactions (`m.reaction`) in encrypted rooms, as Element does: matrix-rust-sdk sends them unencrypted. Clients "
            "excluding devices that aren't cross-signed, like the bot itself, would ignore them otherwise, e.g. its clicks on buttons "
            "(`rust/vendor/matrix-sdk.patch`)",
            [2677, 4153],
            ["6fcdb40"],
        ),
    ],
}

# the columns of all tables with their widths in pixels, padding included, the same in every table: together the content
# width of code.pack.rocks, 1214 pixels, Title at least as wide as its longest word. Wider than GitHub's 1012 pixels.
COLUMNS: list[tuple[str, int]] = [("MSC", 97), ("Title", 290), ("Relevancy", 105), ("Support", 170), ("Notes", 551)]
# spec versions released longer ago than this are collapsed
COLLAPSE_AFTER: datetime.timedelta = datetime.timedelta(days=365)

# commits implementing the MSCs in nio-smith
COMMITS: dict[int, list[str]] = {
    1717: ["a3f5933"],
    2241: ["a3f5933"],
    2366: ["a3f5933"],
    2630: ["a3f5933"],
    3783: ["a3f5933"],
    3122: ["a3f5933"],
    3267: ["a3f5933"],
    1756: ["a3f5933", "48111b0"],
    4153: ["bb4b324", "87d0f37", "bc13b2f"],
    4147: ["bb4b324"],
    1946: ["4c66126"],
    2530: ["c93f55f", "8bc7974"],
    2674: ["74e1c40", "fab4efa"],
    2677: ["74e1c40", "7e9163f", "0d7b981"],
    2676: ["fab4efa", "226bb6c", "9518a03"],
    3952: ["9518a03"],
    4210: ["9518a03"],
    2781: ["c96e3d0"],
    3676: ["c96e3d0"],
    4095: ["2d9a0b1"],
    3266: ["ecc2aa8"],
    4041: ["87d1be9", "9dba604", "9bb16c3"],
    4289: ["cfe5f8e"],
    4291: ["cf364f5", "3bda703"],
    4304: ["cf364f5", "cfe5f8e", "3bda703"],
    4156: ["cf364f5"],
    4213: ["cf364f5"],
}

# spec versions the changelogs don't give: the sub-proposals of MSC3861 (OAuth 2.0), which the v1.15 changelog doesn't name,
# and MSCs accepted before v1.1 that aren't in the spec yet
SPEC_VERSIONS: dict[int, str] = {
    2964: "v1.15",
    2966: "v1.15",
    2967: "v1.15",
    4254: "v1.15",
    2244: UPCOMING,
}

# superseded by later MSCs, left out: earlier default room versions, the current one is MSC4239
SUPERSEDED: set[int] = {2334, 2788, 3589, 3904}
EXCLUDED_LABELS: set[str] = {"obsolete", "rejected", "abandoned"}

# accepted MSCs that have been reviewed for the classification above
REVIEWED: set[int] = {
    1544,
    1659,
    1692,
    1693,
    1704,
    1708,
    1711,
    1717,
    1719,
    1721,
    1730,
    1753,
    1756,
    1759,
    1767,
    1772,
    1779,
    1794,
    1802,
    1804,
    1813,
    1819,
    1831,
    1866,
    1884,
    1915,
    1929,
    1930,
    1946,
    1954,
    1957,
    1960,
    1961,
    1983,
    2002,
    2010,
    2033,
    2076,
    2077,
    2078,
    2134,
    2140,
    2174,
    2175,
    2176,
    2181,
    2184,
    2191,
    2197,
    2209,
    2229,
    2230,
    2240,
    2241,
    2244,
    2246,
    2249,
    2263,
    2264,
    2265,
    2284,
    2285,
    2290,
    2312,
    2313,
    2320,
    2324,
    2334,
    2366,
    2367,
    2399,
    2403,
    2409,
    2414,
    2422,
    2432,
    2451,
    2454,
    2457,
    2472,
    2526,
    2530,
    2540,
    2545,
    2557,
    2582,
    2604,
    2610,
    2611,
    2630,
    2659,
    2663,
    2666,
    2674,
    2675,
    2676,
    2677,
    2689,
    2701,
    2702,
    2705,
    2713,
    2732,
    2746,
    2758,
    2765,
    2774,
    2778,
    2781,
    2788,
    2801,
    2832,
    2844,
    2858,
    2867,
    2870,
    2874,
    2918,
    2946,
    2964,
    2965,
    2966,
    2967,
    2998,
    3030,
    3061,
    3069,
    3077,
    3083,
    3122,
    3173,
    3226,
    3231,
    3266,
    3267,
    3283,
    3288,
    3289,
    3291,
    3316,
    3375,
    3381,
    3383,
    3419,
    3440,
    3442,
    3550,
    3567,
    3582,
    3589,
    3604,
    3666,
    3667,
    3676,
    3700,
    3706,
    3715,
    3743,
    3758,
    3765,
    3771,
    3773,
    3783,
    3784,
    3786,
    3787,
    3816,
    3818,
    3820,
    3821,
    3823,
    3824,
    3827,
    3828,
    3844,
    3856,
    3860,
    3861,
    3873,
    3882,
    3904,
    3905,
    3916,
    3923,
    3925,
    3930,
    3938,
    3939,
    3943,
    3952,
    3958,
    3966,
    3967,
    3970,
    3980,
    3981,
    3987,
    3989,
    4009,
    4010,
    4025,
    4026,
    4040,
    4041,
    4077,
    4095,
    4115,
    4126,
    4127,
    4132,
    4133,
    4138,
    4140,
    4142,
    4143,
    4147,
    4151,
    4153,
    4156,
    4159,
    4163,
    4169,
    4170,
    4175,
    4178,
    4183,
    4186,
    4189,
    4190,
    4191,
    4195,
    4196,
    4210,
    4213,
    4222,
    4225,
    4230,
    4239,
    4254,
    4260,
    4267,
    4268,
    4277,
    4278,
    4284,
    4287,
    4289,
    4291,
    4297,
    4304,
    4307,
    4311,
    4312,
    4313,
    4319,
    4323,
    4326,
    4335,
    4341,
    4354,
    4356,
    4376,
    4380,
    4381,
    4388,
    4402,
    4409,
    4423,
    4436,
    4437,
    4452,
    4458,
    4492,
    4508,
    4538,
    4543,
    4548,
    4551,
    4576,
}

INTRODUCTION: str = """# Matrix Spec Change Proposals (MSCs)

The accepted [MSCs](https://github.com/matrix-org/matrix-spec-proposals) as of {date}, whether they're relevant for
a bot like nio-smith and whether it supports them. Accepted MSCs are those merged into the proposals repository, most of
them are part of the specification already. Left out: MSCs marked obsolete or rejected, and the earlier default room
versions, superseded by MSC4239. Generated by `tools/msc_table.py`, which also lists newly accepted MSCs to review.

- **Relevancy** for a bot
  - high: affects what the bot does in rooms, its encryption, or whether it can log in at all
  - medium: a feature users or admins of the bot would notice
  - low: rarely needed by a bot, or only by some plugins
  - none: only concerns homeservers, federation, identity servers, application services, calls, widgets or the spec
    process, nothing for a bot to implement
  - ?: not reviewed yet
- **Support**: whether the bot supports the MSC on [matrix-rust-sdk](https://github.com/matrix-org/matrix-rust-sdk)
  (through `smith_matrix`), its Matrix client since 1.0.0, which removed matrix-nio: ✔ yes, ◐ partly, ❌ no, – nothing to
  support. For supported MSCs, where they're implemented: in matrix-rust-sdk, in nio-smith where the SDK doesn't cover
  them, or in both.

MSCs relevant for a bot are grouped by the version of the [Matrix specification](https://spec.matrix.org) they went
into, as its changelog says, and sorted by relevance, then by support, then by number. Those not in a released version
yet are upcoming, versions released more than a year ago are collapsed. Above each table, how many of its MSCs the bot
supports fully, by relevance. MSCs not relevant for a bot follow in a collapsed table at the end.

## Implemented in nio-smith

What nio-smith implements itself and patches in matrix-rust-sdk. The commits follow each entry.
"""
BACKEND_SECTION: str = """
### {name}

nio-smith implements {count} MSCs itself where {sdk} doesn't cover them, or not completely, {patch_count}.

<details>
<summary><strong>MSCs and patches</strong></summary>

{note}

**Implemented in nio-smith**

{implemented}

**Patches to {sdk}**

{patches}

</details>
"""
SPEC_VERSIONS_NOTE: str = (
    "The tables are laid out for code.pack.rocks and may not render correctly elsewhere, e.g. on GitHub: "
    "[docs/MSCs.md on code.pack.rocks](https://code.pack.rocks/alturiak/nio-smith/src/branch/master/docs/MSCs.md)."
)
SECTION_INTRODUCTIONS: dict[str, str] = {
    UPCOMING: "Accepted, but not in a released version of the specification yet.\n\n",
    BEFORE_V1_1: "Accepted before v1.1, when the APIs were still versioned separately (r0).\n\n",
}


def fetch_accepted() -> list[dict]:
    """
    :return: the merged proposals: number, title, labels and the date they were merged
    """

    proposals: dict[int, dict] = {}
    for page in range(1, 11):
        request = urllib.request.Request(SEARCH_URL.format(page=page), headers={"User-Agent": "nio-smith msc_table", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(request, timeout=30) as response:
            items: list[dict] = json.load(response).get("items", [])
        for item in items:
            proposals[item["number"]] = {
                "number": item["number"],
                "title": item["title"],
                "labels": {label["name"] for label in item["labels"]},
                "merged": (item.get("pull_request", {}).get("merged_at") or "")[:10],
            }
        if len(items) < 100:
            break
    return sorted(proposals.values(), key=lambda proposal: proposal["number"])


def version_key(version: str) -> tuple[int, ...]:
    """:return: a key sorting spec versions like "v1.20" by number"""

    return tuple(int(part) for part in version.lstrip("v").split("."))


def fetch_changelogs() -> tuple[dict[str, str], dict[int, str]]:
    """
    :return: the released spec versions (v1.1 and later) with their release dates, and the first version each MSC is
        mentioned in
    """

    request = urllib.request.Request(CHANGELOGS_URL, headers={"User-Agent": "nio-smith msc_table", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        names: list[str] = [entry["name"] for entry in json.load(response)]
    versions: list[str] = sorted((name[:-3] for name in names if re.fullmatch(r"v\d+(\.\d+)+\.md", name)), key=version_key)
    dates: dict[str, str] = {}
    first: dict[int, str] = {}
    for version in versions:
        request = urllib.request.Request(CHANGELOG_URL.format(version=version), headers={"User-Agent": "nio-smith msc_table"})
        with urllib.request.urlopen(request, timeout=30) as response:
            text: str = response.read().decode()
        date: re.Match | None = re.search(r"^date:\s*(\S+)", text, re.M)
        dates[version] = date.group(1) if date else ""
        mentioned: list[str] = re.findall(r"matrix-spec-proposals/pull/(\d+)", text) + re.findall(r"MSC ?(\d{4})", text)
        for number in {int(number) for number in mentioned}:
            first.setdefault(number, version)
    return dates, first


def spec_version_of(proposal: dict, dates: dict[str, str], first: dict[int, str]) -> str:
    """:return: the spec version an MSC went into, BEFORE_V1_1 or UPCOMING"""

    number: int = proposal["number"]
    if number in SPEC_VERSIONS:
        return SPEC_VERSIONS[number]
    if number in first:
        return first[number]
    return BEFORE_V1_1 if proposal["merged"] and proposal["merged"] < dates.get("v1.1", "") else UPCOMING


def html_of(text: str) -> str:
    """
    :return: Markdown text of a table cell as HTML, as Markdown in HTML tables isn't converted: links, and code, which may
        break after dots, underscores and slashes so it doesn't widen its column
    """

    parts: list[str] = []
    for part in re.split(r"(`[^`]+`)", text):
        if len(part) > 1 and part.startswith("`") and part.endswith("`"):
            parts.append("<code>" + re.sub(r"([._/])", r"\1<wbr>", html.escape(part[1:-1])) + "</code>")
        else:
            parts.append(re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', html.escape(part, quote=False)))
    return "".join(parts)


def table_of(rows: list[list[str]]) -> str:
    """
    :param rows: the cells, as Markdown
    :return: an HTML table with the columns and widths of COLUMNS, which Markdown tables can't be given
    """

    lines: list[str] = ["<table>", "<thead><tr>" + "".join(f'<th width="{width}">{name}</th>' for name, width in COLUMNS) + "</tr></thead>", "<tbody>"]
    lines += ["<tr>" + "".join(f"<td>{html_of(cell)}</td>" for cell in row) + "</tr>" for row in rows]
    return "\n".join(lines + ["</tbody>", "</table>"])


def implemented_of(relevant: list[list[str]]) -> str:
    """
    :param relevant: the rows of a table of relevant MSCs
    :return: how many of them the bot supports fully, by relevance: "Implemented: high (1/2), low (0/1)"
    """

    if not relevant:
        return "No relevant MSCs"
    counts: list[str] = []
    for relevance in sorted({row[2] for row in relevant}, key=RELEVANCE_ORDER.get):
        rows: list[list[str]] = [row for row in relevant if row[2] == relevance]
        label: str = "not reviewed" if relevance == UNREVIEWED else relevance
        counts.append(f"{label} ({sum(row[3].startswith(Y) for row in rows)}/{len(rows)})")
    return f"Implemented: {', '.join(counts)}"


def details_of(summary: str, content: str, expanded: bool) -> str:
    """:return: a section that can be collapsed and expanded, collapsed unless expanded"""

    return f"<details{' open' if expanded else ''}>\n<summary>{summary}</summary>\n\n{content}\n\n</details>"


def title_of(proposal: dict) -> str:
    title: str = re.sub(r"^\s*(MSC[\s:-]*\d+[\s:-]*|Proposal:?\s*)", "", proposal["title"], flags=re.I).strip(" :-") or proposal["title"]
    return title[0].upper() + title[1:]


def commit_links(commits: list[str]) -> str:
    links: list[str] = []
    for commit in commits:
        full: str = subprocess.run(["git", "-C", REPOSITORY, "rev-parse", commit], capture_output=True, text=True, check=True).stdout.strip()
        links.append(f"[{commit}]({COMMIT_URL.format(commit=full)})")
    return ", ".join(links)


def nio_of(number: int) -> tuple[str, str]:
    """:return: the support of an MSC on matrix-nio and where it's implemented"""

    support: str = CLASSIFICATION.get(number, (N, D, ""))[1]
    return support, IMPLEMENTED_IN.get(number, "") if support in (Y, P) else ""


def rust_support_of(number: int, support: str, implemented_in: str) -> tuple[str, str, str]:
    """
    :return: the support of an MSC on matrix-rust-sdk, where it's implemented and a note: as listed in RUST, otherwise as
        on matrix-nio if nio-smith implements it alone or it isn't supported
    """

    if number in RUST:
        return RUST[number]
    if support in (Y, P) and implemented_in != NS:
        sys.exit(f"MSC{number} is supported on matrix-nio through {implemented_in}, but RUST doesn't say how on matrix-rust-sdk")
    return support, implemented_in, ""


def cell(support: str, implemented_in: str) -> str:
    """:return: a support column: the support, followed by where it's implemented"""

    return f"{support} {'matrix-nio + nio-smith' if implemented_in == BOTH else implemented_in}".strip()


def main():
    parser = argparse.ArgumentParser(description="Generate docs/MSCs.md")
    parser.add_argument("--check", action="store_true", help="only list accepted MSCs not reviewed yet")
    args = parser.parse_args()

    proposals: list[dict] = [p for p in fetch_accepted() if p["number"] not in SUPERSEDED and not EXCLUDED_LABELS & p["labels"]]
    unreviewed: list[dict] = [p for p in proposals if p["number"] not in REVIEWED]
    for proposal in unreviewed:
        print(f"not reviewed yet: MSC{proposal['number']} {title_of(proposal)} {PROPOSAL_URL.format(number=proposal['number'])}", file=sys.stderr)
    if args.check:
        sys.exit(1 if unreviewed else 0)

    numbers: set[int] = {p["number"] for p in proposals}
    missing: list[int] = [number for number in CLASSIFICATION if number not in numbers]
    if missing:
        sys.exit(f"classified, but not accepted (anymore?): {missing}")

    dates, first = fetch_changelogs()
    rows: list[tuple] = []
    for proposal in proposals:
        number: int = proposal["number"]
        if number in REVIEWED:
            relevance, support, note = CLASSIFICATION.get(number, (N, D, ""))
        else:
            relevance, support, note = UNREVIEWED, "", ""
        implemented_in: str = IMPLEMENTED_IN.get(number, "") if support in (Y, P) else ""
        if support in (Y, P) and not implemented_in:
            sys.exit(f"MSC{number} is supported, but IMPLEMENTED_IN doesn't say where")
        rust_support, rust_in, rust_note = rust_support_of(number, support, implemented_in)
        # the notes of the classification and IMPLEMENTATION_NOTES describe matrix-nio: where RUST says how matrix-rust-sdk
        # supports the MSC, its note replaces them
        notes: list[str] = [rust_note] if number in RUST else [note, IMPLEMENTATION_NOTES.get(number, "")]
        note = "; ".join(part for part in notes if part and part not in (implemented_in, rust_in))
        rows.append(
            (
                RELEVANCE_ORDER[relevance],
                SUPPORT_ORDER[rust_support],
                number,
                title_of(proposal),
                relevance,
                cell(rust_support, rust_in),
                note,
                spec_version_of(proposal, dates, first),
            )
        )
    rows.sort()

    backends: list[str] = []
    for name, sdk, sdk_note in BACKENDS:
        implemented: list[str] = []
        for number in sorted(set(IMPLEMENTED_IN) | set(RUST)):
            local: bool = rust_support_of(number, *nio_of(number))[1] in (NS, SDK_NS)
            commits: list[str] = COMMITS.get(number, []) + RUST_COMMITS.get(number, [])
            if not local:
                continue
            title: str = next(row[3] for row in rows if row[2] == number)
            entry: str = f"- [MSC{number}]({PROPOSAL_URL.format(number=number)}): {title}"
            implemented.append(entry + (f": {commit_links(list(dict.fromkeys(commits)))}" if commits else ""))
        patches: list[str] = []
        for text, msc_numbers, commits in SDK_PATCHES[name]:
            msc_links: str = ", ".join(f"[MSC{number}]({PROPOSAL_URL.format(number=number)})" for number in msc_numbers)
            patches.append(f"- {text}. {msc_links}: {commit_links(commits)}")
        backends.append(
            BACKEND_SECTION.format(
                name=name,
                sdk=sdk,
                count=len(implemented),
                patch_count=f"with {len(patches)} patch{'es' if len(patches) > 1 else ''} to it" if patches else "without patching it",
                note=sdk_note,
                implemented="\n".join(implemented) or "None.",
                patches="\n".join(patches) or "None.",
            )
        )

    today: datetime.date = datetime.date.today()
    all_relevant: list[list[str]] = [list(row[2:7]) for row in rows if row[4] != N]
    sections: list[str] = [SPEC_VERSIONS_NOTE, f"All {len(all_relevant)} MSCs relevant for a bot:<br>\n{implemented_of(all_relevant)}"]
    groups: list[tuple[str, str, bool]] = [(UPCOMING, "<strong>Upcoming</strong>", True)]
    for version in reversed(dates):
        recent: bool = not dates[version] or datetime.date.fromisoformat(dates[version]) > today - COLLAPSE_AFTER
        groups.append((version, f"<strong>{version}</strong> ({dates[version]})", recent))
    groups.append((BEFORE_V1_1, "<strong>Before v1.1</strong>", False))
    for version, summary, expanded in groups:
        relevant: list[list[str]] = [[f"[MSC{row[2]}]({PROPOSAL_URL.format(number=row[2])})", *row[3:7]] for row in rows if row[7] == version and row[4] != N]
        introduction: str = SECTION_INTRODUCTIONS.get(version, f"[Changelog]({CHANGELOG_LINK.format(version=version)})\n\n")
        summary += f"<br>\n{implemented_of(relevant)}"
        sections.append(details_of(summary, introduction + (table_of(relevant) if relevant else "No relevant MSCs."), expanded))
    irrelevant: list[list[str]] = [
        [f"[MSC{row[2]}]({PROPOSAL_URL.format(number=row[2])})", *row[3:6], f"spec version: {row[7]}"]
        for row in sorted(rows, key=lambda row: row[2])
        if row[4] == N
    ]
    sections.append(details_of(f"<strong>Not relevant for a bot</strong> ({len(irrelevant)} MSCs)", table_of(irrelevant), False))

    with open(OUTPUT, "w") as output:
        output.write(INTRODUCTION.format(date=today.isoformat()))
        output.write("".join(backends) + "\n## Accepted MSCs by spec version\n\n" + "\n\n".join(sections) + "\n")
    print(f"{OUTPUT}: {len(rows)} MSCs, {len(unreviewed)} not reviewed yet")


if __name__ == "__main__":
    main()
