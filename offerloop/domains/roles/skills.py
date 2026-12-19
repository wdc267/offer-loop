"""Versioned interview Skills: trusted configuration, not executable plugins."""

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, Field


class Topic(BaseModel):
    key: str = Field(pattern=r"^[a-z_]+$")
    name: str = Field(min_length=1, max_length=40)
    terms: list[str] = Field(min_length=1, max_length=16)
    anchors: list[str] = Field(min_length=1, max_length=5)


class Skill(BaseModel):
    id: str = Field(pattern=r"^[a-z_]+$")
    version: int = Field(ge=1)
    name: str
    aliases: list[str]
    topics: list[Topic] = Field(min_length=2, max_length=10)


def registry():
    """Load authored local configurations; arbitrary uploaded Skills cannot run."""
    source = Path(__file__).resolve().parents[2] / "materials" / "interview-skills.json"
    values = [
        Skill.model_validate(item).model_dump()
        for item in json.loads(source.read_text(encoding="utf-8"))
    ]
    if len({item["id"] for item in values}) != len(values):
        raise ValueError("duplicate_skill_id")
    return values


def select_skill(role, jd):
    """Route by explicit role first, then JD keywords; freeze the selected version."""
    skills = registry()
    direct = next(
        (s for s in skills if any(a.lower() in role.lower() for a in s["aliases"])),
        None,
    )
    skill = direct or max(
        skills,
        key=lambda s: sum(
            t.lower() in jd.lower() for c in s["topics"] for t in c["terms"]
        ),
    )
    snapshot = json.loads(json.dumps(skill))
    scenario = next(
        (
            s
            for s in skills
            if s["id"] in ("banking", "enterprise")
            and any(a in role for a in s["aliases"])
        ),
        None,
    )
    if scenario and scenario["id"] != snapshot["id"]:
        snapshot["scenario"] = {
            "id": scenario["id"],
            "version": scenario["version"],
            "name": scenario["name"],
        }
        existing = {t["key"] for t in snapshot["topics"]}
        snapshot["topics"].extend(
            t for t in scenario["topics"] if t["key"] not in existing
        )
    snapshot["topics"].sort(
        key=lambda c: -sum(t.lower() in jd.lower() for t in c["terms"])
    )
    snapshot["hash"] = hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    return snapshot


def plan_metadata(skill, count=8):
    """Allocate stable topic IDs and difficulty without exposing answers."""
    return [
        {
            "id": f"q{i + 1}",
            "skill": skill["topics"][i % len(skill["topics"])]["key"],
            "difficulty": "基础" if i < 3 else "应用" if i < 6 else "深入",
        }
        for i in range(count)
    ]
