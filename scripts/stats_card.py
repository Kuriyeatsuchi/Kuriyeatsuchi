"""Build the GitHub stats card (stats.svg) for the profile README.

Runs in GitHub Actions. Needs GITHUB_TOKEN (public data) or a personal
token in STATS_TOKEN to also count private contributions.

    python scripts/stats_card.py <username> <output.svg>
"""

import base64
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from html import escape
from zoneinfo import ZoneInfo

API = "https://api.github.com/graphql"
TIMEZONE = "Asia/Riyadh"  # when a day counts as ended

# Language colours for files counted from pull requests (GitHub linguist colours).
LANG_COLORS = {
    "C++": "#f34b7d", "C": "#555555", "Go": "#00ADD8", "PHP": "#4F5D95",
    "Python": "#3572A5", "TypeScript": "#3178c6", "JavaScript": "#f1e05a",
    "Astro": "#ff5a03", "HTML": "#e34c26", "CSS": "#663399", "Shell": "#89e051",
    "Java": "#b07219", "Rust": "#dea584", "Vue": "#41b883", "SQL": "#e38c00",
    "CMake": "#DA3434", "Kotlin": "#A97BFF", "Swift": "#F05138", "C#": "#178600",
    "Ruby": "#701516", "Lua": "#000080", "Dart": "#00B4AB", "SCSS": "#c6538c",
}

EXTENSIONS = {
    ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++", ".hh": "C++", ".h": "C++",
    ".c": "C", ".go": "Go", ".php": "PHP", ".py": "Python", ".ts": "TypeScript",
    ".tsx": "TypeScript", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript",
    ".astro": "Astro", ".html": "HTML", ".css": "CSS", ".scss": "SCSS", ".sh": "Shell",
    ".java": "Java", ".rs": "Rust", ".vue": "Vue", ".sql": "SQL", ".kt": "Kotlin",
    ".swift": "Swift", ".cs": "C#", ".rb": "Ruby", ".lua": "Lua", ".dart": "Dart",
}

# Rough bytes per added line, so lines from pull requests can be weighed
# against the byte counts GitHub reports for your own repositories.
BYTES_PER_LINE = 40


def graphql(token, query, variables=None):
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = urllib.request.Request(
        API, data=body,
        headers={"Authorization": f"bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.load(resp)
    if data.get("errors"):
        raise RuntimeError(json.dumps(data["errors"], indent=2))
    return data["data"]


def star_dates(name_with_owner):
    """Dates each star was given. Star dates are public, and the Actions
    token is limited to this repository, so this request is unauthenticated."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{name_with_owner}/stargazers?per_page=100",
        headers={"Accept": "application/vnd.github.star+json", "User-Agent": "stats-card"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return [dt.datetime.fromisoformat(s["starred_at"].replace("Z", "+00:00")) for s in json.load(resp)]
    except urllib.error.HTTPError as e:
        print(f"warning: could not read stars for {name_with_owner}: {e}", file=sys.stderr)
        return None


def local_image(path):
    """Picture for the ring, if one is kept in the repository."""
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        return "data:image/png;base64," + base64.b64encode(f.read()).decode()


def image_data_uri(url, size=64):
    sep = "&" if "?" in url else "?"
    with urllib.request.urlopen(f"{url}{sep}s={size}", timeout=30) as resp:
        kind = resp.headers.get("Content-Type", "image/png")
        return f"data:{kind};base64," + base64.b64encode(resp.read()).decode()


TOTALS = """
totalCommitContributions restrictedContributionsCount totalPullRequestContributions
"""

MAIN_QUERY = """
query($login: String!) {
  user(login: $login) {
    createdAt
    avatarUrl
    contributionsCollection {
      %s
      contributionCalendar { weeks { contributionDays { date weekday contributionCount } } }
    }
    repositories(first: 100, ownerAffiliations: OWNER, isFork: false) {
      nodes {
        nameWithOwner
        stargazerCount
        languages(first: 20) { edges { size node { name color } } }
      }
    }
    pullRequests(first: 100, orderBy: {field: CREATED_AT, direction: DESC}) {
      nodes {
        createdAt
        state
        merged
        repository { nameWithOwner name stargazerCount owner { login avatarUrl } }
        files(first: 100) { nodes { path additions } }
      }
    }
  }
}
""" % TOTALS

YEAR_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) { contributionsCollection(from: $from, to: $to) { %s } }
}
""" % TOTALS


def fetch(token, login):
    user = graphql(token, MAIN_QUERY, {"login": login})["user"]
    now = dt.datetime.now(dt.timezone.utc)
    year_ago = now - dt.timedelta(days=365)

    def totals(c):
        return {
            "commits": c["totalCommitContributions"] + c["restrictedContributionsCount"],
            "prs": c["totalPullRequestContributions"],
        }

    year = totals(user["contributionsCollection"])

    # All time: one query per calendar year since the account was created.
    all_time = defaultdict(int)
    created = dt.datetime.fromisoformat(user["createdAt"].replace("Z", "+00:00"))
    for y in range(created.year, now.year + 1):
        start = max(created, dt.datetime(y, 1, 1, tzinfo=dt.timezone.utc))
        end = min(now, dt.datetime(y, 12, 31, 23, 59, 59, tzinfo=dt.timezone.utc))
        c = graphql(token, YEAR_QUERY, {"login": login, "from": start.isoformat(), "to": end.isoformat()})
        for k, v in totals(c["user"]["contributionsCollection"]).items():
            all_time[k] += v

    repos = user["repositories"]["nodes"]
    # Stars given in the last year; None (shown as a dash) if GitHub
    # refuses the lookup, rather than showing a wrong number.
    year["stars"] = 0
    for r in repos:
        if not r["stargazerCount"]:
            continue
        dates = star_dates(r["nameWithOwner"])
        if dates is None:
            year["stars"] = None
            break
        year["stars"] += sum(1 for starred in dates if starred >= year_ago)
    all_time["stars"] = sum(r["stargazerCount"] for r in repos)

    # Languages: bytes in your own repositories plus lines you added in
    # pull requests to other people's repositories.
    lang_size, colors = defaultdict(float), dict(LANG_COLORS)
    for r in repos:
        for e in r["languages"]["edges"]:
            lang_size[e["node"]["name"]] += e["size"]
            if e["node"]["color"]:
                colors.setdefault(e["node"]["name"], e["node"]["color"])

    contributions = {}
    for pr in user["pullRequests"]["nodes"]:
        repo = pr["repository"]
        if repo["owner"]["login"].lower() == login.lower():
            continue
        for f in pr["files"]["nodes"]:
            ext = os.path.splitext(f["path"])[1].lower()
            if ext in EXTENSIONS:
                lang_size[EXTENSIONS[ext]] += f["additions"] * BYTES_PER_LINE
        entry = contributions.setdefault(repo["nameWithOwner"], {
            "owner": repo["owner"]["login"], "name": repo["name"], "stars": repo["stargazerCount"],
            "avatar": repo["owner"]["avatarUrl"], "merged": 0, "open": 0, "last": pr["createdAt"],
        })
        if pr["merged"]:
            entry["merged"] += 1
        elif pr["state"] == "OPEN":
            entry["open"] += 1
        entry["last"] = max(entry["last"], pr["createdAt"])

    notable = sorted(
        (c for c in contributions.values() if c["merged"] or c["open"]),
        key=lambda c: c["stars"], reverse=True,
    )[:3]
    for c in notable:
        c["avatar"] = image_data_uri(c["avatar"])

    days = [d for w in user["contributionsCollection"]["contributionCalendar"]["weeks"]
            for d in w["contributionDays"]]
    tracked = [d for d in days if d["date"] >= created.date().isoformat()] or days
    # Weekly rhythm: the last 7 completed days, one bar per weekday (Monday
    # first). Today is left out, so each bar changes once its day has ended.
    today = dt.datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()
    rhythm = [0] * 7
    for d in [d for d in days if d["date"] < today][-7:]:
        rhythm[(d["weekday"] + 6) % 7] = d["contributionCount"]

    total_size = sum(lang_size.values()) or 1
    languages = sorted(
        ({"name": n, "pct": s * 100 / total_size, "color": colors.get(n, "#8b949e")}
         for n, s in lang_size.items()),
        key=lambda l: l["pct"], reverse=True,
    )[:6]

    return {
        "year": year, "all_time": dict(all_time),
        "active_pct": round(100 * sum(1 for d in tracked if d["contributionCount"]) / len(tracked)),
        "avatar": local_image("assets/avatar.png") or image_data_uri(user["avatarUrl"], 160),
        "languages": languages, "notable": notable, "rhythm": rhythm,
    }


# Octicon paths (MIT licensed, github.com/primer/octicons), 16px grid.
ICONS = {
    "commit": "M11.93 8.5a4.002 4.002 0 0 1-7.86 0H.75a.75.75 0 0 1 0-1.5h3.32a4.002 4.002 0 0 1 7.86 0h3.32a.75.75 0 0 1 0 1.5Zm-1.43-.75a2.5 2.5 0 1 0-5 0 2.5 2.5 0 0 0 5 0Z",
    "pr": "M1.5 3.25a2.25 2.25 0 1 1 3 2.122v5.256a2.251 2.251 0 1 1-1.5 0V5.372A2.25 2.25 0 0 1 1.5 3.25Zm5.677-.177L9.573.677A.25.25 0 0 1 10 .854V2.5h1A2.5 2.5 0 0 1 13.5 5v5.628a2.251 2.251 0 1 1-1.5 0V5a1 1 0 0 0-1-1h-1v1.646a.25.25 0 0 1-.427.177L7.177 3.427a.25.25 0 0 1 0-.354ZM3.75 2.5a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Zm0 9.5a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Zm8.25.75a.75.75 0 1 0 1.5 0 .75.75 0 0 0-1.5 0Z",
    "star": "M8 .25a.75.75 0 0 1 .673.418l1.882 3.815 4.21.612a.75.75 0 0 1 .416 1.279l-3.046 2.97.719 4.192a.751.751 0 0 1-1.088.791L8 12.347l-3.766 1.98a.75.75 0 0 1-1.088-.79l.72-4.194L.818 6.374a.75.75 0 0 1 .416-1.28l4.21-.611L7.327.668A.75.75 0 0 1 8 .25Zm0 2.445L6.615 5.5a.75.75 0 0 1-.564.41l-3.097.45 2.24 2.184a.75.75 0 0 1 .216.664l-.528 3.084 2.769-1.456a.75.75 0 0 1 .698 0l2.77 1.456-.53-3.084a.75.75 0 0 1 .216-.664l2.24-2.183-3.096-.45a.75.75 0 0 1-.564-.41L8 2.694Z",
}

FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans',Helvetica,Arial,sans-serif"
TEXT, MUTED, LINE, BG = "#e6edf3", "#7d8590", "#30363d", "#0d1117"


def fmt(n):
    return "—" if n is None else f"{n:,}"


def month(iso):
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).strftime("%b %Y")


def stars(n):
    return f"{n / 1000:.1f}k".replace(".0k", "k") if n >= 1000 else str(n)


def render(d):
    w, h = 900, 350
    dy = -50  # bottom section offset
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
        f'font-family="{FONT}">',
        "<style>.l{fill:%s;font-size:11px;letter-spacing:1px;font-weight:600}"
        ".t{fill:%s;font-size:14px}.n{fill:%s;font-size:14px;font-weight:700}"
        ".m{fill:%s;font-size:11.5px}</style>" % (MUTED, TEXT, TEXT, MUTED),
        f'<rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="14" fill="{BG}" stroke="{LINE}"/>',
    ]

    # Stats table
    out += [
        '<text x="252" y="48" class="l" text-anchor="end">YEAR</text>',
        '<text x="332" y="48" class="l" text-anchor="end">ALL TIME</text>',
    ]
    rows = [("commit", "Commits", "commits"), ("pr", "PRs created", "prs"),
            ("star", "Stars earned", "stars")]
    for i, (icon, label, key) in enumerate(rows):
        y = 86 + i * 36
        out += [
            f'<path d="{ICONS[icon]}" fill="{MUTED}" transform="translate(32 {y - 12})"/>',
            f'<text x="58" y="{y}" class="t">{label}</text>',
            f'<text x="252" y="{y}" class="n" text-anchor="end">{fmt(d["year"].get(key, 0))}</text>',
            f'<text x="332" y="{y}" class="n" text-anchor="end">{fmt(d["all_time"].get(key, 0))}</text>',
        ]

    # Active-days ring with avatar
    cx, cy, r = 445, 128, 46
    circ = 2 * 3.14159265 * r
    on = circ * d["active_pct"] / 100
    out += [
        f'<text x="{cx}" y="48" class="l" text-anchor="middle">{d["active_pct"]}% ACTIVE DAYS</text>',
        f'<clipPath id="av"><circle cx="{cx}" cy="{cy}" r="{r - 9}"/></clipPath>',
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{LINE}" stroke-width="6"/>',
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="#4493f8" stroke-width="6" '
        f'stroke-linecap="round" stroke-dasharray="{on:.1f} {circ:.1f}" '
        f'transform="rotate(-90 {cx} {cy})"/>',
        f'<image href="{d["avatar"]}" x="{cx - r + 9}" y="{cy - r + 9}" width="{2 * (r - 9)}" '
        f'height="{2 * (r - 9)}" clip-path="url(#av)"/>',
    ]

    # Languages
    lx, lw = 560, 310
    out.append(f'<text x="{lx}" y="48" class="l">MOST USED LANGUAGES</text>')
    x, gap = lx, 3
    langs = d["languages"]
    usable = lw - gap * (len(langs) - 1)
    out.append(f'<clipPath id="bar"><rect x="{lx}" y="62" width="{lw}" height="10" rx="5"/></clipPath><g clip-path="url(#bar)">')
    for l in langs:
        seg = max(usable * l["pct"] / sum(x["pct"] for x in langs), 4)
        out.append(f'<rect x="{x:.1f}" y="62" width="{seg:.1f}" height="10" fill="{l["color"]}"/>')
        x += seg + gap
    out.append("</g>")
    for i, l in enumerate(langs):
        px, py = lx + (i % 2) * 165, 102 + (i // 2) * 30
        out += [
            f'<circle cx="{px + 5}" cy="{py - 5}" r="5" fill="{l["color"]}"/>',
            f'<text x="{px + 17}" y="{py}" class="t">{escape(l["name"])} '
            f'<tspan fill="{MUTED}">{l["pct"]:.1f}%</tspan></text>',
        ]

    # Notable contributions
    out.append(f'<text x="32" y="{252 + dy}" class="l">NOTABLE CONTRIBUTIONS</text>')
    for i, c in enumerate(d["notable"]):
        y = 284 + dy + i * 40
        parts = []
        if c["merged"]:
            parts.append(f'{c["merged"]} PR{"s" if c["merged"] > 1 else ""} merged')
        if c["open"]:
            noun = "" if c["merged"] else ("PRs " if c["open"] > 1 else "PR ")
            parts.append(f'{c["open"]} {noun}open')
        out += [
            f'<clipPath id="o{i}"><circle cx="46" cy="{y}" r="14"/></clipPath>',
            f'<image href="{c["avatar"]}" x="32" y="{y - 14}" width="28" height="28" clip-path="url(#o{i})"/>',
            f'<text x="72" y="{y - 3}" class="t"><tspan fill="{MUTED}">{escape(c["owner"])}/</tspan>'
            f'<tspan font-weight="600">{escape(c["name"])}</tspan></text>',
            f'<text x="72" y="{y + 13}" class="m">{", ".join(parts)} · {month(c["last"])}</text>',
            f'<path d="{ICONS["star"]}" fill="{MUTED}" transform="translate(440 {y - 10})"/>',
            f'<text x="462" y="{y + 3}" class="t" fill="{MUTED}" style="fill:{MUTED}">{stars(c["stars"])}</text>',
        ]

    # Weekly rhythm
    out.append(f'<text x="{lx}" y="{252 + dy}" class="l">WEEKLY RHYTHM</text>')
    peak = max(d["rhythm"]) or 1
    ranked = sorted(d["rhythm"], reverse=True)
    bw, step, base, top = 30, 44, 362 + dy, 268 + dy
    for i, (day, v) in enumerate(zip(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], d["rhythm"])):
        bh = max((base - top) * v / peak, 3)
        bx = lx + 4 + i * step
        shade = "#56d364" if v and v >= ranked[3] else "#2ea043"
        out += [
            f'<rect x="{bx}" y="{base - bh:.1f}" width="{bw}" height="{bh:.1f}" rx="3" fill="{shade}"/>',
            f'<text x="{bx + bw / 2}" y="{base + 18}" class="m" text-anchor="middle">{day}</text>',
        ]
    out.append(f'<line x1="{lx}" y1="{base + 0.5}" x2="{lx + lw}" y2="{base + 0.5}" stroke="{LINE}"/>')

    out.append("</svg>")
    return "\n".join(out)


def main():
    login, output = sys.argv[1], sys.argv[2]
    token = os.environ.get("STATS_TOKEN") or os.environ["GITHUB_TOKEN"]
    svg = render(fetch(token, login))
    with open(output, "w", encoding="utf-8") as f:
        f.write(svg)


if __name__ == "__main__":
    main()
