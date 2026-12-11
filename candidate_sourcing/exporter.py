"""JSON and CSV exporters for ranked LinkedIn candidate shortlists."""

import csv
import json
from pathlib import Path
from typing import List

from .models import JobRequirements, RankedCandidate


def export_ranked_json(
    ranked: List[RankedCandidate],
    output_path: str | Path,
    requirements: JobRequirements,
) -> Path:
    """Write ranked candidates and JD requirements to a JSON file."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "job_requirements": requirements.model_dump(),
        "total_candidates": len(ranked),
        "candidates": [item.model_dump() for item in ranked],
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def export_ranked_csv(
    ranked: List[RankedCandidate],
    output_path: str | Path,
) -> Path:
    """Write a flat recruiting shortlist CSV ordered by candidate rank."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fieldnames = [
        "rank",
        "total_score",
        "name",
        "headline",
        "location",
        "email",
        "phone",
        "linkedin_url",
        "estimated_years_experience",
        "recent_title",
        "recent_company",
        "matched_required_skills",
        "missing_required_skills",
        "matched_preferred_skills",
        "extracted_skills",
        "open_to_work",
        "reasons",
    ]

    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for item in ranked:
            p = item.profile
            s = item.score
            recent_exp = p.experiences[0] if p.experiences else None
            writer.writerow(
                {
                    "rank": item.rank,
                    "total_score": s.total_score,
                    "name": p.name or "",
                    "headline": p.headline or "",
                    "location": p.location or "",
                    "email": p.email or "",
                    "phone": p.phone or "",
                    "linkedin_url": p.linkedin_url,
                    "estimated_years_experience": s.estimated_years_experience,
                    "recent_title": recent_exp.position_title if recent_exp else "",
                    "recent_company": recent_exp.institution_name if recent_exp else "",
                    "matched_required_skills": ", ".join(s.matched_required_skills),
                    "missing_required_skills": ", ".join(s.missing_required_skills),
                    "matched_preferred_skills": ", ".join(s.matched_preferred_skills),
                    "extracted_skills": ", ".join(p.skills[:20]),
                    "open_to_work": p.open_to_work,
                    "reasons": " | ".join(s.reasons),
                }
            )

    return path
