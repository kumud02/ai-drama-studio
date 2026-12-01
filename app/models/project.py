"""Request and response schemas for projects, plus the workflow stages."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, field_validator

# The explicit workflow. Projects may go back to an earlier stage; dependent
# outputs will be marked stale (not deleted) once those steps exist.
STAGES = (
    "DRAFT",
    "STORY_READY",
    "CHARACTERS_READY",
    "SCENES_READY",
    "IMAGES_READY",
    "VIDEO_CLIPS_READY",
    "AUDIO_READY",
    "RENDERING",
    "COMPLETED",
)

STAGE_LABELS = {
    "DRAFT": "Draft",
    "STORY_READY": "Story ready",
    "CHARACTERS_READY": "Characters ready",
    "SCENES_READY": "Scenes ready",
    "IMAGES_READY": "Images ready",
    "VIDEO_CLIPS_READY": "Clips ready",
    "AUDIO_READY": "Audio ready",
    "RENDERING": "Rendering",
    "COMPLETED": "Completed",
}

LANGUAGES = {"ne": "Nepali", "en": "English", "hi": "Hindi"}
ASPECT_RATIOS = {"9:16": "Vertical 9:16 (Shorts / Reels / TikTok)", "16:9": "Widescreen 16:9"}
STYLES = (
    "cinematic 3D render",
    "cinematic 2D animation",
    "cinematic animated drama",
    "cinematic realistic drama",
    "oil painting",
    "anime style",
    "watercolor storybook",
    "comic book illustration",
)


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    idea: str = Field(default="", max_length=4000)
    language: str = "ne"
    aspect_ratio: str = "9:16"
    target_duration_sec: int = Field(default=60, ge=10, le=600)
    style: str = Field(default="cinematic animated drama", max_length=200)
    audience: str = Field(default="", max_length=200)

    @field_validator("title", "idea", "style", "audience")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("Title cannot be empty")
        return value

    @field_validator("language")
    @classmethod
    def _language(cls, value: str) -> str:
        if value not in LANGUAGES:
            raise ValueError(f"Unsupported language: {value}")
        return value

    @field_validator("aspect_ratio")
    @classmethod
    def _aspect_ratio(cls, value: str) -> str:
        if value not in ASPECT_RATIOS:
            raise ValueError(f"Unsupported aspect ratio: {value}")
        return value


class ProjectUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    idea: Optional[str] = Field(default=None, max_length=4000)
    language: Optional[str] = None
    aspect_ratio: Optional[str] = None
    target_duration_sec: Optional[int] = Field(default=None, ge=10, le=600)
    style: Optional[str] = Field(default=None, max_length=200)
    audience: Optional[str] = Field(default=None, max_length=200)
    stage: Optional[str] = None
    archived: Optional[bool] = None

    @field_validator("title")
    @classmethod
    def _title(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("Title cannot be empty")
        return value

    @field_validator("language")
    @classmethod
    def _language(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in LANGUAGES:
            raise ValueError(f"Unsupported language: {value}")
        return value

    @field_validator("aspect_ratio")
    @classmethod
    def _aspect_ratio(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in ASPECT_RATIOS:
            raise ValueError(f"Unsupported aspect ratio: {value}")
        return value

    @field_validator("stage")
    @classmethod
    def _stage(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in STAGES:
            raise ValueError(f"Unknown stage: {value}")
        return value


class Project(BaseModel):
    id: str
    title: str
    idea: str
    language: str
    aspect_ratio: str
    target_duration_sec: int
    style: str
    audience: str
    stage: str
    archived: bool
    dir_name: str
    created_at: str
    updated_at: str


def project_from_row(row) -> Project:
    """Build a Project from a sqlite3.Row."""
    data = dict(row)
    data["archived"] = bool(data.get("archived"))
    return Project(**data)
