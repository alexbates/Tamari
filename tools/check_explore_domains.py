"""Sample Explore recipe pages and report the catalog impact of removing domains."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import timedelta
from math import ceil, isfinite
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup


CATALOG = Path(__file__).resolve().parents[1] / "app/static/explore-all-randomized.txt"
SAMPLE_LIMIT = 10
PROGRESS_INTERVAL_SECONDS = 60
RECIPE_ERROR = "The retrieval or parsing of data for the requested recipe failed."


def normalize_domain(hostname):
    return hostname.lower().rstrip(".").removeprefix("www.")


def read_catalog(catalog):
    counts = Counter()
    samples = {}
    skipped = 0
    with catalog.open(encoding="utf-8") as recipes:
        for line_number, line in enumerate(recipes, start=1):
            parts = line.split(";", 2)
            if len(parts) < 2 or not parts[1].strip():
                skipped += 1
                continue

            recipe_url = parts[0]
            try:
                url = urlsplit(recipe_url)
                hostname = url.hostname
            except ValueError:
                skipped += 1
                continue
            if not hostname or url.scheme not in ("http", "https"):
                skipped += 1
                continue

            domain = normalize_domain(hostname)
            counts[domain] += 1
            domain_samples = samples.setdefault(domain, {})
            if len(domain_samples) < SAMPLE_LIMIT:
                domain_samples.setdefault(recipe_url, line_number)

    return counts, samples, skipped


def check_recipe(session, base_url, recipe_url, line_number):
    page_url = f"{base_url}/explore/recipe/all/{line_number}"
    try:
        response = session.get(page_url, timeout=(5, 45), allow_redirects=False)
    except requests.Timeout:
        return "request timed out"
    except requests.RequestException:
        return "request failed"

    if response.status_code != 200:
        return f"HTTP {response.status_code}"

    page = BeautifulSoup(response.text, "html.parser")
    for error in page.select("p.recipe-error"):
        if error.get_text(strip=True) == RECIPE_ERROR:
            original = page.select_one("button.open-original-recipe[data-recipe-url]")
            if original and original["data-recipe-url"] == recipe_url:
                return "failed"
            return "catalog URL mismatch"

    if page.select_one("#ingredients") and page.select_one("#instructions"):
        original = page.select_one("a.urla[href]")
        if original and original["href"] == recipe_url:
            return "worked"
        return "catalog URL mismatch"

    return "unexpected page"


def check_domain(base_url, samples, delay, record_completed):
    results = Counter()
    with requests.Session() as session:
        session.headers["Accept-Language"] = "en"
        for index, (recipe_url, line_number) in enumerate(samples.items()):
            if index > 0:
                sleep(delay)
            result = check_recipe(session, base_url, recipe_url, line_number)
            results[result] += 1
            record_completed()
    return results


def print_progress(completed, total, elapsed):
    remaining = total - completed
    eta = "estimating"
    if completed:
        seconds_left = ceil(elapsed * remaining / completed)
        eta = str(timedelta(seconds=seconds_left))
    print(f"Requests: {completed:,}/{total:,} completed, {remaining:,} remaining | ETA {eta}", flush=True)


def print_report(counts, results, skipped):
    failed_domains = []
    inconclusive_domains = []
    for domain in sorted(results, key=lambda name: (-counts[name], name)):
        outcomes = results[domain]
        tested = sum(outcomes.values())
        if outcomes["failed"] == tested:
            failed_domains.append(domain)
        if outcomes["worked"] + outcomes["failed"] < tested:
            inconclusive_domains.append(domain)

    print("\nDomains with 0% working and every sample showing the Explore error")
    for domain in failed_domains:
        print(f"  {domain}: 0/{results[domain]['failed']} worked, {counts[domain]:,} catalog rows")
    if not failed_domains:
        print("  None found.")

    if inconclusive_domains:
        print("\nDomains with inconclusive checks")
        for domain in inconclusive_domains:
            outcomes = ", ".join(f"{count} {label}" for label, count in results[domain].most_common())
            print(f"  {domain}: {outcomes}")

    total = sum(counts.values())
    removed = sum(counts[domain] for domain in failed_domains)
    print(f"\nDomains checked: {len(results):,} of {len(counts):,}")
    print(f"Current catalog: {total:,} recipe rows")
    print(f"Rows from domains with all samples failing: {removed:,}")
    print(f"Projected remaining catalog: {total - removed:,} recipe rows")
    if skipped:
        print(f"Skipped {skipped:,} catalog rows with missing or invalid recipe data.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://localhost:4888", help="Running Tamari instance")
    parser.add_argument("--catalog", type=Path, default=CATALOG, help="Catalog used by that instance")
    parser.add_argument("--domain", help="Check only this domain for a quick trial")
    parser.add_argument("--workers", type=int, default=6, help="Domains checked at once (default: 6)")
    parser.add_argument("--delay", type=float, default=3, help="Seconds between same-domain checks (default: 3)")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if not isfinite(args.delay) or args.delay <= 0:
        parser.error("--delay must be a positive number")

    try:
        counts, samples, skipped = read_catalog(args.catalog)
    except (OSError, UnicodeError) as error:
        parser.error(f"could not read catalog: {error}")
    if args.domain:
        domain = normalize_domain(args.domain.strip())
        if domain not in samples:
            parser.error(f"domain not found in catalog: {domain}")
        samples = {domain: samples[domain]}
    if not samples:
        parser.error("no recipes found in the catalog")

    base_url = args.base_url.rstrip("/")
    total_checks = sum(len(domain_samples) for domain_samples in samples.values())
    print(f"Checking {total_checks:,} recipes across {len(samples):,} domains at {base_url}", flush=True)
    results = {}
    completed_checks = 0
    progress_lock = Lock()

    def record_completed():
        nonlocal completed_checks
        with progress_lock:
            completed_checks += 1

    started_at = monotonic()
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        jobs = {}
        for domain, domain_samples in samples.items():
            job = executor.submit(check_domain, base_url, domain_samples, args.delay, record_completed)
            jobs[job] = domain
        pending = set(jobs)
        while pending:
            done, pending = wait(pending, timeout=PROGRESS_INTERVAL_SECONDS)
            for job in done:
                results[jobs[job]] = job.result()
            with progress_lock:
                completed = completed_checks
            print_progress(completed, total_checks, monotonic() - started_at)

    print_report(counts, results, skipped)


if __name__ == "__main__":
    main()
