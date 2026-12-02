"""Enrich a CSV of companies or domains from the live web with SpecStream, many rows at once.

    python enrich.py companies.csv enriched.csv --dry-run          prices the run, no key, no call
    python enrich.py companies.csv enriched.csv --max-usd 2        runs it, never past $2

Each row gets its website (found by a fast web search when the row has only a name), the homepage's title and
a description read from the page, the emails and social profiles the homepage prints, and the pages it came from.
A fast search is $1 per 1,000 and a page read $0.80 per 1,000. Standard library only, Python 3.9+.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = os.environ.get("SPECSTREAM_API_BASE", "https://api.specstream.ai")
USER_AGENT = "python-async-specstream-enricher/1.0"
SEARCH_USD = 0.001     # one fast search of up to 10 results
PAGE_USD = 0.0008      # one page read
BATCH = 20             # pages per Extract API call
SOCIAL = {
    "linkedin": re.compile(r"^https?://([a-z]{2,3}\.)?linkedin\.com/company/[^/?#]+", re.I),
    "x": re.compile(r"^https?://(www\.)?(twitter|x)\.com/(?!intent|share|home)[A-Za-z0-9_]{1,15}/?$", re.I),
    "github": re.compile(r"^https?://(www\.)?github\.com/[A-Za-z0-9-]+/?$", re.I),
}
OUT_COLUMNS = ["website", "title", "description", "emails", "linkedin", "x", "github", "read_status", "sources", "enriched_at"]
DIRECTORIES = ("linkedin.com", "wikipedia.org", "crunchbase.com", "facebook.com", "x.com", "twitter.com", "instagram.com",
               "youtube.com", "bloomberg.com", "zoominfo.com", "glassdoor.com", "indeed.com", "yelp.com", "github.com")


class Stop(RuntimeError):
    """The run cannot go on: no balance left, the key was refused, or the budget is spent."""


class Budget:
    def __init__(self, max_usd: float):
        self.max_usd, self.spent = max_usd, 0.0

    def take(self, usd: float) -> None:
        if self.spent + usd > self.max_usd + 1e-9:
            raise Stop(f"--max-usd {self.max_usd:g} reached after ${self.spent:.4f}")
        self.spent += usd


def _call(path: str, key: str, params: dict | None = None, body: dict | None = None, tries: int = 4) -> dict:
    """One API call. Waits and sends again on 429 and 503 as Retry-After says; stops the run on 401, 402 and 403."""
    url = f"{API}{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {key}", "User-Agent": USER_AGENT, "Accept": "application/json"}
    if data:
        headers["Content-Type"] = "application/json"
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=90) as reply:
                return json.load(reply)["data"]
        except urllib.error.HTTPError as error:
            try:
                detail = (json.load(error).get("error") or {})
                message = detail.get("message") if isinstance(detail, dict) else str(detail)
            except ValueError:
                message = error.reason
            finally:
                error.close()
            if error.code in (429, 503) and attempt < tries - 1:
                time.sleep(min(float(error.headers.get("Retry-After") or 2 ** attempt), 30))
                continue
            if error.code in (401, 402, 403):
                raise Stop(f"HTTP {error.code}: {message}") from None
            raise RuntimeError(f"HTTP {error.code}: {message}") from None
        except (urllib.error.URLError, TimeoutError) as error:
            if attempt == tries - 1:
                raise RuntimeError(f"network: {error}") from None
            time.sleep(2 ** attempt)
    raise RuntimeError("no answer")


def domain_of(value: str) -> str:
    value = (value or "").strip().lower()
    if not value:
        return ""
    host = urllib.parse.urlsplit(value if "://" in value else f"https://{value}").hostname or ""
    return host[4:] if host.startswith("www.") else host


def pick_website(sources: list[dict]) -> str:
    """The first result that is a company's own site rather than a directory or a social profile."""
    for source in sources or []:
        host = domain_of(source.get("url") or "")
        if host and not any(host == d or host.endswith("." + d) for d in DIRECTORIES):
            return f"https://{host}"
    return ""


def describe(page: dict) -> str:
    text = page.get("text") or ""
    for block in re.split(r"\n\s*\n", text):
        block = re.sub(r"[#*_>`\[\]]|\(https?://[^)]*\)", "", block).strip()
        if len(block) >= 60 and not block.lower().startswith(("cookie", "we use cookies", "skip to")):
            return " ".join(block.split())[:400]
    return ""


def socials(page: dict) -> dict:
    found = {name: "" for name in SOCIAL}
    for link in page.get("links") or []:
        url = link.get("url") if isinstance(link, dict) else str(link)
        for name, pattern in SOCIAL.items():
            if url and not found[name] and pattern.match(url):
                found[name] = url.rstrip("/")
    return found


class Enricher:
    def __init__(self, key: str, budget: Budget, concurrency: int = 16):
        self.key, self.budget, self.concurrency = key, budget, concurrency
        self.gate: asyncio.Semaphore | None = None  # made inside the running loop, as Python 3.9 needs

    async def search(self, q: str) -> dict:
        async with self.gate:
            self.budget.take(SEARCH_USD)
            return await asyncio.to_thread(_call, "/v1/web-search", self.key, {"q": q, "speed": "fast", "num": 10})

    async def read(self, urls: list[str]) -> list[dict]:
        async with self.gate:
            self.budget.take(PAGE_USD * len(urls))
            body = {"urls": urls, "format": "markdown", "include": ["links"]}
            return (await asyncio.to_thread(_call, "/v1/extract", self.key, None, body)).get("results") or []

    async def website(self, row: dict, name_col: str, domain_col: str) -> tuple[str, list[str]]:
        domain = domain_of(row.get(domain_col, "")) if domain_col else ""
        if domain:
            return f"https://{domain}", []
        name = (row.get(name_col) or "").strip()
        if not name:
            return "", []
        found = await self.search(f"{name} official website")
        sources = found.get("sources") or []
        return pick_website(sources), [s.get("url") for s in sources[:3] if s.get("url")]

    async def run(self, rows: list[dict], name_col: str, domain_col: str) -> list[dict]:
        self.gate = asyncio.Semaphore(self.concurrency)
        sites = await asyncio.gather(*(self.website(r, name_col, domain_col) for r in rows))
        wanted = sorted({site for site, _ in sites if site})
        batches = [wanted[i:i + BATCH] for i in range(0, len(wanted), BATCH)]
        pages: dict[str, dict] = {}
        for result in await asyncio.gather(*(self.read(b) for b in batches)):
            for page in result:
                pages[page.get("url") or ""] = page
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        out = []
        for row, (site, found_on) in zip(rows, sites):
            page = pages.get(site, {})
            found = {c: "" for c in OUT_COLUMNS}
            found.update(website=site, enriched_at=stamp)
            if page:
                found.update(socials(page))
                found.update(title=page.get("title") or "", description=describe(page), read_status=page.get("status") or "",
                             emails=" ".join(sorted({(e.get("address") if isinstance(e, dict) else str(e)) or ""
                                                     for e in page.get("emails") or []} - {""})))
            found["sources"] = " ".join(([site] if page.get("status") == "ok" else []) + found_on)
            # Input columns are never written over: a found value whose name the input already uses goes to specstream_<name>.
            out.append({**row, **{out_name(c, row): v for c, v in found.items()}})
        return out


def out_name(column: str, header) -> str:
    return f"specstream_{column}" if column in header else column


def estimate(rows: list[dict], domain_col: str) -> float:
    searches = sum(1 for r in rows if not (domain_col and domain_of(r.get(domain_col, ""))))
    return searches * SEARCH_USD + len(rows) * PAGE_USD


def guess_columns(header: list[str]) -> tuple[str, str]:
    lower = {h.lower().strip(): h for h in header}
    domain = next((lower[c] for c in ("domain", "website", "url", "site", "homepage") if c in lower), "")
    name = next((lower[c] for c in ("company", "company_name", "name", "organization", "account") if c in lower), "")
    return name, domain


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Enrich a CSV of companies or domains from the live web with SpecStream")
    parser.add_argument("input")
    parser.add_argument("output")
    parser.add_argument("--name-col", default="", help="column with the company name (default: company, name, ...)")
    parser.add_argument("--domain-col", default="", help="column with the domain or website (default: domain, website, ...)")
    parser.add_argument("--max-usd", type=float, default=1.0, help="the most this run may spend (default $1)")
    parser.add_argument("--concurrency", type=int, default=16)
    parser.add_argument("--chunk", type=int, default=200, help="rows per saved chunk; a stopped run resumes after the last one")
    parser.add_argument("--dry-run", action="store_true", help="price the run and exit, no key needed")
    args = parser.parse_args(argv)

    with open(args.input, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        header, rows = list(reader.fieldnames or []), list(reader)
    name_guess, domain_guess = guess_columns(header)
    name_col, domain_col = args.name_col or name_guess, args.domain_col or domain_guess
    if not (name_col or domain_col):
        raise SystemExit(f"No company or domain column in {header}. Name one with --name-col or --domain-col.")

    done = set()
    if os.path.exists(args.output):
        with open(args.output, newline="", encoding="utf-8") as handle:
            done = {json.dumps([r.get(h, "") for h in header]) for r in csv.DictReader(handle)}
    todo = [r for r in rows if json.dumps([r.get(h, "") for h in header]) not in done]
    cost = estimate(todo, domain_col)
    print(f"{len(rows):,} rows, {len(rows) - len(todo):,} already in {args.output}, {len(todo):,} to enrich: "
          f"at most ${cost:.4f} (fast search $1 per 1,000, page read $0.80 per 1,000)", file=sys.stderr)
    if args.dry_run or not todo:
        return 0
    key = os.environ.get("SPECSTREAM_API_KEY", "")
    if not key:
        raise SystemExit("Set SPECSTREAM_API_KEY. Create a key under Agents & API at https://specstream.ai/workspace")

    budget = Budget(args.max_usd)
    enricher_columns = header + [out_name(c, header) for c in OUT_COLUMNS]
    new_file = not os.path.exists(args.output) or os.path.getsize(args.output) == 0
    with open(args.output, "a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=enricher_columns, extrasaction="ignore")
        if new_file:
            writer.writeheader()
        for start in range(0, len(todo), args.chunk):
            chunk = todo[start:start + args.chunk]
            if budget.spent + estimate(chunk, domain_col) > budget.max_usd + 1e-9:
                print(f"Stopped before row {len(rows) - len(todo) + start + 1:,}: the next chunk would pass --max-usd. "
                      f"Run again with a higher --max-usd to go on.", file=sys.stderr)
                return 2
            try:
                enriched = asyncio.run(Enricher(key, budget, args.concurrency).run(chunk, name_col, domain_col))
            except Stop as stop:
                print(f"Stopped: {stop}. Rows saved so far stay in {args.output}.", file=sys.stderr)
                return 2
            writer.writerows(enriched)
            handle.flush()
            print(f"{len(rows) - len(todo) + start + len(chunk):,} of {len(rows):,} rows, ${budget.spent:.4f} spent", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
