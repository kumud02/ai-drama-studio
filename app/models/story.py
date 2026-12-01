"""Validated story structure shared by generation, editing and saving."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, field_validator


class DialogueLine(BaseModel):
    character_id: str = ""
    text: str = ""
    # How the line is acted. The story is asked for one of the fixed TTS emotion
    # ids, so the take is performed instead of read flat. Empty keeps the
    # scene's mood (or the character's saved voice) in charge.
    emotion: str = ""

    @field_validator("text", "emotion")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class StoryCharacter(BaseModel):
    id: str = ""
    name: str = ""
    role: str = ""
    age: str = ""
    gender: str = ""
    appearance: str = ""
    clothing: str = ""
    personality: str = ""
    background: str = ""
    motivation: str = ""
    relationships: str = ""
    speech_style: str = ""
    voice_notes: str = ""
    # Canonical identity: stable traits every scene must keep, independent of a
    # single scene's action. Optional so older stories load unchanged.
    identity_notes: str = ""
    palette: str = ""
    signature_props: str = ""

    @field_validator(
        "id",
        "name",
        "role",
        "age",
        "gender",
        "appearance",
        "clothing",
        "personality",
        "background",
        "motivation",
        "relationships",
        "speech_style",
        "voice_notes",
        "identity_notes",
        "palette",
        "signature_props",
    )
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class Scene(BaseModel):
    id: str = ""
    title: str = ""
    location: str = ""
    time: str = ""
    characters: list[str] = Field(default_factory=list)
    action: str = ""
    emotion: str = ""
    dialogue: list[DialogueLine] = Field(default_factory=list)
    narration: str = ""
    visual_prompt: str = ""
    # Direction: optional, shared by the image prompt and the clip's motion
    # prompt so a shot keeps its lens and light from frame to take.
    shot: str = ""
    camera: str = ""
    lighting: str = ""
    continuity: str = ""
    # Tri-state: None means "infer from dialogue", so older stories still work.
    speaks_on_screen: bool | None = None

    @field_validator(
        "id",
        "title",
        "location",
        "time",
        "action",
        "emotion",
        "narration",
        "visual_prompt",
        "shot",
        "camera",
        "lighting",
        "continuity",
    )
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class StoryDocument(BaseModel):
    title: str = ""
    language: str = "ne"
    logline: str = ""
    synopsis: str = ""
    characters: list[StoryCharacter] = Field(default_factory=list)
    scenes: list[Scene] = Field(default_factory=list)


class StoryGenerateRequest(BaseModel):
    model: str = Field(min_length=1, max_length=120)
    # "ollama" (local), "openai", "gemini" or "mock".
    provider: str = Field(default="ollama", max_length=20)
    temperature: float = Field(default=0.8, ge=0.0, le=1.5)
    # Optional override: short stories generate much faster while building the app.
    scene_count: Optional[int] = Field(default=None, ge=1, le=20)
    note: str = Field(default="", max_length=500)

    @field_validator("model")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class StoryRewriteRequest(BaseModel):
    """Rewrite some scenes of the current story, leaving the rest untouched."""

    model: str = Field(min_length=1, max_length=120)
    provider: str = Field(default="ollama", max_length=20)
    temperature: float = Field(default=0.8, ge=0.0, le=1.5)
    scene_ids: list[str] = Field(default_factory=list, max_length=24)
    instruction: str = Field(default="", max_length=400)

    @field_validator("model")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class StorySaveRequest(BaseModel):
    document: StoryDocument
    note: str = Field(default="", max_length=500)


class StoryVersionSummary(BaseModel):
    id: str
    project_id: str
    version: int
    provider: str
    model: str
    status: str
    note: str = ""
    created_at: str


class StoryResponse(BaseModel):
    version: Optional[StoryVersionSummary] = None
    document: Optional[StoryDocument] = None
