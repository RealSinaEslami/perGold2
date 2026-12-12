import csv
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import Field, JsonValue, model_validator

from .config import Settings

Classification = Literal["explicit", "inferred", "unknown", "synthetic"]
RuleField = Literal[
    "setup",
    "entry",
    "exit",
    "stop",
    "target",
    "timeframe",
    "session",
    "indicator",
    "invalidation",
    "sizing",
    "risk",
    "news",
    "management",
    "market",
]
REQUIRED_FIELDS = {"setup", "entry", "exit", "stop", "target", "invalidation", "sizing", "risk"}


class Chapter(Settings):
    time_seconds: int = Field(ge=0)
    title_fa: str


class Source(Settings):
    id: str
    title: str
    kind: Literal["page", "video", "course_lesson", "document", "transcript", "synthetic"]
    status: Literal[
        "reviewed_text",
        "reviewed_media",
        "listed",
        "playback_unavailable",
        "licensed",
        "unreachable",
        "test_only",
    ]
    url: str | None = None
    local_path: Path | None = None
    video_id: str | None = None
    published_on: date | None = None
    duration_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    duration_is_approximate: bool = False
    audio_available: bool | None = None
    captions_language: str | None = None
    captions_cues: int | None = Field(default=None, gt=0)
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    chapters: tuple[Chapter, ...] = ()
    note_fa: str = ""

    @model_validator(mode="after")
    def check_chapters(self) -> "Source":
        if self.url is None and self.local_path is None:
            raise ValueError(f"{self.id} requires a URL or local path")
        if self.chapters:
            times = [chapter.time_seconds for chapter in self.chapters]
            if self.kind != "video" or times != sorted(set(times)):
                raise ValueError(f"{self.id} has invalid chapter order or media type")
            if self.duration_seconds is not None and times[-1] >= self.duration_seconds:
                raise ValueError(f"{self.id} has a chapter outside its duration")
        return self


class Manifest(Settings):
    schema_version: Literal[1]
    reviewed_on: date
    strategy_specs: Path
    evidence_ledger: Path
    sources: tuple[Source, ...] = Field(min_length=1)


class Evidence(Settings):
    evidence_id: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    classification: Classification
    confidence: Literal["high", "medium", "low", "unassessed"]
    category: str = Field(min_length=1)
    locator: str = Field(min_length=1)
    timestamp_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    frame_ref: str | None = None
    summary_fa: str = Field(min_length=1)


class Rule(Settings):
    field: RuleField
    classification: Classification
    description_fa: str = Field(min_length=1)
    evidence_ids: tuple[str, ...] = Field(min_length=1)
    value: JsonValue = None

    @model_validator(mode="after")
    def check_unknown(self) -> "Rule":
        if self.classification == "unknown" and self.value is not None:
            raise ValueError("unknown rules must have a null value")
        return self


class StrategySpec(Settings):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    kind: Literal["poursamadi", "synthetic/test-only"]
    status: Literal["active", "inactive"]
    reason_fa: str = ""
    rules: tuple[Rule, ...] = Field(min_length=1)
    parameters: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_completeness(self) -> "StrategySpec":
        if self.status == "inactive":
            if not self.reason_fa:
                raise ValueError(f"{self.id} needs an inactive reason")
            return self
        classification = "synthetic" if self.kind == "synthetic/test-only" else "explicit"
        defined = {rule.field for rule in self.rules if rule.classification == classification}
        unresolved = {
            rule.field
            for rule in self.rules
            if rule.classification != classification and rule.field in REQUIRED_FIELDS
        }
        missing = REQUIRED_FIELDS - defined | unresolved
        if missing:
            raise ValueError(
                f"{self.id} has incomplete executable rules: {', '.join(sorted(missing))}"
            )
        return self

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(eid for rule in self.rules for eid in rule.evidence_ids))


class SpecFile(Settings):
    schema_version: Literal[1]
    strategies: tuple[StrategySpec, ...] = Field(min_length=1)


class ResearchBundle:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.manifest = Manifest.model_validate_json(path.read_bytes())
        self.sources: dict[str, Source] = {}
        self.specs: dict[str, StrategySpec] = {}
        self.evidence: dict[str, Evidence] = {}
        for source in self.manifest.sources:
            if source.id in self.sources:
                raise ValueError(f"duplicate source id: {source.id}")
            self.sources[source.id] = source

        with self.ledger_path.open(encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                entry = Evidence.model_validate(
                    {key: value for key, value in row.items() if value not in ("", None)}
                )
                self._register_evidence(entry)

        for spec in SpecFile.model_validate_json(self.spec_path.read_bytes()).strategies:
            if spec.id in self.specs:
                raise ValueError(f"duplicate strategy id: {spec.id}")
            for rule in spec.rules:
                for evidence_id in rule.evidence_ids:
                    evidence = self.evidence.get(evidence_id)
                    if evidence is None or evidence.classification != rule.classification:
                        raise ValueError(f"{spec.id}: missing or mismatched evidence {evidence_id}")
                    if spec.kind == "poursamadi" and evidence.classification == "synthetic":
                        raise ValueError(f"{spec.id} references synthetic evidence")
            self.specs[spec.id] = spec

    def _register_evidence(self, entry: Evidence) -> None:
        source = self.sources.get(entry.source_id)
        if source is None or entry.evidence_id in self.evidence:
            raise ValueError(f"unknown source or duplicate evidence: {entry.evidence_id}")
        if entry.timestamp_seconds is not None:
            if source.kind not in {"video", "transcript"} or (
                source.duration_seconds is not None
                and entry.timestamp_seconds >= source.duration_seconds
            ):
                raise ValueError(f"invalid media timestamp: {entry.evidence_id}")
            if source.status != "reviewed_media" and entry.category != "chapter":
                raise ValueError(f"media content has not been reviewed: {entry.evidence_id}")
            if entry.category == "chapter" and entry.timestamp_seconds not in {
                chapter.time_seconds for chapter in source.chapters
            }:
                raise ValueError(f"undeclared chapter timestamp: {entry.evidence_id}")
        if entry.frame_ref is not None and (
            source.status != "reviewed_media" or entry.timestamp_seconds is None
        ):
            raise ValueError(
                f"frame evidence requires reviewed media and a timestamp: {entry.evidence_id}"
            )
        self.evidence[entry.evidence_id] = entry

    @property
    def ledger_path(self) -> Path:
        return self.path.parent / self.manifest.evidence_ledger

    @property
    def spec_path(self) -> Path:
        return self.path.parent / self.manifest.strategy_specs
