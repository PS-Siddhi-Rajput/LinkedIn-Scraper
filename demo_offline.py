
from pathlib import Path

from linkedin_scraper.models import Experience

from candidate_sourcing import (
    CandidateProfile,
    parse_job_description,
    rank_candidates,
    export_ranked_csv,
    export_ranked_json,
)

# 1. Load the actual sample job description
jd_text = Path("sample_jd.txt").read_text(encoding="utf-8")

requirements = parse_job_description(
    role="Senior Python Backend Engineer",
    jd_text=jd_text,
    location="Bengaluru",
)

print("\n========== JOB REQUIREMENTS ==========")
print("Role:", requirements.role)
print("Required skills:", requirements.required_skills)
print("Preferred skills:", requirements.preferred_skills)
print("Minimum experience:", requirements.min_years_experience)


# 2. Create fictional candidate profiles
# These are test records, NOT real LinkedIn profiles.

candidates = [
    CandidateProfile(
        linkedin_url="https://example.com/candidate/alex",
        name="Alex Morgan",
        headline="Senior Python Backend Engineer",
        location="Bengaluru, India",
        about="Experienced backend engineer building scalable APIs.",
        skills=[
            "Python", "FastAPI", "PostgreSQL",
            "Docker", "AWS", "Redis",
            "Kubernetes", "Terraform", "Playwright"
        ],
        experiences=[
            Experience(
                position_title="Senior Python Backend Engineer",
                institution_name="DemoTech",
                duration="5 yrs"
            )
        ],
    ),

    CandidateProfile(
        linkedin_url="https://example.com/candidate/sam",
        name="Sam Taylor",
        headline="Python Backend Developer",
        location="Bangalore, India",
        skills=[
            "Python", "Django", "PostgreSQL",
            "REST API", "Docker"
        ],
        experiences=[
            Experience(
                position_title="Python Backend Developer",
                institution_name="SampleSoft",
                duration="3 yrs"
            )
        ],
    ),

    CandidateProfile(
        linkedin_url="https://example.com/candidate/jordan",
        name="Jordan Lee",
        headline="Frontend Developer",
        location="Delhi, India",
        skills=["React", "JavaScript", "HTML", "CSS"],
        experiences=[
            Experience(
                position_title="Frontend Developer",
                institution_name="WebDemo",
                duration="2 yrs"
            )
        ],
    ),
]


# 3. Run the existing ranking engine
ranked = rank_candidates(candidates, requirements)


# 4. Display the ranked shortlist
print("\n========== RANKED CANDIDATES ==========")

for candidate in ranked:
    print(
        f"\nRank: {candidate.rank}"
        f"\nName: {candidate.profile.name}"
        f"\nScore: {candidate.score.total_score}/100"
        f"\nMatched skills: {candidate.score.matched_required_skills}"
        f"\nMissing skills: {candidate.score.missing_required_skills}"
        f"\nReasons: {candidate.score.reasons}"
    )


# 5. Export actual results using your project exporters
output_dir = Path("demo_outputs")
output_dir.mkdir(exist_ok=True)

csv_path = export_ranked_csv(
    ranked,
    output_dir / "demo_shortlist.csv"
)

json_path = export_ranked_json(
    ranked,
    output_dir / "demo_shortlist.json",
    requirements,
)

print("\n========== EXPORT COMPLETE ==========")
print("CSV:", csv_path)
print("JSON:", json_path)
print("Total candidates:", len(ranked))
