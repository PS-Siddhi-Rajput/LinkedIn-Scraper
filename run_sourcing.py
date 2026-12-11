"""CLI entrypoint for JD-based LinkedIn candidate discovery, scraping, and ranking."""

import argparse
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import List, Optional

_ROOT_DIR = Path(__file__).resolve().parent
_VENV_PYTHON = _ROOT_DIR / ".venv" / "Scripts" / "python.exe"

# Allow running `python run_sourcing.py ...` from an unactivated terminal
# by transparently delegating to the project's .venv interpreter.
if (
    __name__ == "__main__"
    and _VENV_PYTHON.exists()
    and Path(sys.executable).resolve() != _VENV_PYTHON.resolve()
):
    raise SystemExit(subprocess.call([str(_VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]]))

if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

from dotenv import load_dotenv
from playwright.async_api import Page, TimeoutError as PlaywrightTimeoutError, async_playwright
from linkedin_scraper.callbacks import ConsoleCallback
from linkedin_scraper.core.auth import is_logged_in, login_with_cookie, wait_for_manual_login
from linkedin_scraper.core.browser import BrowserManager
from linkedin_scraper.core.exceptions import AuthenticationError, RateLimitError
from linkedin_scraper.core.utils import detect_rate_limit

from candidate_sourcing import (
    CandidateProfile,
    FastPersonScraper,
    JobRequirements,
    PeopleSearchScraper,
    SearchCandidate,
    StateStore,
    export_ranked_csv,
    export_ranked_json,
    parse_job_description,
    rank_candidates,
)


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower()).strip("_")
    return slug[:40] or "candidates"


def _load_jd_text(jd: Optional[str], jd_file: Optional[str]) -> str:
    if jd_file:
        path = Path(jd_file)
        if not path.exists():
            raise FileNotFoundError(f"JD file not found: {jd_file}")
        return path.read_text(encoding="utf-8")
    if jd:
        return jd
    raise ValueError("Provide either --jd or --jd-file.")


def _load_urls_file(urls_file: str, state_store: StateStore) -> List[SearchCandidate]:
    path = Path(urls_file)
    if not path.exists():
        raise FileNotFoundError(f"URLs file not found: {urls_file}")
    raw_urls = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    unseen = state_store.filter_unseen(raw_urls)
    return [SearchCandidate(linkedin_url=url) for url in unseen]


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Find, scrape, and rank LinkedIn candidates matching a Role + JD."
    )
    parser.add_argument(
        "--role",
        default=None,
        help="Target role title override (auto-extracted from JD if omitted).",
    )
    jd_group = parser.add_mutually_exclusive_group(required=True)
    jd_group.add_argument("--jd", help="Inline job description text.")
    jd_group.add_argument("--jd-file", help="Path to a text/markdown file containing the JD.")

    parser.add_argument(
        "--location",
        default=None,
        help="Target city/region override (auto-extracted from JD if omitted).",
    )
    parser.add_argument(
        "--skills",
        default=None,
        help="Optional comma-separated required skills override (e.g. 'Python,FastAPI,PostgreSQL').",
    )
    parser.add_argument(
        "--min-years",
        type=float,
        default=None,
        help="Optional minimum years of experience override.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Max new unseen profiles to fetch per run (default: 20).",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=10,
        help="Max People Search pages to visit per run (default: 10).",
    )
    parser.add_argument(
        "--min-delay",
        type=float,
        default=10.0,
        help="Minimum random delay in seconds between profile scrapes (default: 10.0).",
    )
    parser.add_argument(
        "--max-delay",
        type=float,
        default=25.0,
        help="Maximum random delay in seconds between profile scrapes (default: 25.0).",
    )
    parser.add_argument(
        "--session",
        default="linkedin_session.json",
        help="Path to Playwright session JSON (default: linkedin_session.json).",
    )
    parser.add_argument(
        "--cookie",
        default=None,
        help="Optional LinkedIn li_at cookie (falls back to $LINKEDIN_LI_AT if session file missing).",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Run a visible browser window (recommended for LinkedIn).",
    )
    parser.add_argument(
        "--manual-auth",
        action="store_true",
        help="Open real Chrome/Edge (no stealth overrides) for manual LinkedIn login/CAPTCHA and save the session.",
    )
    parser.add_argument(
        "--auth-only",
        action="store_true",
        help="Save/refresh the LinkedIn session and exit without scraping.",
    )
    parser.add_argument(
        "--no-stealth",
        action="store_true",
        help="Disable BrowserManager stealth overrides (helpful if a CAPTCHA iframe rejects stealth).",
    )
    parser.add_argument(
        "--db",
        default="sourcing_state.db",
        help="SQLite state DB path for seen profiles & search cursors (default: sourcing_state.db).",
    )
    parser.add_argument(
        "--output-dir",
        default="outputs",
        help="Directory to write ranked CSV and JSON files (default: outputs).",
    )
    parser.add_argument(
        "--urls-file",
        default=None,
        help="Optional file of LinkedIn profile URLs (skips People Search and scrapes unseen URLs directly).",
    )
    parser.add_argument(
        "--rescore-cached",
        action="store_true",
        help="Rank already-scraped profiles stored in --db without calling LinkedIn.",
    )
    parser.add_argument(
        "--log-dir",
        default="logs",
        help="Directory to write detailed run log files (default: logs).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Enable DEBUG-level logging to console and log file.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse JD, print generated queries and DB stats, and exit without opening a browser.",
    )
    return parser


def _setup_logging(log_dir: str, role: str, verbose: bool) -> Path:
    """Configure console + UTF-8 file logging and return the created log path."""
    log_base = Path(log_dir)
    log_base.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = log_base / f"sourcing_{_slugify(role)}_{stamp}.log"

    level = logging.DEBUG if verbose else logging.INFO
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        handler.close()

    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setLevel(level)
    stream_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(stream_handler)

    # Reduce Playwright/asyncio internal noise unless --verbose is passed
    logging.getLogger("asyncio").setLevel(logging.DEBUG if verbose else logging.WARNING)
    return log_path


def _print_requirements_summary(req: JobRequirements, state_store: StateStore) -> None:
    print("=== Parsed Job Requirements ===")
    print(f"Role:            {req.role}")
    print(f"Location:        {req.location or 'Any'}")
    print(f"Min Years Exp:   {req.min_years_experience or 'Not specified'}")
    print(f"Required Skills: {', '.join(req.required_skills) or 'None extracted'}")
    print(f"Preferred:       {', '.join(req.preferred_skills) or 'None'}")
    print("Search Queries:")
    for q in req.search_queries:
        next_page, exhausted = state_store.get_cursor(q)
        status = "exhausted" if exhausted else f"next page {next_page}"
        print(f"  - {q!r} ({status})")
    print(f"State DB Stats:  {json.dumps(state_store.stats())}")


def _print_and_export_results(
    profiles: List[CandidateProfile],
    requirements: JobRequirements,
    output_dir: str,
) -> None:
    ranked = rank_candidates(profiles, requirements)
    if not ranked:
        print("No profiles available to rank.")
        return

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = _slugify(requirements.role)
    out_base = Path(output_dir)
    csv_path = export_ranked_csv(ranked, out_base / f"ranked_{slug}_{stamp}.csv")
    json_path = export_ranked_json(ranked, out_base / f"ranked_{slug}_{stamp}.json", requirements)

    print(f"\n=== Top Ranked Candidates ({len(ranked)}) ===")
    for item in ranked:
        p = item.profile
        s = item.score
        print(
            f"#{item.rank:<2} [{s.total_score:5.1f}/100] {p.name or 'Unknown'} | "
            f"{p.headline or 'N/A'} | {p.linkedin_url}"
        )
        if p.email or p.phone:
            print(f"    contact: email={p.email or 'N/A'} | phone={p.phone or 'N/A'}")
        if s.reasons:
            print(f"    -> {' ; '.join(s.reasons)}")

    print(f"\nSaved CSV:  {csv_path}")
    print(f"Saved JSON: {json_path}")


def _load_project_env() -> None:
    """Load environment variables from workspace .env and linkedin_scraper/.env."""
    for candidate in (_ROOT_DIR / ".env", _ROOT_DIR / "linkedin_scraper" / ".env"):
        if candidate.exists():
            load_dotenv(dotenv_path=candidate, override=False)


async def _login_with_credentials_resilient(page: Page, email: str, password: str) -> None:
    """
    Authenticate on LinkedIn supporting both classic (#username/#password)
    and modern React login forms (multiple responsive input[type=email/password]).
    """
    await page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded", timeout=45000)
    await detect_rate_limit(page)

    email_loc = page.locator(
        'input#username:visible, input[name="session_key"]:visible, input[type="email"]:visible'
    ).first
    pass_loc = page.locator(
        'input#password:visible, input[name="session_password"]:visible, input[type="password"]:visible'
    ).first
    submit_loc = (
        page.locator('button[type="submit"]:visible')
        .or_(page.get_by_role("button", name="Sign in", exact=True))
        .first
    )

    try:
        await email_loc.wait_for(state="visible", timeout=20000)
        await pass_loc.wait_for(state="visible", timeout=10000)
    except PlaywrightTimeoutError as exc:
        raise AuthenticationError(
            f"LinkedIn login form did not become visible (current URL: {page.url})."
        ) from exc

    await email_loc.fill(email)
    await pass_loc.fill(password)
    await submit_loc.click()

    try:
        await page.wait_for_url(
            lambda url: any(tok in url for tok in ("feed", "checkpoint", "challenge", "authwall")),
            timeout=30000,
        )
    except PlaywrightTimeoutError:
        if "login" in page.url:
            raise AuthenticationError(
                "Login did not navigate away from /login. Check credentials or verify in browser."
            )

    current_url = page.url
    if "checkpoint" in current_url or "challenge" in current_url:
        raise AuthenticationError(
            f"LinkedIn security checkpoint / verification detected at {current_url}."
        )
    if "authwall" in current_url:
        raise AuthenticationError(f"LinkedIn authwall encountered at {current_url}.")

    if not await is_logged_in(page, wait_timeout=8000):
        raise AuthenticationError(
            f"Could not verify authenticated LinkedIn session after login (URL: {page.url})."
        )


def sanitize_storage_state_file(session_path: Path) -> bool:
    """
    Normalize browser-exported Playwright storage_state JSON in place.

    Converts extension-exported ``sameSite`` values (such as ``no_restriction``,
    ``unspecified``, lowercase strings, or ``null``) into Playwright's strict
    ``Strict`` | ``Lax`` | ``None`` values, and maps ``expirationDate`` to ``expires``.
    Returns True if the file was modified.
    """
    raw_text = session_path.read_text(encoding="utf-8")
    data = json.loads(raw_text)

    if isinstance(data, list):
        data = {"cookies": data, "origins": []}
        changed = True
    elif isinstance(data, dict):
        changed = False
        if "origins" not in data:
            data["origins"] = []
            changed = True
    else:
        return False

    cookies = data.get("cookies")
    if not isinstance(cookies, list):
        return False

    same_site_map = {
        "strict": "Strict",
        "lax": "Lax",
        "none": "None",
        "no_restriction": "None",
        "unspecified": "Lax",
    }

    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        raw_ss = cookie.get("sameSite")
        if raw_ss is None:
            normalized_ss = "Lax"
        else:
            normalized_ss = same_site_map.get(str(raw_ss).strip().lower(), "Lax")

        # Playwright / Chromium requires secure=True when sameSite == "None"
        if normalized_ss == "None" and not cookie.get("secure"):
            normalized_ss = "Lax"

        if cookie.get("sameSite") != normalized_ss:
            cookie["sameSite"] = normalized_ss
            changed = True

        if "expirationDate" in cookie and "expires" not in cookie:
            try:
                cookie["expires"] = float(cookie.pop("expirationDate"))
                changed = True
            except (TypeError, ValueError):
                cookie.pop("expirationDate", None)
                changed = True

    if changed:
        session_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return changed


_WINDOWS_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


async def _manual_browser_login_and_save(
    session_path: Path,
    timeout_seconds: int = 300,
) -> str:
    """
    Launch real desktop Chrome or Edge (falling back to Chromium) without stealth
    init scripts or Linux UA spoofing so CAPTCHA iframes render and accept clicks.
    """
    logger = logging.getLogger("run_sourcing")
    channels: List[Optional[str]] = (
        ["chrome", "msedge", None] if sys.platform == "win32" else ["chrome", None]
    )

    pw = await async_playwright().start()
    browser = None
    used_channel = "chromium"
    try:
        for ch in channels:
            try:
                launch_kwargs = {
                    "headless": False,
                    "ignore_default_args": ["--enable-automation"],
                    "args": ["--disable-blink-features=AutomationControlled"],
                }
                if ch is not None:
                    launch_kwargs["channel"] = ch
                browser = await pw.chromium.launch(**launch_kwargs)
                used_channel = ch or "chromium"
                break
            except Exception as exc:
                logger.debug("Could not launch browser channel %r: %s", ch, exc)

        if browser is None:
            raise AuthenticationError("Could not launch Chrome, Edge, or Chromium for manual login.")

        context = await browser.new_context(
            viewport={"width": 1280, "height": 800},
            locale="en-US",
        )
        page = await context.new_page()
        await page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded", timeout=45000)

        print(
            f"\n>>> Opened {used_channel} for manual LinkedIn login / CAPTCHA.\n"
            f">>> Complete login in the browser window (waiting up to {timeout_seconds // 60} minutes)..."
        )
        logger.info("Waiting for manual LinkedIn login in %s (timeout=%ds)...", used_channel, timeout_seconds)
        await wait_for_manual_login(page, timeout=timeout_seconds * 1000)

        session_path.parent.mkdir(parents=True, exist_ok=True)
        await context.storage_state(path=str(session_path))
        logger.info("Saved manually authenticated session to %s via %s", session_path, used_channel)
        print(f"Saved authenticated session to {session_path}")
        return used_channel
    finally:
        if browser is not None:
            await browser.close()
        await pw.stop()


async def _ensure_authenticated(
    browser: BrowserManager,
    args: argparse.Namespace,
    session_path: Path,
    cookie_val: Optional[str],
    email: Optional[str],
    password: Optional[str],
) -> bool:
    """
    Authenticate using cached session, cookie, or .env credentials.

    Returns True when authenticated inside ``browser``, or False when a native
    manual browser login is required.
    """
    logger = logging.getLogger("run_sourcing")

    if session_path.exists():
        try:
            if sanitize_storage_state_file(session_path):
                logger.info("Normalized cookie attributes in %s for Playwright compatibility", session_path)
            await browser.load_session(str(session_path))
            await browser.page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded", timeout=30000)
            if await is_logged_in(browser.page, wait_timeout=5000):
                logger.info("Verified active LinkedIn session from %s", session_path)
                return True
            logger.warning("Saved session %s is expired or logged out; attempting re-authentication...", session_path)
        except Exception as exc:
            logger.warning("Could not reuse session %s (%s); attempting re-authentication...", session_path, exc)

    if cookie_val:
        try:
            await login_with_cookie(browser.page, cookie_val)
            await browser.save_session(str(session_path))
            logger.info("Authenticated with cookie and saved session to %s", session_path)
            return True
        except AuthenticationError as exc:
            logger.warning("Cookie login failed: %s", exc)
            if not (email and password) and not args.headed:
                raise

    if email and password:
        try:
            await _login_with_credentials_resilient(browser.page, email=email, password=password)
            await browser.save_session(str(session_path))
            logger.info("Authenticated with credentials and saved session to %s", session_path)
            return True
        except AuthenticationError as exc:
            logger.warning("Credential login requires attention: %s", exc)
            if not args.headed:
                raise

    if args.headed:
        return False

    raise AuthenticationError(
        "LinkedIn session is missing or expired. Re-run with --manual-auth to sign in manually."
    )


async def _discover_and_scrape(
    browser: BrowserManager,
    args: argparse.Namespace,
    req: JobRequirements,
    state_store: StateStore,
    callback: ConsoleCallback,
) -> List[CandidateProfile]:
    """Discover unseen candidates (or load --urls-file) and scrape their profiles."""
    if args.urls_file:
        candidates = _load_urls_file(args.urls_file, state_store)[: args.limit]
        print(f"Loaded {len(candidates)} unseen profile URLs from {args.urls_file}.")
    else:
        searcher = PeopleSearchScraper(browser.page, callback=callback)
        candidates = await searcher.discover_unseen_candidates(
            queries=req.search_queries,
            state_store=state_store,
            limit=args.limit,
            max_pages_per_run=args.max_pages,
        )
        print(f"\nDiscovered {len(candidates)} new unseen candidate profiles.")

    if not candidates:
        return []

    scraper = FastPersonScraper(browser.page, callback=callback)
    return await scraper.scrape_batch(
        candidates,
        state_store=state_store,
        role_tag=req.role,
        delay_range=(args.min_delay, args.max_delay),
    )


async def _run_live(args: argparse.Namespace, req: JobRequirements, state_store: StateStore) -> int:
    _load_project_env()
    logger = logging.getLogger("run_sourcing")
    session_path = Path(args.session)
    cookie_val = args.cookie or os.getenv("LINKEDIN_LI_AT")
    email = os.getenv("LINKEDIN_EMAIL") or os.getenv("LINKEDIN_USERNAME")
    password = os.getenv("LINKEDIN_PASSWORD")

    if not args.manual_auth and not args.headed and not session_path.exists() and not cookie_val and not (email and password):
        msg = (
            f"Session file '{session_path}' not found and no credentials/cookie found. "
            "Set LINKEDIN_EMAIL & LINKEDIN_PASSWORD in .env or run with --manual-auth."
        )
        logger.error(msg)
        print(f"Error: {msg}", file=sys.stderr)
        return 3

    callback = ConsoleCallback()
    headless = False if args.headed else True
    browser_ua = _WINDOWS_USER_AGENT if sys.platform == "win32" else None
    profiles: List[CandidateProfile] = []

    try:
        if args.manual_auth:
            await _manual_browser_login_and_save(session_path)
            if args.auth_only:
                return 0

        need_manual = False
        async with BrowserManager(
            headless=headless,
            stealth=not args.no_stealth,
            user_agent=browser_ua,
        ) as browser:
            authenticated = await _ensure_authenticated(
                browser=browser,
                args=args,
                session_path=session_path,
                cookie_val=cookie_val,
                email=email,
                password=password,
            )
            if not authenticated:
                need_manual = True
            elif args.auth_only:
                return 0
            else:
                profiles = await _discover_and_scrape(browser, args, req, state_store, callback)

        if need_manual:
            await _manual_browser_login_and_save(session_path)
            if args.auth_only:
                return 0
            async with BrowserManager(
                headless=headless,
                stealth=not args.no_stealth,
                user_agent=browser_ua,
            ) as browser:
                await browser.load_session(str(session_path))
                profiles = await _discover_and_scrape(browser, args, req, state_store, callback)

        if not profiles:
            print("No new unseen profiles found in this run.")
            return 0
    except AuthenticationError as exc:
        logger.error("Authentication error: %s", exc)
        print(f"\nAuthentication error: {exc}", file=sys.stderr)
        print(
            "Run with --manual-auth to sign in manually in the browser:\n"
            "  .\\.venv\\Scripts\\python.exe run_sourcing.py --jd-file sample_jd.txt --manual-auth",
            file=sys.stderr,
        )
        return 3
    except RateLimitError as exc:
        logger.error("Rate limit / search limit reached: %s", exc)
        print(f"\nRate limit / search limit reached: {exc}", file=sys.stderr)
        return 4
    except Exception as exc:
        logger.exception("Unexpected error during live run: %s", exc)
        print(f"\nError: {exc}", file=sys.stderr)
        return 1

    _print_and_export_results(profiles, req, args.output_dir)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    jd_text = _load_jd_text(args.jd, args.jd_file)
    explicit_skills = (
        [s.strip() for s in args.skills.split(",") if s.strip()] if args.skills else None
    )
    try:
        req = parse_job_description(
            role=args.role,
            jd_text=jd_text,
            location=args.location,
            explicit_required_skills=explicit_skills,
            min_years_override=args.min_years,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    log_path = _setup_logging(args.log_dir, req.role, args.verbose)
    logger = logging.getLogger("run_sourcing")
    logger.info("Log file: %s", log_path)

    with StateStore(args.db) as state_store:
        _print_requirements_summary(req, state_store)

        if args.dry_run:
            return 0

        if args.rescore_cached:
            cached = state_store.get_cached_profiles()
            logger.info("Re-scoring %d cached profiles from %s", len(cached), args.db)
            _print_and_export_results(cached, req, args.output_dir)
            print(f"Log file:   {log_path}")
            return 0

        rc = asyncio.run(_run_live(args, req, state_store))
        print(f"Log file:   {log_path}")
        return rc


if __name__ == "__main__":
    raise SystemExit(main())
