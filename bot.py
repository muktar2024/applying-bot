#!/usr/bin/env python3
"""Tyomarkkinatori auto-applier for Helsinki construction listings.

Targeted for links like:
https://tyomarkkinatori.fi/henkiloasiakkaat/avoimet-tyopaikat?in=71&p=1&r=01

Behavior:
1) Walk paginated result pages.
2) Collect every job-detail URL from the current filtered search.
3) Open each job and click the application action.
4) Optionally fill common fields and submit.

This is intentionally conservative and defaults to dry-run safety.
"""

from __future__ import annotations

import argparse
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from playwright.sync_api import Browser, Page, Playwright, TimeoutError, sync_playwright

SEARCH_CONTAINER_SELECTORS = [
    "#tmt-haku-search-results-list",
    "main",
    "body",
]

# Detail links usually include this path segment on Tyomarkkinatori.
DETAIL_LINK_PATTERNS = [
    r"/henkiloasiakkaat/avoimet-tyopaikat/[^/?#]+",
    r"/avoimet-tyopaikat/[^/?#]+",
]

APPLY_TEXT_PATTERNS = [
    r"hae työpaikkaa",
    r"hae tehtävää",
    r"siirry hakemaan",
    r"täytä hakemus",
    r"apply",
    r"apply now",
]

SUBMIT_TEXT_PATTERNS = [r"lähetä", r"submit", r"send", r"finish", r"confirm"]

FIELD_SELECTOR_MAP = {
    "first_name": ["input[name*='first']", "input[id*='first']", "input[autocomplete='given-name']"],
    "last_name": ["input[name*='last']", "input[id*='last']", "input[autocomplete='family-name']"],
    "email": ["input[type='email']", "input[name*='email']", "input[id*='email']"],
    "phone": ["input[type='tel']", "input[name*='phone']", "input[id*='phone']"],
    "city": ["input[name*='city']", "input[id*='city']"],
    "linkedin": ["input[name*='linkedin']", "input[id*='linkedin']"],
    "website": ["input[name*='website']", "input[id*='website']", "input[name*='portfolio']"],
    "cover_letter": [
        "textarea[name*='cover']",
        "textarea[id*='cover']",
        "textarea[name*='motivation']",
        "textarea[name*='message']",
    ],
}


@dataclass
class JobPosting:
    title: str
    detail_url: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Apply to all jobs from a Tyomarkkinatori filtered link.")
    parser.add_argument("--link", required=True, help="Filtered Tyomarkkinatori listings URL.")
    parser.add_argument("--profile", help="Path to JSON profile payload.")
    parser.add_argument("--max-pages", type=int, default=40, help="Maximum listing pages to scan.")
    parser.add_argument("--max-jobs", type=int, default=500, help="Maximum jobs to process.")
    parser.add_argument("--headful", action="store_true", help="Run browser in headed mode.")
    parser.add_argument("--submit", action="store_true", help="Attempt final submission on application forms.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Safe mode (default): never submits, only opens apply flows.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Disable default dry-run safety mode (required before submit can happen).",
    )
    return parser.parse_args()


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip().lower()


def load_profile(path: str | None) -> dict[str, Any]:
    if not path:
        return {}
    with Path(path).open("r", encoding="utf-8") as f:
        return json.load(f)


def make_page_url(base_url: str, page_number: int) -> str:
    parsed = urlparse(base_url)
    query = parse_qs(parsed.query)
    query["p"] = [str(page_number)]
    encoded = urlencode(query, doseq=True)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, encoded, parsed.fragment))


def pick_search_root(page: Page):
    for selector in SEARCH_CONTAINER_SELECTORS:
        loc = page.locator(selector)
        if loc.count() > 0:
            return loc.first
    return page.locator("body").first


def looks_like_detail_link(url: str) -> bool:
    return any(re.search(pattern, url) for pattern in DETAIL_LINK_PATTERNS)


def scrape_jobs_from_page(page: Page) -> list[JobPosting]:
    root = pick_search_root(page)
    anchors = root.locator("a[href]")
    count = anchors.count()
    jobs: list[JobPosting] = []
    seen: set[str] = set()

    for i in range(count):
        a = anchors.nth(i)
        href = a.get_attribute("href") or ""
        if not href.startswith("http"):
            continue
        if not looks_like_detail_link(href):
            continue
        if href in seen:
            continue

        title = normalize_text(a.inner_text()) or "(untitled)"
        jobs.append(JobPosting(title=title, detail_url=href))
        seen.add(href)

    return jobs


def click_by_text_patterns(page: Page, patterns: list[str], timeout_ms: int = 1600) -> bool:
    for pattern in patterns:
        regex = re.compile(pattern, re.I)

        for role in ("button", "link"):
            try:
                loc = page.get_by_role(role, name=regex).first
                if loc.is_visible(timeout=timeout_ms):
                    loc.click(timeout=timeout_ms)
                    return True
            except Exception:
                pass

        try:
            txt = page.get_by_text(regex).first
            if txt.is_visible(timeout=timeout_ms):
                txt.click(timeout=timeout_ms)
                return True
        except Exception:
            pass

    return False


def fill_profile_fields(page: Page, profile: dict[str, Any]) -> None:
    for field, selectors in FIELD_SELECTOR_MAP.items():
        val = profile.get(field)
        if not val:
            continue
        for selector in selectors:
            try:
                loc = page.locator(selector).first
                if loc.count() > 0 and loc.is_visible(timeout=600):
                    loc.fill(str(val), timeout=1000)
                    break
            except Exception:
                continue

    resume_path = profile.get("resume_path")
    if resume_path and Path(resume_path).exists():
        for selector in ["input[type='file']", "input[name*='resume']", "input[name*='cv']", "input[id*='resume']"]:
            try:
                upl = page.locator(selector).first
                if upl.count() > 0:
                    upl.set_input_files(resume_path)
                    break
            except Exception:
                continue


def collect_all_jobs(page: Page, listing_url: str, max_pages: int, max_jobs: int) -> list[JobPosting]:
    all_jobs: list[JobPosting] = []
    seen_urls: set[str] = set()

    for p in range(1, max_pages + 1):
        paged_url = make_page_url(listing_url, p)
        page.goto(paged_url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(1400)

        page_jobs = scrape_jobs_from_page(page)
        new_jobs = [j for j in page_jobs if j.detail_url not in seen_urls]
        for j in new_jobs:
            seen_urls.add(j.detail_url)
            all_jobs.append(j)
            if len(all_jobs) >= max_jobs:
                print(f"[info] Reached --max-jobs={max_jobs}; stopping collection.")
                return all_jobs

        print(f"[info] Page {p}: found {len(page_jobs)} jobs ({len(new_jobs)} new).")

        if not new_jobs:
            # On this site pagination is contiguous; first empty page means we've likely reached the end.
            break

    return all_jobs


def process_job(browser: Browser, job: JobPosting, profile: dict[str, Any], dry_run: bool, submit: bool) -> None:
    tab = browser.new_page()
    try:
        print(f"\n=== {job.title}\n{job.detail_url}")
        tab.goto(job.detail_url, wait_until="domcontentloaded", timeout=45000)
        tab.wait_for_timeout(1200)

        clicked = click_by_text_patterns(tab, APPLY_TEXT_PATTERNS)
        if clicked:
            print("[info] Apply action clicked.")
            tab.wait_for_timeout(1200)
        else:
            print("[warn] Could not find apply action. Update APPLY_TEXT_PATTERNS.")

        if profile:
            fill_profile_fields(tab, profile)
            print("[info] Filled available profile fields.")

        if dry_run:
            print("[dry-run] Submission skipped.")
        elif submit:
            if click_by_text_patterns(tab, SUBMIT_TEXT_PATTERNS):
                print("[info] Submit action attempted.")
            else:
                print("[warn] Submit action not found.")
        else:
            print("[safe] --submit not set; no final submission.")
    except TimeoutError:
        print("[error] Timeout during processing.")
    except Exception as exc:
        print(f"[error] Unexpected failure: {exc}")
    finally:
        tab.close()


def run(playwright: Playwright, args: argparse.Namespace) -> int:
    dry_run = args.dry_run and not args.live
    if args.submit and dry_run:
        print("[fatal] Refusing to submit while dry-run is active. Use --live --submit explicitly.")
        return 2

    profile = load_profile(args.profile)

    browser = playwright.chromium.launch(headless=not args.headful)
    page = browser.new_page()

    try:
        jobs = collect_all_jobs(page, args.link, args.max_pages, args.max_jobs)
        print(f"\n[summary] Collected {len(jobs)} unique job(s).")

        for i, job in enumerate(jobs, 1):
            print(f"\n[{i}/{len(jobs)}]")
            process_job(browser, job, profile, dry_run=dry_run, submit=args.submit)
            time.sleep(0.7)

        if not jobs:
            print("[hint] Zero jobs found. The page markup may have changed; tune selectors.")

        return 0
    finally:
        browser.close()


if __name__ == "__main__":
    cli_args = parse_args()
    with sync_playwright() as p:
        raise SystemExit(run(p, cli_args))
