# End-to-End System Flow

This document shows the complete execution flow of the LinkedIn Candidate Sourcing & Compatibility Ranker from a raw Job Description to a ranked shortlist.

## 1. End-to-End Pipeline Flowchart

```mermaid
flowchart TD
    A["CLI Input: run_sourcing.py (--jd-file or --jd)"] --> B["jd_parser.py: parse_job_description"]
    B --> B1["Extract Role, Location, Min Years"]
    B --> B2["Split Required vs Preferred Skills"]
    B --> B3["Build Rotated Search Queries"]

    B3 --> C["Setup Logging: logs/sourcing_role_timestamp.log"]
    C --> D{"Mode?"}

    D -->|"--dry-run"| Z1["Print Parsed Requirements and Exit"]
    D -->|"--rescore-cached"| R0["Load Cached Profiles from sourcing_state.db"]
    D -->|"Live Run"| E{"Auth Source"}

    E -->|"linkedin_session.json exists"| E1["BrowserManager.load_session"]
    E -->|"LINKEDIN_LI_AT / --cookie"| E2["login_with_cookie + save session"]
    E -->|"LINKEDIN_EMAIL + PASSWORD in .env"| E3["Resilient Login + save session"]

    E1 --> F{"--urls-file provided?"}
    E2 --> F
    E3 --> F

    F -->|"Yes"| F1["Load & Filter Unseen URLs via StateStore"]
    F -->|"No"| G["PeopleSearchScraper.discover_unseen_candidates"]

    G --> G1["Read Query Cursor from sourcing_state.db"]
    G1 --> G2["Open linkedin.com/search/results/people/?page=N"]
    G2 --> G3{"Commercial Limit or Empty?"}
    G3 -->|"Commercial Limit"| Z2["Raise RateLimitError and Stop Cleanly"]
    G3 -->|"Empty Page"| G4["Mark Query Exhausted & Rotate Next Query"]
    G3 -->|"Results Found"| G5["Skip 'LinkedIn Member' & Already-Seen URLs"]
    G5 --> G6["Advance Cursor (page = N+1) in StateStore"]
    G6 -->|"More needed and page < max-pages"| G2
    G6 -->|"Reached --limit or --max-pages"| H

    F1 --> H["FastPersonScraper.scrape_batch (3.5-6.5s delay)"]
    H --> H1["Main Profile: Name, Headline (skip pronouns), Location, About"]
    H1 --> H2["Contact Info Modal (+ About regex fallback for Email & Phone)"]
    H2 --> H3["/details/experience, /details/education, /details/skills/"]
    H3 --> H4["Save Profile to sourcing_state.db (status = scraped or failed)"]

    H4 --> I["ranker.py: rank_candidates (0-100 Score)"]
    R0 --> I
    I --> I1["Title (25%) + Required Skills (35%) + Preferred (15%) + Exp (15%) + Location (10%)"]
    I1 --> J["exporter.py: Export Sorted Shortlist"]
    J --> J1["outputs/ranked_role_timestamp.csv"]
    J --> J2["outputs/ranked_role_timestamp.json"]
```

---

## 2. Cross-Run Deduplication & Pagination Sequence

```mermaid
sequenceDiagram
    participant U as User / CLI
    participant DB as sourcing_state.db
    participant S as PeopleSearchScraper
    participant P as FastPersonScraper
    participant R as Ranker & Exporter

    U->>DB: Check cursor for Query 1
    DB-->>U: next_page = 1, exhausted = False
    U->>S: Discover up to 20 unseen profiles
    S->>DB: filter_unseen(page 1 URLs)
    DB-->>S: 10 unseen URLs
    S->>DB: update_cursor(Query 1, next_page = 2)
    S->>DB: filter_unseen(page 2 URLs)
    DB-->>S: 10 unseen URLs
    S->>DB: update_cursor(Query 1, next_page = 3)
    S-->>P: 20 unseen candidates
    loop For each candidate (3.5-6.5s pacing)
        P->>P: Scrape profile + Contact Info + Exp + Edu + Skills
        P->>DB: mark_scraped(profile_json)
    end
    P-->>R: 20 CandidateProfile objects
    R-->>U: Ranked CSV + JSON + Console Summary

    Note over U,DB: Next Rerun (Same Command)
    U->>DB: Check cursor for Query 1
    DB-->>U: next_page = 3, exhausted = False
    U->>S: Resume directly from Page 3 and skip all seen URLs
```

---

## 3. Stage-to-Module Map

| Stage | Module | Key Responsibility |
| :--- | :--- | :--- |
| **1. CLI & Config** | [run_sourcing.py](file:///c:/Users/SiddhiRajput/Downloads/Projects/LinkedIn_Scraper/run_sourcing.py) | Auto-delegates to `.venv`, loads `.env`, sets up console + `logs/` file logging, orchestrates run modes (`--dry-run`, `--rescore-cached`, `--urls-file`, live). |
| **2. JD Parsing** | [jd_parser.py](file:///c:/Users/SiddhiRajput/Downloads/Projects/LinkedIn_Scraper/candidate_sourcing/jd_parser.py) | Extracts `role`, `location`, `min_years_experience`, `required_skills`, `preferred_skills`, `title_keywords`, and rotated `search_queries`. |
| **3. State & Dedup** | [state_store.py](file:///c:/Users/SiddhiRajput/Downloads/Projects/LinkedIn_Scraper/candidate_sourcing/state_store.py) | Normalizes LinkedIn URLs (`https://www.linkedin.com/in/<slug>`), tracks `seen_profiles` and `search_cursors` in SQLite (`sourcing_state.db`). |
| **4. Discovery** | [people_search.py](file:///c:/Users/SiddhiRajput/Downloads/Projects/LinkedIn_Scraper/candidate_sourcing/people_search.py) | Paginates LinkedIn People Search, skips `"LinkedIn Member"` and seen profiles, detects Commercial Use Limit notices. |
| **5. Extraction** | [profile_scraper.py](file:///c:/Users/SiddhiRajput/Downloads/Projects/LinkedIn_Scraper/candidate_sourcing/profile_scraper.py) | Subclasses `PersonScraper` to extract headline, about, Contact Info modal + email/phone fallback, experiences, educations, and skills. |
| **6. Scoring** | [ranker.py](file:///c:/Users/SiddhiRajput/Downloads/Projects/LinkedIn_Scraper/candidate_sourcing/ranker.py) | Computes `0–100` normalized compatibility score, estimates experience years (handling nested roles), and generates match reasons. |
| **7. Export** | [exporter.py](file:///c:/Users/SiddhiRajput/Downloads/Projects/LinkedIn_Scraper/candidate_sourcing/exporter.py) | Writes ranked `.csv` and `.json` files under `outputs/`. |
