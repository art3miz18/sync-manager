"""Bounded JSON payloads for untrusted client requests."""
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from .policy import MAX_BYTES, MAX_ENTRIES, MAX_FILES, parts, project_parts

Hash = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
ID = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Relative = Annotated[str, StringConstraints(min_length=1, max_length=1024)]
Credential = Annotated[str, StringConstraints(min_length=1, max_length=300)]


class Login(BaseModel):
    password: Credential


class Invite(BaseModel):
    role: Literal["browser", "peer"]


class PeerLink(BaseModel):
    code: Credential
    label: Label


class Pair(PeerLink):
    role: Literal["browser", "peer"]


class Project(BaseModel):
    label: Label
    folder: Relative


class BrowserMap(BaseModel):
    label: Label


class Entry(BaseModel):
    sha: Hash
    size: int = Field(ge=0, le=MAX_BYTES)


class Manifest(BaseModel):
    files: dict[Relative, Entry] = Field(max_length=MAX_FILES)
    folders: list[Relative] = Field(max_length=MAX_ENTRIES)
    blocked: list[Relative] = Field(max_length=MAX_ENTRIES)

    @model_validator(mode="after")
    def paths(self):
        if len(self.files) + len(self.folders) + len(self.blocked) > MAX_ENTRIES:
            raise ValueError("Manifest has too many paths")
        for path in (*self.files, *self.folders):
            project_parts(path)
        for path in self.blocked:
            parts(path)
        return self


class Preview(BaseModel):
    project: ID
    target_kind: Literal["browser", "peer"]
    target_project: ID
    left: Manifest
    right: Manifest
    selection: list[Relative] = Field(min_length=1, max_length=MAX_ENTRIES)
    mode: Literal["push", "pull", "both"]


class Start(BaseModel):
    resolutions: dict[Relative, Literal["push", "pull", "skip"]] = Field(max_length=MAX_ENTRIES)


class Status(BaseModel):
    sha: Hash | None = None
    error: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def outcome(self):
        if bool(self.sha) == bool(self.error):
            raise ValueError("Provide either a verified hash or a failure")
        return self
