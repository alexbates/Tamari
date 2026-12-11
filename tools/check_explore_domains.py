"""Sample Explore recipe pages and report the catalog impact of removing domains."""

import argparse
import sqlite3
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from datetime import timedelta
from hashlib import sha256
from math import ceil, isfinite
from pathlib import Path
from random import Random
from threading import Lock
from time import monotonic, sleep
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup


CATALOG = Path(__file__).resolve().parents[1] / "app/static/explore-all-randomized.txt"
CHECKPOINT = Path(__file__).resolve().with_name("explore-domain-progress.sqlite3")
SAMPLE_LIMIT = 10
DEFAULT_WORKERS = 3
DEFAULT_DELAY = 1.0
PROGRESS_INTERVAL_SECONDS = 60
ETA_WARMUP_SECONDS = 180
RECIPE_ERROR = "The retrieval or parsing of data for the requested recipe failed."


def normalize_domain(hostname):
    return hostname.lower().rstrip(".").removeprefix("www.")


def read_catalog(catalog):
    counts = Counter()
    samples = {}
    skipped = 0
    digest = sha256()
    with catalog.open(encoding="utf-8") as recipes:
        for line_number, line in enumerate(recipes, start=1):
            digest.update(line.encode("utf-8"))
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

    return counts, samples, skipped, digest.hexdigest()


def load_checkpoint(db, catalog_digest, base_url):
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS scan (
            id INTEGER PRIMARY KEY CHECK (id = 1), catalog_digest TEXT, base_url TEXT
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS outcomes (
            line_number INTEGER PRIMARY KEY, outcome TEXT NOT NULL
        )""")
        db.execute("INSERT OR IGNORE INTO scan VALUES (1, ?, ?)", (catalog_digest, base_url))
        saved_scan = db.execute("SELECT catalog_digest, base_url FROM scan WHERE id = 1").fetchone()
        if saved_scan != (catalog_digest, base_url):
            raise sqlite3.DatabaseError("checkpoint belongs to a different catalog or base URL; use a new --checkpoint path")
    return dict(db.execute("SELECT line_number, outcome FROM outcomes"))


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


def check_domain(base_url, remaining_samples, results, delay, save_result):
    with requests.Session() as session:
        session.headers["Accept-Language"] = "en"
        for recipe_url, line_number in remaining_samples:
            paused = bool(results)
            if paused:
                sleep(delay)
            result = check_recipe(session, base_url, recipe_url, line_number)
            result = save_result(line_number, result, paused)
            results[result] += 1
            if result == "worked":
                break
    return results


def estimate_remaining(history, remaining_domains, workers):
    if remaining_domains == 0:
        return "0:00:00"
    if remaining_domains <= workers:
        return "waiting on the final domains"

    first_time, first_count = history[0]
    last_time, last_count = history[-1]
    elapsed = last_time - first_time
    finished = last_count - first_count
    if elapsed < ETA_WARMUP_SECONDS or finished < 3:
        return "collecting timing data"

    seconds_left = ceil(elapsed * remaining_domains / finished)
    return f"about {timedelta(seconds=seconds_left)}"


def run_scan(db, saved, base_url, samples, workers, delay):
    results = {}
    pending_domains = []
    completed_checks = 0
    pauses = 0
    progress_lock = Lock()
    total_checks = sum(len(domain_samples) for domain_samples in samples.values())

    for domain, domain_samples in samples.items():
        outcomes = Counter(saved[line] for line in domain_samples.values() if line in saved)
        completed_checks += sum(outcomes.values())
        remaining = [(url, line) for url, line in domain_samples.items() if line not in saved]
        if outcomes["worked"] or not remaining:
            results[domain] = outcomes
        else:
            pending_domains.append((domain, remaining, outcomes))

    print(f"Checking up to {total_checks:,} recipes across {len(samples):,} domains at {base_url}", flush=True)
    if completed_checks:
        print(f"Restored {completed_checks:,} requests and {len(results):,} finished domains", flush=True)

    def save_result(line_number, outcome, paused):
        nonlocal completed_checks, pauses
        with progress_lock:
            with db:
                db.execute("INSERT OR IGNORE INTO outcomes VALUES (?, ?)", (line_number, outcome))
                outcome = db.execute("SELECT outcome FROM outcomes WHERE line_number = ?", (line_number,)).fetchone()[0]
            completed_checks += 1
            pauses += paused
        return outcome

    # The first domains in the catalog tend to have more rows. Mix smaller and
    # larger domains across the run so the ETA sees both kinds of jobs.
    Random(0).shuffle(pending_domains)
    history = deque([(monotonic(), len(results))], maxlen=6)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        jobs = {}
        for domain, remaining, outcomes in pending_domains:
            job = executor.submit(check_domain, base_url, remaining, outcomes, delay, save_result)
            jobs[job] = domain
        pending = set(jobs)
        while pending:
            done, pending = wait(pending, timeout=PROGRESS_INTERVAL_SECONDS)
            for job in done:
                results[jobs[job]] = job.result()
            history.append((monotonic(), len(results)))
            with progress_lock:
                completed = completed_checks
            skipped = sum(len(samples[domain]) - sum(outcomes.values()) for domain, outcomes in results.items())
            remaining = total_checks - completed - skipped
            eta = estimate_remaining(history, len(pending), workers)
            print(
                f"Requests: {completed:,} completed, {skipped:,} skipped after a success, "
                f"up to {remaining:,} remaining | Domains: {len(results):,}/{len(samples):,} | ETA {eta}",
                flush=True,
            )

    pause_time = timedelta(seconds=pauses * delay)
    print(f"This run: {pauses:,} pauses × {delay:g}s = {pause_time} total across workers", flush=True)
    return results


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
    parser.add_argument(
        "--workers", type=int, default=DEFAULT_WORKERS, help="Domains checked at once (default: %(default)s)"
    )
    parser.add_argument(
        "--delay", type=float, default=DEFAULT_DELAY, help="Seconds between same-domain checks (default: %(default)s)"
    )
    parser.add_argument(
        "--checkpoint", type=Path, default=CHECKPOINT,
        help="SQLite progress file, resumed automatically (default: %(default)s)",
    )
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if not isfinite(args.delay) or args.delay <= 0:
        parser.error("--delay must be a positive number")

    try:
        counts, samples, skipped, catalog_digest = read_catalog(args.catalog)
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
    try:
        with closing(sqlite3.connect(args.checkpoint, check_same_thread=False)) as db:
            saved = load_checkpoint(db, catalog_digest, base_url)
            results = run_scan(db, saved, base_url, samples, args.workers, args.delay)
    except sqlite3.Error as error:
        parser.exit(1, f"Checkpoint error ({args.checkpoint}): {error}\n")

    print_report(counts, results, skipped)


if __name__ == "__main__":
    main()
