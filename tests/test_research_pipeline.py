from pathlib import Path

import pytest
from pydantic import ValidationError

from pergold.market_data import parse_time
from pergold.media_review import inspect_media, read_cues
from pergold.research import ResearchBundle, StrategySpec
from pergold.strategy import InactiveStrategy, StrategyRegistry
from pergold.time_windows import TIME_PRIORITY_EVIDENCE, GoldTimeMap, setup_priority


def test_research_evidence_and_inactive_specs(root: Path):
    bundle = ResearchBundle(root / "research/manifest.json")
    registry = StrategyRegistry(bundle)
    for spec in ("sp2l", "pro_btb", "micromap", "time_analysis"):
        with pytest.raises(InactiveStrategy):
            registry.build(spec)
    assert registry.build("synthetic_crossover").warmup_bars == 5
    assert bundle.evidence["TIME-C1"].timestamp_seconds == 1360
    assert bundle.sources["time_video"].status == "reviewed_media"
    assert bundle.sources["time_video"].captions_cues == 746
    assert bundle.evidence["MM-I1"].classification == "inferred"
    assert bundle.evidence["GOLD-01"].source_id == "gold_article"
    assert bundle.evidence[TIME_PRIORITY_EVIDENCE].source_id == "time_video"
    spec = bundle.specs["sp2l"].model_dump()
    with pytest.raises(ValidationError, match="incomplete executable rules"):
        StrategySpec.model_validate({**spec, "status": "active"})


def test_gold_windows_adjust_for_tokyo_and_us_dst(root: Path):
    schedule = GoldTimeMap.load(root / "research/gold_windows.json")
    assert len(schedule.windows) == 11
    tokyo_summer = schedule.lookup(parse_time("2026-07-14T23:40:00Z"))
    tokyo_winter = schedule.lookup(parse_time("2026-12-14T23:40:00Z"))
    assert tokyo_summer["windows"] == tokyo_winter["windows"] == [{"id": "gold-02", "grade": "A"}]
    mismatch = schedule.lookup(parse_time("2026-03-16T12:40:00Z"))
    assert mismatch["new_york_early_shift"]
    assert mismatch["status"] == "overlap"
    assert [window["id"] for window in mismatch["windows"]] == ["gold-06", "gold-07"]
    summer_before_tokyo = schedule.lookup(parse_time("2026-07-14T21:40:00Z"))
    assert summer_before_tokyo["status"] == "unmapped"


def test_time_priority_requires_a_price_trigger():
    assert setup_priority(time_match=True, level_match=True, price_trigger=False) is None
    cases = [(True, True), (True, False), (False, True), (False, False)]
    assert [
        setup_priority(time_match=time_match, level_match=level_match, price_trigger=True)
        for time_match, level_match in cases
    ] == [1, 2, 3, 4]


def test_timed_transcript_parsing(tmp_path: Path):
    vtt = tmp_path / "captions.vtt"
    vtt.write_text(
        "WEBVTT\n\n00:01.100 --> 00:02.500 align:start\n<c>طلا</c>\n\n"
        "00:02.500 --> 00:04.000\nنمودار\n",
        encoding="utf-8",
    )
    cues = read_cues(vtt, offset=10)
    assert [(cue.start_seconds, cue.end_seconds, cue.text) for cue in cues] == [
        (11.1, 12.5, "طلا"),
        (12.5, 14.0, "نمودار"),
    ]
    txt = tmp_path / "transcript.txt"
    txt.write_text("0:05\nزمان نمونه\n[0:07] دوم\n", encoding="utf-8")
    cues = read_cues(txt)
    assert cues[0].end_seconds == 7 and cues[0].time_basis == "next_cue_start"
    assert cues[-1].end_seconds is None


def test_media_aligns_actual_frame_times_with_captions(tmp_path: Path):
    av = pytest.importorskip("av")
    image = pytest.importorskip("PIL.Image")
    clip = tmp_path / "fixture.mp4"
    with av.open(str(clip), "w") as video:
        stream = video.add_stream("mpeg4", rate=2)
        stream.width, stream.height = 32, 32
        stream.pix_fmt = "yuv420p"
        for color in ("red", "green", "blue", "yellow"):
            frame = av.VideoFrame.from_image(image.new("RGB", (32, 32), color))
            for packet in stream.encode(frame):
                video.mux(packet)
        for packet in stream.encode():
            video.mux(packet)

    caption = tmp_path / "fixture.srt"
    caption.write_text("1\n00:00:00,500 --> 00:00:01,500\nمتن آزمایشی\n", encoding="utf-8")
    output = tmp_path / "review"
    result = inspect_media(clip, output, source_id="fixture", step=0.5, captions=caption, offset=20)
    assert result["audio_available"] is False
    assert [f["source_seconds"] for f in result["frames"]] == [20.0, 20.5, 21.0, 21.5]
    assert [f["cue_ids"] for f in result["frames"]] == [[], ["cue-00001"], ["cue-00001"], []]
    assert (output / "frame-0002.png").is_file()
