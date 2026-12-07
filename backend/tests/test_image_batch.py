"""image_agent.run_batch (Phase 2 T2.4): generate -> post-process -> QC ->
regenerate failed slots once. No AI calls: `generate` and `qc` are always
fakes; images are tiny real Pillow fixtures."""

from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app.ai import image_agent as ia
from app.ai import image_postprocess as ip
from app.ai.errors import OpenRouterError
from app.ai.openrouter_client import GeneratedImage, ImageGenerationResult
from app.services import brand_assets_service
from app.services.draft_service import valid_candidate_id

REL = "brand_candidates/pro/1"
BRIEF = ia.ImageBrief(
    name="Harbour Plumbing",
    industry="Plumbing",
    description="Fast repairs",
    services=("Boiler repair", "Drain cleaning"),
    palette=("#1E3A8A",),
    style_card="modern",
    mood="calm",
    allow_people=False,
)


@pytest.fixture(autouse=True)
def small_photo_targets(monkeypatch):
    # Keep section fixtures tiny; the real target is 1200x900.
    monkeypatch.setitem(ia.PHOTO_TARGETS, "section", ((200, 150), 75))


def _png(img: Image.Image) -> bytes:
    buf = BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def logo_bytes(size=256) -> bytes:
    img = Image.new("RGB", (size, size), (255, 255, 255))
    ImageDraw.Draw(img).ellipse((size * 0.3, size * 0.3, size * 0.7, size * 0.7), fill=(200, 30, 60))
    return _png(img)


def photo_bytes(width=400, height=225) -> bytes:
    img = Image.new("RGB", (width, height), (40, 90, 140))
    ImageDraw.Draw(img).rectangle((width // 2, 20, width - 20, height - 20), fill=(220, 180, 60))
    return _png(img)


def image(data: bytes) -> GeneratedImage:
    return GeneratedImage(data=data, mime_type="image/png")


class FakeGenerate:
    """Each call pops the next script entry: a list of image bytes, or an
    exception to raise. Past the script, every call returns `default`."""

    def __init__(self, *script, default=None, usage=None):
        self.script = list(script)
        self.default = default
        self.usage = usage or {"prompt_tokens": 10, "completion_tokens": 100, "cost": 0.04}
        self.calls: list[dict] = []

    def __call__(self, prompt, *, model, n, aspect_ratio=None, **_):
        self.calls.append({"prompt": prompt, "model": model, "n": n, "aspect_ratio": aspect_ratio})
        entry = self.script.pop(0) if self.script else self.default
        if isinstance(entry, Exception):
            raise entry
        if entry is None:
            entry = []
        images = [image(d) for d in entry][:n] if not callable(entry) else [image(entry()) for _ in range(n)]
        return ImageGenerationResult(model=model, requested=n, images=images, usage=dict(self.usage))


class FakeQc:
    """`verdicts` is a list of booleans consumed in call order (True = pass);
    past the list every call passes."""

    def __init__(self, *verdicts):
        self.verdicts = list(verdicts)
        self.calls: list[dict] = []

    def __call__(self, image_in, role, brief, *, model, mime="image/png", subject=None):
        if isinstance(image_in, (bytes, bytearray)):
            source = BytesIO(image_in)
        else:
            assert Path(image_in).is_file()
            source = Path(image_in)
        with Image.open(source) as opened:  # closed again, so a failed file can be deleted
            fmt, seen = opened.format, opened.copy()
        self.calls.append({"input": image_in, "image": seen, "format": fmt, "role": role, "model": model,
                           "mime": mime, "subject": subject})
        ok = self.verdicts.pop(0) if self.verdicts else True
        return ia.QcResult(
            has_text=not ok, has_watermark=False, has_artifacts=False, matches_brief=True,
            background_is_plain=True, score_1_5=4 if ok else 2, notes="internal note",
            usage={"prompt_tokens": 50, "completion_tokens": 5, "cost": 0.001},
        )


def run(tmp_path, role="logo", *, generate, qc, n=3, **kwargs):
    return ia.run_batch(
        role, BRIEF, n=n, model="img-model", qc_model="qc-model", min_score=3,
        project_root=tmp_path, rel_dir=kwargs.pop("rel_dir", REL), generate=generate, qc=qc, **kwargs,
    )


def files_in(tmp_path, rel=REL):
    folder = tmp_path / rel
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


# --- happy path ---------------------------------------------------------------


def test_all_pass_one_call_three_candidates(tmp_path):
    gen = FakeGenerate(default=logo_bytes)
    qc = FakeQc()
    result = run(tmp_path, generate=gen, qc=qc)

    assert result.status == "succeeded"
    assert result.passed_count == 3 and not result.rejected
    assert [c["n"] for c in gen.calls] == [3]
    assert gen.calls[0]["aspect_ratio"] == "1:1" and gen.calls[0]["model"] == "img-model"
    assert len(qc.calls) == 3 and all(c["model"] == "qc-model" for c in qc.calls)
    assert len(files_in(tmp_path)) == 3

    for record in result.records():
        assert set(record) == {"id", "path", "passed", "qc"}
        assert record["passed"] is True
        assert record["path"] == f"{REL}/{record['id']}.png"
        assert set(record["qc"]) == set(ia.USER_SAFE_QC_KEYS)  # no notes / errors / usage
        saved = Image.open(tmp_path / record["path"])
        assert saved.format == "PNG" and saved.mode == "RGBA" and saved.size == (ia.LOGO_SIZE, ia.LOGO_SIZE)
        assert saved.getpixel((0, 0))[3] == 0  # background removed
    assert result.candidates[0].qc["notes"] == "internal note"  # admin view keeps it


def test_section_is_cropped_to_4_3_webp(tmp_path):
    gen = FakeGenerate(default=lambda: photo_bytes(500, 500))
    qc = FakeQc()
    result = run(tmp_path, "section", generate=gen, qc=qc, n=2, subjects=["Boiler repair"])
    assert result.status == "succeeded" and result.passed_count == 2
    assert gen.calls[0]["aspect_ratio"] == "4:3"
    assert all(c["mime"] == "image/webp" for c in qc.calls)
    saved = Image.open(tmp_path / result.candidates[0].path)
    assert saved.format == "WEBP" and saved.size == (200, 150)


def test_hero_role_is_refused(tmp_path):
    """T11.1: AI hero images were removed."""
    with pytest.raises(ValueError):
        run(tmp_path, "hero", generate=FakeGenerate(default=photo_bytes), qc=FakeQc(), n=1)


def test_logo_qc_sees_mark_on_white_but_file_stays_transparent(tmp_path):
    qc = FakeQc()
    result = run(tmp_path, generate=FakeGenerate(default=logo_bytes), qc=qc, n=1)
    seen = qc.calls[0]["image"]
    assert isinstance(qc.calls[0]["input"], bytes) and qc.calls[0]["mime"] == "image/png"
    assert qc.calls[0]["format"] == "PNG" and seen.mode == "RGB"
    assert seen.getpixel((0, 0)) == (255, 255, 255)
    assert seen.getpixel((ia.LOGO_SIZE // 2, ia.LOGO_SIZE // 2)) == (200, 30, 60)
    saved = Image.open(tmp_path / result.candidates[0].path)
    assert saved.mode == "RGBA" and saved.getpixel((0, 0))[3] == 0


@pytest.mark.parametrize("role", ["section"])
def test_photo_qc_sees_the_saved_file(tmp_path, role):
    qc = FakeQc()
    result = run(tmp_path, role, generate=FakeGenerate(default=lambda: photo_bytes(400, 300)), qc=qc, n=1)
    call = qc.calls[0]
    assert Path(call["input"]).resolve() == (tmp_path / result.candidates[0].path).resolve()
    assert call["format"] == "WEBP" and call["mime"] == "image/webp"


# --- regenerate once ------------------------------------------------------------


def test_qc_failure_is_regenerated_once_and_passes(tmp_path):
    gen = FakeGenerate(default=logo_bytes)
    qc = FakeQc(True, False, True)  # slot 1 fails first time, passes on regenerate
    result = run(tmp_path, generate=gen, qc=qc)

    assert result.status == "succeeded" and result.passed_count == 3
    assert [c["n"] for c in gen.calls] == [3, 1]
    assert [c.slot for c in result.candidates] == [0, 1, 2]
    assert [c.attempt for c in result.candidates] == [1, 2, 1]
    assert [(r["slot"], r["attempt"], r["stage"]) for r in result.rejected] == [(1, 1, "qc")]
    assert len(files_in(tmp_path)) == 3  # the failed candidate's file was deleted


def test_failing_twice_returns_fewer_than_n(tmp_path):
    gen = FakeGenerate(default=logo_bytes)
    qc = FakeQc(True, False, False, False, False)
    result = run(tmp_path, generate=gen, qc=qc)

    assert result.status == "succeeded"
    assert result.passed_count == 1
    assert [c["n"] for c in gen.calls] == [3, 2]  # only one regenerate round
    assert len(qc.calls) == 5
    assert len(result.rejected) == 4
    assert len(files_in(tmp_path)) == 1


def test_all_fail_qc_is_failed_not_refused(tmp_path):
    gen = FakeGenerate(default=logo_bytes)
    result = run(tmp_path, generate=gen, qc=FakeQc(*[False] * 6))
    assert result.status == "failed" and result.passed_count == 0
    assert result.records() == []
    assert files_in(tmp_path) == []


def test_fewer_images_than_asked_regenerates_missing_slots(tmp_path):
    gen = FakeGenerate([logo_bytes()], default=logo_bytes)
    result = run(tmp_path, generate=gen, qc=FakeQc())
    assert result.passed_count == 3
    assert [c["n"] for c in gen.calls] == [3, 2]
    assert {r["reason"] for r in result.rejected} == {"no image returned"}


# --- refused / failed -----------------------------------------------------------


def test_refusal_everywhere_is_refused(tmp_path):
    gen = FakeGenerate([], [])
    qc = FakeQc()
    result = run(tmp_path, generate=gen, qc=qc)
    assert result.status == "refused" and result.passed_count == 0
    assert [c["n"] for c in gen.calls] == [3, 3]
    assert qc.calls == []
    assert files_in(tmp_path) == []
    assert result.generation_usage["prompt_tokens"] == 20  # refused calls still report usage


def test_transport_failure_is_failed_and_not_retried(tmp_path):
    gen = FakeGenerate(OpenRouterError("HTTP 503 after retries"))
    result = run(tmp_path, generate=gen, qc=FakeQc())
    assert result.status == "failed"
    assert "503" in result.error
    assert len(gen.calls) == 1  # the client already retried; no second round
    assert result.generation_usage == {"prompt_tokens": 0, "completion_tokens": 0, "cost": None}


def test_programmer_errors_raise(tmp_path):
    gen = FakeGenerate(default=logo_bytes)
    with pytest.raises(ValueError):
        run(tmp_path, "banner", generate=gen, qc=FakeQc())
    with pytest.raises(ValueError):
        run(tmp_path, generate=gen, qc=FakeQc(), n=0)
    with pytest.raises(ValueError):
        run(tmp_path, generate=gen, qc=FakeQc(), id_prefix="r1/../x")


# --- post-processing / safety rejections ---------------------------------------


def test_logo_without_removable_background_is_rejected_then_regenerated(tmp_path):
    full_bleed = _png(Image.new("RGB", (256, 256), (30, 60, 90)))  # nothing to remove
    gen = FakeGenerate([full_bleed, full_bleed, full_bleed], default=logo_bytes)
    result = run(tmp_path, generate=gen, qc=FakeQc())
    assert result.passed_count == 3
    assert [c.attempt for c in result.candidates] == [2, 2, 2]
    assert all(r["stage"] == "postprocess" for r in result.rejected)


def test_tiny_or_off_centre_logo_mark_is_rejected(tmp_path):
    img = Image.new("RGB", (256, 256), (255, 255, 255))
    ImageDraw.Draw(img).ellipse((0, 0, 60, 60), fill=(200, 30, 60))  # top-left corner
    gen = FakeGenerate(default=[_png(img)])
    result = run(tmp_path, generate=gen, qc=FakeQc(), n=1)
    assert result.status == "failed" and result.passed_count == 0
    assert "off-centre" in result.rejected[0]["reason"]


def test_photo_too_small_is_rejected(tmp_path):
    gen = FakeGenerate(default=lambda: photo_bytes(120, 60))  # shorter side below min, too small for 2x
    result = run(tmp_path, "section", generate=gen, qc=FakeQc(), n=1)
    assert result.status == "failed"
    assert [r["stage"] for r in result.rejected] == ["postprocess", "postprocess"]


def test_non_image_bytes_are_rejected(tmp_path):
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    gen = FakeGenerate(default=[svg])
    result = run(tmp_path, generate=gen, qc=FakeQc(), n=1)
    assert result.status == "failed" and files_in(tmp_path) == []


def test_byte_cap_rejects_raw_image(tmp_path):
    data = logo_bytes()
    gen = FakeGenerate(default=[data])
    result = run(tmp_path, generate=gen, qc=FakeQc(), n=1, max_bytes=len(data) - 1)
    assert result.status == "failed"
    assert "larger than" in result.rejected[0]["reason"]


def test_pixel_cap_rejects_before_decoding(tmp_path, monkeypatch):
    monkeypatch.setattr(brand_assets_service, "MAX_PIXELS", 1000)
    gen = FakeGenerate(default=[logo_bytes()])
    result = run(tmp_path, generate=gen, qc=FakeQc(), n=1)
    assert result.status == "failed"
    assert "dimensions are too large" in result.rejected[0]["reason"]


def test_metadata_is_not_carried_into_the_file(tmp_path):
    img = Image.open(BytesIO(logo_bytes()))
    buf = BytesIO()
    from PIL import PngImagePlugin

    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "secret-gps-ish")
    img.save(buf, "PNG", pnginfo=info)
    gen = FakeGenerate(default=[buf.getvalue()])
    result = run(tmp_path, generate=gen, qc=FakeQc(), n=1)
    assert b"secret-gps-ish" not in (tmp_path / result.candidates[0].path).read_bytes()


# --- ids and paths ----------------------------------------------------------------


def test_ids_unique_across_roles_and_runs(tmp_path):
    ids = []
    for run_no in (1, 2):
        for role, data in (("logo", logo_bytes), ("section", photo_bytes)):
            result = run(tmp_path, role, generate=FakeGenerate(default=data), qc=FakeQc(),
                         rel_dir=f"brand_candidates/pro/{run_no}", id_prefix=f"r{run_no}")
            ids += [c.id for c in result.candidates]
    assert len(ids) == 12 and len(set(ids)) == 12
    assert all(valid_candidate_id(i) for i in ids)
    assert all(i.startswith(("r1-logo-", "r1-section-", "r2-logo-", "r2-section-")) for i in ids)


@pytest.mark.parametrize("bad", ["../brand_candidates/pro/1", "/abs/dir", "brand_candidates\\pro\\1",
                                 "brand_candidates/pro/../../x", "", "C:/x", "brand candidates/1"])
def test_rel_dir_must_stay_inside_project(tmp_path, bad):
    with pytest.raises(ValueError):
        run(tmp_path / "project", generate=FakeGenerate(default=logo_bytes), qc=FakeQc(), rel_dir=bad)


def test_paths_are_relative_and_contained(tmp_path):
    result = run(tmp_path, generate=FakeGenerate(default=logo_bytes), qc=FakeQc())
    base = (tmp_path / REL).resolve()
    for c in result.candidates:
        assert not Path(c.path).is_absolute()
        assert (tmp_path / c.path).resolve().parent == base


# --- usage, sections, chunking ----------------------------------------------------


def test_generation_and_qc_usage_are_split(tmp_path):
    gen = FakeGenerate(default=logo_bytes)
    result = run(tmp_path, generate=gen, qc=FakeQc(True, False, True))
    assert result.generation_calls == 2 and result.qc_calls == 4
    assert result.generation_usage == {"prompt_tokens": 20, "completion_tokens": 200, "cost": pytest.approx(0.08)}
    assert result.qc_usage == {"prompt_tokens": 200, "completion_tokens": 20, "cost": pytest.approx(0.004)}


def test_sections_one_call_per_subject_and_subject_reaches_qc(tmp_path):
    gen = FakeGenerate(default=lambda: photo_bytes(400, 300))
    qc = FakeQc()
    result = run(tmp_path, "section", generate=gen, qc=qc, subjects=["Boiler repair", "Drain cleaning"])
    assert result.passed_count == 3
    assert [c["n"] for c in gen.calls] == [2, 1]  # subjects cycle: slots 0 and 2 share a prompt
    assert all(c["aspect_ratio"] == "4:3" for c in gen.calls)
    assert [c["subject"] for c in qc.calls] == ["Boiler repair", "Boiler repair", "Drain cleaning"]
    assert [c.subject for c in result.candidates] == ["Boiler repair", "Drain cleaning", "Boiler repair"]


def test_n_above_concurrency_cap_is_chunked(tmp_path):
    gen = FakeGenerate(default=photo_bytes)
    result = run(tmp_path, "section", generate=gen, qc=FakeQc(), n=5, subjects=["Boiler repair"])
    assert result.passed_count == 5
    assert [c["n"] for c in gen.calls] == [4, 1]


# --- local font resolver (render_logo_full) ---------------------------------------


def _touch(folder: Path, *names: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"not really a font")


def test_resolve_font_file_prefers_bold_and_matches_family_exactly(tmp_path):
    _touch(tmp_path, "InterTight-Regular.ttf", "InterTight-Bold.ttf", "InterTight-BoldItalic.ttf",
           "Inter-Regular.ttf", "README.md", "InterTight-OFL.txt")
    assert ip.resolve_font_file("Inter Tight", tmp_path).name == "InterTight-Bold.ttf"
    assert ip.resolve_font_file("inter", tmp_path).name == "Inter-Regular.ttf"
    assert ip.resolve_font_file("Manrope", tmp_path) is None
    assert ip.resolve_font_file("", tmp_path) is None
    assert ip.resolve_font_file("Inter", tmp_path / "missing") is None


def test_resolve_font_file_variable_and_italic_fallback(tmp_path):
    _touch(tmp_path, "Sora[wght].ttf", "Fraunces-Italic.otf")
    assert ip.resolve_font_file("Sora", tmp_path).name == "Sora[wght].ttf"
    assert ip.resolve_font_file("Fraunces", tmp_path).name == "Fraunces-Italic.otf"


def test_resolve_font_file_never_builds_a_path_from_the_name(tmp_path):
    _touch(tmp_path / "fonts", "Inter-Bold.ttf")
    _touch(tmp_path, "evil-Bold.ttf")
    assert ip.resolve_font_file("../evil", tmp_path / "fonts") is None


def test_render_logo_full_with_unreadable_font_file_falls_back(tmp_path):
    _touch(tmp_path, "InterTight-Bold.ttf")
    mark = ip.remove_flat_background(Image.open(BytesIO(logo_bytes())))
    out = ip.render_logo_full(mark, "Harbour", ip.resolve_font_file("Inter Tight", tmp_path))
    assert out.mode == "RGBA" and out.height == 256 and out.width > 256


def test_repo_fonts_folder_exists_with_readme():
    assert (ip.FONTS_DIR / "README.md").is_file()
