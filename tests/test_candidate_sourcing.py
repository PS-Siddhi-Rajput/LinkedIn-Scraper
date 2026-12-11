"""Unit and offline integration tests for the candidate_sourcing pipeline."""

import csv
import json
import subprocess
import sys
from pathlib import Path
from typing import List

_ROOT_DIR = Path(__file__).resolve().parent.parent
_VENV_PYTHON = _ROOT_DIR / ".venv" / "Scripts" / "python.exe"

if (
    __name__ == "__main__"
    and _VENV_PYTHON.exists()
    and Path(sys.executable).resolve() != _VENV_PYTHON.resolve()
):
    raise SystemExit(subprocess.call([str(_VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]]))

if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

import pytest
from playwright.async_api import async_playwright

from linkedin_scraper.models import Education, Experience

from candidate_sourcing import (
    CandidateProfile,
    PeopleSearchScraper,
    SearchCandidate,
    StateStore,
    build_people_search_url,
    clean_extracted_skills,
    estimate_experience_years,
    export_ranked_csv,
    export_ranked_json,
    is_commercial_limit_text,
    normalize_profile_url,
    parse_job_description,
    rank_candidates,
)
import run_sourcing


def test_jd_parser_splits_required_preferred_and_avoids_false_positives():
    jd = """
    We need a Senior Backend Engineer with 4+ years of experience.
    Requirements:
    - Python, FastAPI, PostgreSQL, Docker, AWS
    - Experience with JavaScript and Django (good to know)
    Nice to have:
    - Kubernetes, Terraform
    """
    req = parse_job_description(
        role="Senior Backend Engineer",
        jd_text=jd,
        location="Bengaluru",
    )

    assert req.min_years_experience == 4.0
    assert "Python" in req.required_skills
    assert "FastAPI" in req.required_skills
    assert "JavaScript" in req.required_skills
    assert "Django" in req.required_skills
    # Should NOT false-match Java from JavaScript or Go from Django/good
    assert "Java" not in req.required_skills
    assert "Go" not in req.required_skills
    assert req.preferred_skills == ["Kubernetes", "Terraform"]
    assert any("Bengaluru" in q for q in req.search_queries)


def test_jd_parser_extracts_location_and_allows_cli_override():
    from candidate_sourcing import extract_location_from_jd, score_candidate

    jd_with_header = """
    Role: Backend Engineer
    Location: Bengaluru, India (Hybrid)
    Requirements: Python, FastAPI
    """
    req_auto = parse_job_description("Backend Engineer", jd_with_header)
    assert req_auto.location == "Bengaluru, India"
    assert any("Bengaluru, India" in q for q in req_auto.search_queries)

    # Primary city matching must not false-match Delhi via trailing "India"
    delhi = CandidateProfile(
        linkedin_url="https://www.linkedin.com/in/delhi-dev",
        location="Delhi, India",
        skills=["Python", "FastAPI"],
    )
    blr = CandidateProfile(
        linkedin_url="https://www.linkedin.com/in/blr-dev",
        location="Bangalore, Karnataka, India",
        skills=["Python", "FastAPI"],
    )
    assert score_candidate(delhi, req_auto).location_score == 0.0
    assert score_candidate(blr, req_auto).location_score > 0.0

    # Explicit override wins over JD location
    req_override = parse_job_description("Backend Engineer", jd_with_header, location="Hyderabad")
    assert req_override.location == "Hyderabad"

    # Inline phrase and pure-Remote handling
    assert extract_location_from_jd("We are hiring an engineer based in San Francisco, CA.") == "San Francisco, CA"
    assert extract_location_from_jd("Location: Remote") is None
    assert extract_location_from_jd("Experience in Python and scalable APIs.") is None


def test_jd_parser_extracts_role_and_cli_works_without_role_or_location(tmp_path: Path):
    from candidate_sourcing import extract_role_from_jd

    jd_text = """
    Role: AI Engineer
    Location: Bengaluru
    We are looking for an AI Engineer with 1 year of experience.
    Requirements: Python, FastAPI, LLM, RAG
    """
    req = parse_job_description(None, jd_text)
    assert req.role == "AI Engineer"
    assert req.location == "Bengaluru"
    assert req.min_years_experience == 1.0

    # Inline fallback when Role: header is omitted
    assert extract_role_from_jd("We are looking for an AI Engineer with 1 year of experience.") == "AI Engineer"
    # Template placeholders are ignored
    assert extract_role_from_jd("Role: <Target Role Title>") is None

    # Explicit role overrides JD role
    req_override = parse_job_description("MLOps Engineer", jd_text)
    assert req_override.role == "MLOps Engineer"

    # Missing role in both JD and CLI returns exit code 2 cleanly
    bad_jd = tmp_path / "no_role.txt"
    bad_jd.write_text("Requirements: Python, Docker", encoding="utf-8")
    assert run_sourcing.main(["--jd-file", str(bad_jd), "--dry-run"]) == 2

    # Valid JD file works with ONLY --jd-file and --dry-run
    good_jd = tmp_path / "ai_jd.txt"
    good_jd.write_text(jd_text, encoding="utf-8")
    rc = run_sourcing.main(
        [
            "--jd-file",
            str(good_jd),
            "--db",
            str(tmp_path / "state.db"),
            "--log-dir",
            str(tmp_path / "logs"),
            "--dry-run",
        ]
    )
    assert rc == 0


def test_state_store_deduplicates_across_runs_and_persists_cursors(tmp_path: Path):
    db_path = tmp_path / "state.db"
    assert normalize_profile_url("https://www.linkedin.com/in/Jane-Doe/?trk=abc") == (
        "https://www.linkedin.com/in/jane-doe"
    )

    with StateStore(db_path) as store:
        assert store.get_cursor("python engineer") == (1, False)
        store.update_cursor("python engineer", next_page=3, exhausted=False)
        store.mark_scraped(
            CandidateProfile(
                linkedin_url="https://www.linkedin.com/in/Jane-Doe/?miniProfileUrn=123",
                name="Jane Doe",
            ),
            role_tag="Python Engineer",
        )
        store.mark_failed("https://www.linkedin.com/in/private-user/")

    # Reopen in a fresh instance (simulating a rerun)
    with StateStore(db_path) as store2:
        assert store2.get_cursor("python engineer") == (3, False)
        unseen = store2.filter_unseen(
            [
                "https://www.linkedin.com/in/jane-doe/",
                "https://www.linkedin.com/in/private-user",
                "https://www.linkedin.com/in/new-candidate/?trk=xyz",
                "https://www.linkedin.com/in/New-Candidate/",
            ]
        )
        assert unseen == ["https://www.linkedin.com/in/new-candidate"]
        stats = store2.stats()
        assert stats == {"total_seen": 2, "scraped": 1, "failed": 1, "search_cursors": 1}


@pytest.mark.asyncio
async def test_people_search_card_extraction_and_cross_run_pagination(tmp_path: Path):
    sample_html = """
    <html><body><main>
      <ul>
        <li class="reusable-search__result-container">
          <a href="https://www.linkedin.com/in/alice-dev/?miniProfileUrn=1">
            <img alt="Alice" />
          </a>
          <a href="https://www.linkedin.com/in/alice-dev/?miniProfileUrn=1">
            <span aria-hidden="true">Alice Dev</span>
          </a>
          <div>Senior Python Engineer at Acme</div>
          <div>Bengaluru, India</div>
        </li>
        <li class="reusable-search__result-container">
          <a href="https://www.linkedin.com/in/bob-ml">
            <span aria-hidden="true">Bob ML</span>
          </a>
          <div>ML Platform Engineer</div>
          <div>Mumbai, India</div>
        </li>
        <li class="reusable-search__result-container">
          <a href="https://www.linkedin.com/in/ACoAA123">
            <span aria-hidden="true">LinkedIn Member</span>
          </a>
          <div>Software Engineer</div>
        </li>
      </ul>
    </main></body></html>
    """
    from candidate_sourcing.people_search import extract_search_candidates_from_page

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.set_content(sample_html)
        extracted = await extract_search_candidates_from_page(page, "python engineer", 1)
        await browser.close()

    assert len(extracted) == 2
    assert extracted[0].linkedin_url == "https://www.linkedin.com/in/alice-dev"
    assert extracted[0].name == "Alice Dev"
    assert extracted[1].linkedin_url == "https://www.linkedin.com/in/bob-ml"


@pytest.mark.asyncio
async def test_discover_unseen_candidates_resumes_without_duplicates(tmp_path: Path, monkeypatch):
    pages = {
        1: [
            SearchCandidate(linkedin_url="https://www.linkedin.com/in/user-1", name="U1", search_page=1),
            SearchCandidate(linkedin_url="https://www.linkedin.com/in/user-2", name="U2", search_page=1),
        ],
        2: [
            SearchCandidate(linkedin_url="https://www.linkedin.com/in/user-3", name="U3", search_page=2),
            SearchCandidate(linkedin_url="https://www.linkedin.com/in/user-4", name="U4", search_page=2),
        ],
        3: [
            SearchCandidate(linkedin_url="https://www.linkedin.com/in/user-5", name="U5", search_page=3),
            SearchCandidate(linkedin_url="https://www.linkedin.com/in/user-6", name="U6", search_page=3),
        ],
    }

    searcher = PeopleSearchScraper(page=None)  # type: ignore[arg-type]

    async def fake_scrape_page(keywords: str, page_num: int = 1) -> List[SearchCandidate]:
        return pages.get(page_num, [])

    monkeypatch.setattr(searcher, "scrape_search_page", fake_scrape_page)

    db_path = tmp_path / "state.db"
    with StateStore(db_path) as store:
        run1 = await searcher.discover_unseen_candidates(
            ["python engineer"], store, limit=2, max_pages_per_run=5, delay_range=(0, 0)
        )
        assert [c.linkedin_url for c in run1] == [
            "https://www.linkedin.com/in/user-1",
            "https://www.linkedin.com/in/user-2",
        ]
        for c in run1:
            store.mark_scraped(CandidateProfile(linkedin_url=c.linkedin_url, name=c.name))

        run2 = await searcher.discover_unseen_candidates(
            ["python engineer"], store, limit=3, max_pages_per_run=5, delay_range=(0, 0)
        )
        assert [c.linkedin_url for c in run2] == [
            "https://www.linkedin.com/in/user-3",
            "https://www.linkedin.com/in/user-4",
            "https://www.linkedin.com/in/user-5",
        ]
        assert set(c.linkedin_url for c in run1).isdisjoint(c.linkedin_url for c in run2)


def test_commercial_limit_detection_and_skill_cleaning():
    assert is_commercial_limit_text("You have reached the monthly limit for people searches.")
    assert not is_commercial_limit_text("Showing 120 results for Python Engineer")
    assert "page=3" in build_people_search_url("Python Engineer", page=3)

    cleaned = clean_extracted_skills(
        [
            "Python",
            "Endorsed by 4 colleagues at Acme",
            "FastAPI",
            "python",
            "Show all 25 skills",
            "12 endorsements",
            "PostgreSQL",
        ]
    )
    assert cleaned == ["Python", "FastAPI", "PostgreSQL"]


def test_rank_candidates_and_export_csv_json(tmp_path: Path):
    jd = """
    Looking for a Senior Python Backend Engineer with 3+ years experience.
    Required: Python, FastAPI, PostgreSQL, Docker, AWS.
    Nice to have: Kubernetes.
    """
    req = parse_job_description("Senior Python Backend Engineer", jd, location="Bengaluru")

    strong = CandidateProfile(
        linkedin_url="https://www.linkedin.com/in/strong-fit",
        name="Strong Fit",
        headline="Senior Python Backend Engineer | FastAPI & AWS",
        location="Bangalore, Karnataka, India",
        about="Building microservices with Python, FastAPI, PostgreSQL, Docker, Kubernetes.",
        email="strong@example.com",
        phone="+91-9876543210",
        skills=["Python", "FastAPI", "PostgreSQL", "Docker", "AWS", "Kubernetes"],
        experiences=[
            Experience(
                position_title="Senior Python Backend Engineer",
                institution_name="TechCo",
                duration="4 yrs 2 mos",
            )
        ],
        educations=[Education(institution_name="IIT", degree="B.Tech")],
    )

    weak = CandidateProfile(
        linkedin_url="https://www.linkedin.com/in/weak-fit",
        name="Weak Fit",
        headline="Frontend Intern",
        location="Delhi, India",
        skills=["React", "HTML"],
        experiences=[Experience(position_title="Intern", institution_name="WebCo", duration="6 mos")],
    )

    assert estimate_experience_years(strong.experiences) == 4.2
    ranked = rank_candidates([weak, strong], req)
    assert [r.profile.name for r in ranked] == ["Strong Fit", "Weak Fit"]
    assert ranked[0].rank == 1
    assert ranked[0].score.total_score > 90.0
    assert ranked[0].score.missing_required_skills == []
    assert ranked[1].score.total_score < 20.0

    csv_file = export_ranked_csv(ranked, tmp_path / "out.csv")
    json_file = export_ranked_json(ranked, tmp_path / "out.json", req)

    with csv_file.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert rows[0]["name"] == "Strong Fit"
    assert rows[0]["email"] == "strong@example.com"
    assert rows[0]["phone"] == "+91-9876543210"

    data = json.loads(json_file.read_text(encoding="utf-8"))
    assert data["total_candidates"] == 2
    assert data["candidates"][0]["rank"] == 1
    assert data["candidates"][0]["profile"]["email"] == "strong@example.com"
    assert data["candidates"][0]["profile"]["phone"] == "+91-9876543210"


def test_ranker_does_not_false_match_java_from_javascript():
    from candidate_sourcing import score_candidate

    req = parse_job_description(
        "Java Backend Engineer",
        "Required: Java, Spring Boot",
    )
    js_only = CandidateProfile(
        linkedin_url="https://www.linkedin.com/in/js-dev",
        name="JS Dev",
        headline="Frontend Engineer",
        skills=["JavaScript", "TypeScript", "React"],
    )
    breakdown = score_candidate(js_only, req)
    assert "Java" not in breakdown.matched_required_skills
    assert "Java" in breakdown.missing_required_skills


@pytest.mark.asyncio
async def test_fast_person_scraper_preserves_trailing_slash_for_detail_subpages(monkeypatch):
    from urllib.parse import urljoin
    from candidate_sourcing import FastPersonScraper

    scraper = FastPersonScraper(page=None)  # type: ignore[arg-type]
    captured_urls = []

    async def noop(*args, **kwargs):
        return None

    async def fake_name_loc():
        return "Alice", "Bengaluru"

    async def fake_headline():
        return "Python Engineer"

    async def fake_open():
        return False

    async def fake_about():
        return "Backend engineer"

    async def fake_contacts():
        return []

    async def fake_exps(base_url: str):
        captured_urls.append(urljoin(base_url, "details/experience"))
        return []

    async def fake_edus(base_url: str):
        captured_urls.append(urljoin(base_url, "details/education"))
        return []

    async def fake_skills(base_url: str):
        captured_urls.append(urljoin(base_url, "details/skills/"))
        return ["Python"]

    class DummyPage:
        async def wait_for_selector(self, *args, **kwargs):
            return None

    scraper.page = DummyPage()  # type: ignore[assignment]
    monkeypatch.setattr(scraper, "navigate_and_wait", noop)
    monkeypatch.setattr(scraper, "ensure_logged_in", noop)
    monkeypatch.setattr(scraper, "wait_and_focus", noop)
    monkeypatch.setattr(scraper, "scroll_page_to_half", noop)
    monkeypatch.setattr(scraper, "scroll_page_to_bottom", noop)
    monkeypatch.setattr(scraper, "_get_name_and_location", fake_name_loc)
    monkeypatch.setattr(scraper, "_get_headline", fake_headline)
    monkeypatch.setattr(scraper, "_check_open_to_work", fake_open)
    monkeypatch.setattr(scraper, "_get_about", fake_about)
    monkeypatch.setattr(scraper, "_get_contacts_on_current_page", fake_contacts)
    monkeypatch.setattr(scraper, "_get_experiences", fake_exps)
    monkeypatch.setattr(scraper, "_get_educations", fake_edus)
    monkeypatch.setattr(scraper, "_get_skills", fake_skills)

    profile = await scraper.scrape_candidate("https://www.linkedin.com/in/Alice-Dev/?trk=123")
    assert profile.linkedin_url == "https://www.linkedin.com/in/alice-dev"
    assert captured_urls == [
        "https://www.linkedin.com/in/alice-dev/details/experience",
        "https://www.linkedin.com/in/alice-dev/details/education",
        "https://www.linkedin.com/in/alice-dev/details/skills/",
    ]


def test_estimate_experience_years_handles_nested_company_headers():
    exps = [
        Experience(
            position_title="Innominds",
            institution_name="Full-time · 5 yrs 9 mos",
            linkedin_url="https://www.linkedin.com/company/39098/",
        ),
        Experience(
            position_title="Software Engineer",
            institution_name="Jan 2024 - Present · 3 yrs",
            linkedin_url="https://www.linkedin.com/company/39098/",
        ),
        Experience(
            position_title="Associate Software Engineer",
            institution_name="Nov 2021 - Dec 2023 · 2 yrs 2 mos",
            linkedin_url="https://www.linkedin.com/company/39098/",
        ),
        Experience(
            position_title="Software Engineering Trainee",
            institution_name="Apr 2021 - Oct 2021 · 7 mos",
            linkedin_url="https://www.linkedin.com/company/39098/",
        ),
    ]
    assert estimate_experience_years(exps) == 5.8


def test_extract_email_and_phone_from_contacts_and_about():
    from linkedin_scraper.models import Contact
    from candidate_sourcing import extract_email_and_phone

    contacts = [
        Contact(type="linkedin", value="https://www.linkedin.com/in/alice"),
        Contact(type="email", value="alice@example.com"),
        Contact(type="phone", value="+91 98765 43210", label="Mobile"),
    ]
    email, phone = extract_email_and_phone(contacts)
    assert email == "alice@example.com"
    assert phone == "+91 98765 43210"

    # Fallback to about text when Contact Info modal hides details
    about_only_email, about_only_phone = extract_email_and_phone(
        [],
        fallback_text="Backend Engineer (2021-2025). Reach me at bob.dev@company.io or +1 415-555-0199.",
    )
    assert about_only_email == "bob.dev@company.io"
    assert about_only_phone == "+1 415-555-0199"

    # Years/dates alone should not be mistaken for phone numbers
    no_email, no_phone = extract_email_and_phone([], fallback_text="Worked 2020-2025 on Python 3.11.9")
    assert no_email is None
    assert no_phone is None


@pytest.mark.asyncio
async def test_contact_modal_extraction_with_mock_html():
    from candidate_sourcing import FastPersonScraper

    modal_html = """
    <html><body>
      <main>
        <a href="/in/alice/overlay/contact-info/"
           onclick="event.preventDefault(); document.getElementById('d').setAttribute('open', '');">
          Contact info
        </a>
      </main>
      <dialog id="d">
        <div data-testid="dialog-content">
          <div data-component-type="LazyColumn">
            <div>
              <p>Email</p>
              <p><a href="mailto:alice.modal@example.com">alice.modal@example.com</a></p>
            </div>
            <div>
              <p>Phone</p>
              <p>+91 99887 76655 (Mobile)</p>
            </div>
          </div>
        </div>
      </dialog>
    </body></html>
    """
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.set_content(modal_html)
        scraper = FastPersonScraper(page)
        contacts = await scraper._get_contacts_on_current_page()
        await browser.close()

    from candidate_sourcing import extract_email_and_phone
    email, phone = extract_email_and_phone(contacts)
    assert email == "alice.modal@example.com"
    assert phone == "+91 99887 76655"


def test_sanitize_storage_state_file_normalizes_browser_cookies(tmp_path: Path):
    session_file = tmp_path / "session.json"
    session_file.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "li_at", "value": "x", "domain": ".linkedin.com", "path": "/", "secure": True, "sameSite": "no_restriction", "expirationDate": 1900000000},
                    {"name": "theme", "value": "dark", "domain": ".linkedin.com", "path": "/", "secure": False, "sameSite": None},
                    {"name": "insecure_none", "value": "y", "domain": ".linkedin.com", "path": "/", "secure": False, "sameSite": "no_restriction"},
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    assert run_sourcing.sanitize_storage_state_file(session_file) is True
    data = json.loads(session_file.read_text(encoding="utf-8"))
    assert data["cookies"][0]["sameSite"] == "None"
    assert data["cookies"][0]["expires"] == 1900000000.0
    assert data["cookies"][1]["sameSite"] == "Lax"
    assert data["cookies"][2]["sameSite"] == "Lax"
    # Second pass should report no changes needed
    assert run_sourcing.sanitize_storage_state_file(session_file) is False


@pytest.mark.asyncio
async def test_manual_browser_login_falls_back_channels_and_uses_ms_timeout(tmp_path: Path, monkeypatch):
    captured = {"channels": []}

    async def fake_wait_for_manual_login(page, timeout: int = 300000):
        captured["timeout"] = timeout

    class DummyPage:
        async def goto(self, url: str, **kwargs):
            captured["goto"] = url

    class DummyContext:
        async def new_page(self):
            return DummyPage()

        async def storage_state(self, path: str):
            captured["saved"] = path
            Path(path).write_text('{"cookies": [], "origins": []}', encoding="utf-8")

    class DummyBrowser:
        async def new_context(self, **kwargs):
            captured["context_kwargs"] = kwargs
            return DummyContext()

        async def close(self):
            captured["closed"] = True

    class DummyChromium:
        async def launch(self, **kwargs):
            ch = kwargs.get("channel")
            captured["channels"].append(ch)
            if ch == "chrome":
                raise RuntimeError("Chrome not installed")
            return DummyBrowser()

    class DummyPW:
        chromium = DummyChromium()

        async def stop(self):
            captured["stopped"] = True

    class DummyPWFactory:
        async def start(self):
            return DummyPW()

    monkeypatch.setattr(run_sourcing, "wait_for_manual_login", fake_wait_for_manual_login)
    monkeypatch.setattr(run_sourcing, "async_playwright", lambda: DummyPWFactory())

    session_file = tmp_path / "linkedin_session.json"
    used = await run_sourcing._manual_browser_login_and_save(session_file, timeout_seconds=300)

    assert used == "msedge"
    assert captured["channels"][:2] == ["chrome", "msedge"]
    assert captured["timeout"] == 300_000
    assert "user_agent" not in captured["context_kwargs"]
    assert session_file.exists()

    # _ensure_authenticated should return False when headed fallback needs manual login
    args = run_sourcing.build_arg_parser().parse_args(
        ["--jd", "Role: AI Engineer\nRequirements: Python", "--headed"]
    )
    ok = await run_sourcing._ensure_authenticated(
        browser=DummyBrowser(),  # type: ignore[arg-type]
        args=args,
        session_path=tmp_path / "missing_session.json",
        cookie_val=None,
        email=None,
        password=None,
    )
    assert ok is False


@pytest.mark.asyncio
async def test_scrape_batch_defaults_to_10_to_25_second_random_delay(tmp_path: Path, monkeypatch):
    import candidate_sourcing.profile_scraper as ps_mod
    from candidate_sourcing import FastPersonScraper

    scraper = FastPersonScraper(page=None)  # type: ignore[arg-type]
    sleep_calls = []

    async def fake_scrape_candidate(url: str, fallback_headline=None, fallback_location=None):
        return CandidateProfile(linkedin_url=url, name="Test User")

    async def fake_sleep(seconds: float):
        sleep_calls.append(seconds)

    monkeypatch.setattr(scraper, "scrape_candidate", fake_scrape_candidate)
    monkeypatch.setattr(ps_mod.asyncio, "sleep", fake_sleep)

    candidates = [
        SearchCandidate(linkedin_url="https://www.linkedin.com/in/u1"),
        SearchCandidate(linkedin_url="https://www.linkedin.com/in/u2"),
        SearchCandidate(linkedin_url="https://www.linkedin.com/in/u3"),
    ]
    with StateStore(tmp_path / "delay_state.db") as store:
        profiles = await scraper.scrape_batch(candidates, store, role_tag="AI Engineer")

    assert len(profiles) == 3
    assert len(sleep_calls) == 2
    assert all(10.0 <= s <= 25.0 for s in sleep_calls)


def test_cli_dry_run_and_rescore_cached(tmp_path: Path):
    jd_path = tmp_path / "jd.txt"
    jd_path.write_text("Requires Python, FastAPI, PostgreSQL. 2+ years experience.", encoding="utf-8")
    db_path = tmp_path / "state.db"
    out_dir = tmp_path / "outputs"
    log_dir = tmp_path / "logs"

    rc = run_sourcing.main(
        [
            "--role",
            "Python Backend Engineer",
            "--jd-file",
            str(jd_path),
            "--location",
            "Bengaluru",
            "--db",
            str(db_path),
            "--log-dir",
            str(log_dir),
            "--dry-run",
        ]
    )
    assert rc == 0
    assert list(log_dir.glob("sourcing_*.log"))

    with StateStore(db_path) as store:
        store.mark_scraped(
            CandidateProfile(
                linkedin_url="https://www.linkedin.com/in/cached-dev",
                name="Cached Dev",
                headline="Python Backend Engineer",
                location="Bengaluru",
                skills=["Python", "FastAPI", "PostgreSQL"],
                experiences=[
                    Experience(
                        position_title="Python Backend Engineer",
                        institution_name="Acme",
                        duration="3 yrs",
                    )
                ],
            )
        )

    rc2 = run_sourcing.main(
        [
            "--role",
            "Python Backend Engineer",
            "--jd-file",
            str(jd_path),
            "--location",
            "Bengaluru",
            "--db",
            str(db_path),
            "--output-dir",
            str(out_dir),
            "--log-dir",
            str(log_dir),
            "--rescore-cached",
        ]
    )
    assert rc2 == 0
    assert list(out_dir.glob("ranked_*.csv"))
    assert list(out_dir.glob("ranked_*.json"))
    log_files = list(log_dir.glob("sourcing_*.log"))
    assert log_files and any("Re-scoring 1 cached profiles" in lf.read_text(encoding="utf-8") for lf in log_files)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
