# Start Tamari first. It must be running and serving the same Explore catalog.
# From the Tamari directory, run: python tools/check_explore_domains.py
# The checker uses http://localhost:4888 by default. Use --base-url for another instance.
# Run the same command to resume, or give --checkpoint a new filename for a fresh scan.
# Save report to file with this command: python -u tools/check_explore_domains.py 2>&1 | tee tools/explore-domain-report.txt
# Make sure to remove the old explore-domain-progress.sqlite3 before running to start over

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
from re import fullmatch
from threading import Lock
from time import monotonic, sleep
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup


CATALOG = Path(__file__).resolve().parents[1] / "app/static/explore-all-randomized.txt"
CHECKPOINT = Path(__file__).resolve().with_name("explore-domain-progress.sqlite3")
SCAN_MODE = "all_samples"  # Use "first_success" to stop a domain after its first working recipe.
SAMPLE_LIMIT = 10
DEFAULT_WORKERS = 3
DEFAULT_DELAY = 1.0
PROGRESS_INTERVAL_SECONDS = 60
ETA_WARMUP_SECONDS = 180
RECIPE_ERROR = "The retrieval or parsing of data for the requested recipe failed."
FAILURE_PREFIX = "failed: "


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
    # Older scans saved only "failed". Recheck those recipes to capture the code.
    return dict(db.execute("SELECT line_number, outcome FROM outcomes WHERE outcome != 'failed'"))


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
    code_element = page.select_one("p.recipe-error[data-error-code]")
    if code_element or any(error.get_text(strip=True) == RECIPE_ERROR for error in page.select("p.recipe-error")):
        original = page.select_one("button.open-original-recipe[data-recipe-url]")
        if not original or original["data-recipe-url"] != recipe_url:
            return "catalog URL mismatch"
        code = code_element["data-error-code"].strip() if code_element else ""
        if not fullmatch(r"[a-z][a-z0-9_]*", code):
            code = "no_error_code"
        return FAILURE_PREFIX + code

    if page.select_one("#ingredients") and page.select_one("#instructions"):
        original = page.select_one("a.urla[href]")
        if original and original["href"] == recipe_url:
            return "worked"
        return "catalog URL mismatch"

    return "unexpected page"


def check_domain(base_url, remaining_samples, results, delay, save_result, stop_after_success):
    with requests.Session() as session:
        session.headers["Accept-Language"] = "en"
        for recipe_url, line_number in remaining_samples:
            paused = bool(results)
            if paused:
                sleep(delay)
            result = check_recipe(session, base_url, recipe_url, line_number)
            result = save_result(line_number, result, paused)
            results[result] += 1
            if stop_after_success and result == "worked":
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


def run_scan(db, saved, base_url, samples, workers, delay, stop_after_success):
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
        if not remaining or (stop_after_success and outcomes["worked"]):
            results[domain] = outcomes
        else:
            pending_domains.append((domain, remaining, outcomes))

    print(f"Checking up to {total_checks:,} recipes across {len(samples):,} domains at {base_url}", flush=True)
    mode_label = "stop after the first working recipe per domain" if stop_after_success else "check every sampled recipe"
    print(f"Mode: {mode_label}", flush=True)
    if completed_checks:
        print(f"Restored {completed_checks:,} requests and {len(results):,} finished domains", flush=True)

    def save_result(line_number, outcome, paused):
        nonlocal completed_checks, pauses
        with progress_lock:
            with db:
                db.execute("""INSERT INTO outcomes (line_number, outcome) VALUES (?, ?)
                    ON CONFLICT(line_number) DO UPDATE SET outcome = excluded.outcome
                    WHERE outcomes.outcome = 'failed'""", (line_number, outcome))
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
            job = executor.submit(check_domain, base_url, remaining, outcomes, delay, save_result, stop_after_success)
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
            progress = f"Requests: {completed:,} completed"
            if stop_after_success:
                progress += f", {skipped:,} skipped after a success, up to {remaining:,} remaining"
            else:
                progress += f", {remaining:,} remaining"
            print(
                f"{progress} | Domains: {len(results):,}/{len(samples):,} | ETA {eta}",
                flush=True,
            )

    pause_time = timedelta(seconds=pauses * delay)
    print(f"This run: {pauses:,} pauses × {delay:g}s = {pause_time} total across workers", flush=True)
    return results


def describe_results(outcomes):
    tested = sum(outcomes.values())
    details = ", ".join(
        f"{count} {outcome.removeprefix(FAILURE_PREFIX)}"
        for outcome, count in outcomes.most_common()
        if outcome != "worked"
    )
    return f"{outcomes['worked']}/{tested} working | {details}"


def print_report(counts, results, skipped, stop_after_success):
    failed_domains = []
    domains_by_code = {}
    partial_domains = []
    inconclusive_domains = []
    for domain in sorted(results, key=lambda name: (-counts[name], name)):
        outcomes = results[domain]
        tested = sum(outcomes.values())
        worked = outcomes["worked"]
        failure_codes = {
            outcome.removeprefix(FAILURE_PREFIX): count
            for outcome, count in outcomes.items()
            if outcome.startswith(FAILURE_PREFIX)
        }
        failed = sum(failure_codes.values())
        if failed and failed == tested:
            failed_domains.append(domain)
            for code, count in failure_codes.items():
                domains_by_code.setdefault(code, []).append((domain, count, tested))
        elif not stop_after_success and 0 < worked < tested:
            partial_domains.append(domain)
        elif worked + failed < tested:
            inconclusive_domains.append(domain)

    for code in sorted(domains_by_code):
        print(f"\nDomains with 0% working with code {code}")
        for domain, count, tested in domains_by_code[code]:
            print(f"{domain}: 0/{tested} working | {count}/{tested} with this code | {counts[domain]:,} catalog rows")

    print("\nAll domains with 0% working")
    for domain in sorted(failed_domains):
        print(domain)

    if partial_domains:
        print("\nPartially working domains")
        for domain in partial_domains:
            print(f"{domain}: {describe_results(results[domain])}")

    if inconclusive_domains:
        print("\nDomains with inconclusive checks")
        for domain in inconclusive_domains:
            print(f"{domain}: {describe_results(results[domain])}")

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
    if SCAN_MODE not in ("all_samples", "first_success"):
        parser.error('SCAN_MODE must be "all_samples" or "first_success"')
    stop_after_success = SCAN_MODE == "first_success"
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
            results = run_scan(db, saved, base_url, samples, args.workers, args.delay, stop_after_success)
    except sqlite3.Error as error:
        parser.exit(1, f"Checkpoint error ({args.checkpoint}): {error}\n")

    print_report(counts, results, skipped, stop_after_success)


if __name__ == "__main__":
    main()
