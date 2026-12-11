# LinkedIn Candidate Sourcing & Compatibility Ranker

An automated LinkedIn candidate discovery, deduplicated profile scraping, and JD-compatibility ranking tool built on top of [`joeyism/linkedin_scraper`](https://github.com/joeyism/linkedin_scraper).

Given a **role title** and **job description**, it:
1. Parses required skills, preferred skills, minimum experience, and rotated search queries.
2. Searches LinkedIn People results while tracking seen URLs and search page cursors in SQLite (`sourcing_state.db`), so reruns pull **new, unseen** candidates instead of repeating page 1.
3. Scrapes candidate profiles (headline, about, experiences, educations, and `/details/skills/`) using a slimmed-down Playwright scraper (~4 navigations/profile with randomized delays).
4. Scores candidates `0–100` against the JD and exports ranked `.csv` and `.json` shortlists.

---

## End-to-End Flow

```mermaid
flowchart LR
    JD["JD File (Role, Location, Skills, Exp)"] --> Parser["jd_parser.py"]
    Parser --> Queries["Search Queries & Requirements"]
    Queries --> Search["people_search.py"]
    DB[("sourcing_state.db\n(seen URLs + page cursors)")] <--> Search
    Search -->|"Unseen URLs (--limit 20)"| Scraper["profile_scraper.py\n(Profile + Contact + Exp + Edu + Skills)"]
    Scraper --> DB
    Scraper --> Ranker["ranker.py (0-100 Score)"]
    Parser --> Ranker
    Ranker --> Out["outputs/*.csv & *.json + logs/*.log"]
```

---

## Project Structure

```text
LinkedIn_Scraper/
├── candidate_sourcing/
│   ├── __init__.py          # Package exports
│   ├── models.py            # Pydantic models (JobRequirements, CandidateProfile, RankedCandidate)
│   ├── jd_parser.py         # Extracts skills, experience, title keywords, and search queries
│   ├── state_store.py       # SQLite deduplication & search page cursor persistence
│   ├── people_search.py     # LinkedIn People Search scraper + Commercial Use Limit guard
│   ├── profile_scraper.py   # FastPersonScraper subclass with /details/skills/ extraction
│   ├── ranker.py            # 0-100 compatibility scoring & ranking engine
│   └── exporter.py          # Ranked CSV & JSON exporters
├── linkedin_scraper/        # Cloned upstream joeyism/linkedin_scraper repository
├── tests/
│   └── test_candidate_sourcing.py
├── run_sourcing.py          # Main CLI entrypoint
├── demo_offline.py          # Offline ranking & export demo using sample data
├── sample_jd.txt            # Sample job description for testing
├── pytest.ini               # Pytest configuration
└── pyrefly.toml             # IDE/type-checker interpreter & search-path config
```

---

## Setup Steps (Windows PowerShell)

### 1. Create and activate the virtual environment
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 2. Install `linkedin_scraper` and dependencies
Install from the local `linkedin_scraper` folder in **standard (non-editable)** mode so `.venv\Lib\site-packages\linkedin_scraper` contains physical package files for both Python and IDE language servers (Pyrefly/Pylance):

```powershell
.\.venv\Scripts\python.exe -m pip install ".\linkedin_scraper[dev]"
```

> **Note:** Avoid `pip install -e ./linkedin_scraper` if your editor uses Pyrefly/Pyright, as PEP 660 editable import hooks can cause unresolved-import warnings against the cloned `linkedin_scraper/` directory.

### 3. Install Playwright Chromium
```powershell
.\.venv\Scripts\playwright.exe install chromium
```

### 4. Verify offline setup
Run the unit test suite, offline ranking demo, and CLI dry-run:

```powershell
.\.venv\Scripts\pytest.exe
.\.venv\Scripts\python.exe demo_offline.py
.\.venv\Scripts\python.exe run_sourcing.py --role "Senior Python Backend Engineer" --jd-file sample_jd.txt --location "Bengaluru" --dry-run
```

---

## LinkedIn Authentication

Live scraping requires an authenticated LinkedIn session file (`linkedin_session.json`).

**Option A — Manual login in real Chrome/Edge (recommended, supports CAPTCHA & 2FA):**
```powershell
.\.venv\Scripts\python.exe run_sourcing.py --jd-file sample_jd.txt --manual-auth --auth-only
```
*(Or omit `--auth-only` to log in manually and immediately start scraping.)*

**Option B — Using your `li_at` browser cookie:**
```powershell
.\.venv\Scripts\linkedin-scraper.exe auth login --cookie "<YOUR_LI_AT_COOKIE>" --session linkedin_session.json
```

Check session health anytime:
```powershell
.\.venv\Scripts\linkedin-scraper.exe auth status --session linkedin_session.json
```

---

## Usage

### 1. Preview JD parsing and search queries (no browser)
`Role:` and `Location:` are read automatically from the JD file when present:
```powershell
.\.venv\Scripts\python.exe run_sourcing.py --jd-file sample_jd.txt --dry-run
```

### 2. Run a live batch
```powershell
.\.venv\Scripts\python.exe run_sourcing.py --jd-file sample_jd.txt --headed
```

### 3. Rerun for fresh candidates
Running the same command again resumes from the saved page cursor in `sourcing_state.db` and skips all previously seen or scraped URLs.

### 4. Re-rank already-scraped profiles against an updated JD (0 LinkedIn requests)
```powershell
.\.venv\Scripts\python.exe run_sourcing.py --jd-file sample_jd.txt --rescore-cached
```

### 5. Scrape and rank a known list of profile URLs
```powershell
.\.venv\Scripts\python.exe run_sourcing.py --jd-file sample_jd.txt --urls-file urls.txt --headed
```

### Useful CLI Options
| Flag | Default | Description |
| :--- | :--- | :--- |
| `--role` | `None` | Target role title override (auto-extracted from JD if omitted) |
| `--jd` / `--jd-file` | *(required)* | Inline JD text or path to JD file |
| `--location` | `None` | Target city/region override (auto-extracted from JD if omitted) |
| `--skills` | `None` | Comma-separated required skills override |
| `--min-years` | `None` | Minimum years of experience override |
| `--limit` | `20` | Max new unseen profiles to fetch per run |
| `--max-pages` | `10` | Max LinkedIn People Search pages per run |
| `--min-delay` | `10.0` | Minimum random delay (seconds) between profile scrapes |
| `--max-delay` | `25.0` | Maximum random delay (seconds) between profile scrapes |
| `--session` | `linkedin_session.json` | Playwright session file |
| `--headed` | `False` | Show browser window (recommended for LinkedIn) |
| `--db` | `sourcing_state.db` | SQLite database for seen profiles & search cursors |
| `--output-dir` | `outputs` | Output directory for ranked `.csv` and `.json` files |
| `--log-dir` | `logs` | Directory for detailed timestamped run logs |
| `--verbose` | `False` | Enable DEBUG-level logging to console and log file |

---

## Compatibility Scoring Rubric

Scores are normalized to `0–100` across active criteria:
- **Required Skills (35%)** — Matches skills in extracted `/details/skills/`, headline, about, and experiences.
- **Title / Role Match (25%)** — Matches role keywords against headline and recent positions.
- **Preferred Skills (15%)** — Matches nice-to-have skills (if present in the JD).
- **Experience Fit (15%)** — Estimates total years from work history durations/dates vs. JD minimum.
- **Location Match (10%)** — Checks city/region match (with aliases like `Bengaluru` / `Bangalore`).

---

## Notes & Limitations
- **Free LinkedIn accounts** have a monthly Commercial Use Search Limit and may hide out-of-network profiles as `"LinkedIn Member"`. The scraper skips those placeholders and stops cleanly if LinkedIn displays a commercial limit notice.
- **LinkedIn Premium Business / Sales Navigator** removes the monthly commercial search limit, allowing larger `--limit` (e.g., `20–30`) and `--max-pages` runs, though reasonable delays and batch sizes should still be used to avoid rate limits.


Commands to run 
python demo_offline.py

python -m pytest tests/ -v

.\.venv\Scripts\python.exe run_sourcing.py --role "Senior Python Backend Engineer" --jd-file sample_jd.txt --location "Ahmedabad" --limit 20 --headed