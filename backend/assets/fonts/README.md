# Local fonts for the logo lockup

Two engines draw the brand name next to the logo mark:

- the **image** engine: `image_postprocess.render_logo_full` (Pillow) draws the
  name into a PNG (`brand/logo-full.png` in a new site's ZIP);
- the **SVG** engine: `app/ai/logo_svg/lockup.py` turns every character of the
  name into vector `<path>` outlines with fontTools (no `<text>`), so the
  spelling is exact and the SVG looks the same on every machine.

Both use the blueprint's heading font when a matching file is in this folder.
The app never downloads fonts at runtime.

## What is bundled

All files come unmodified from the official Google Fonts repository
(`https://github.com/google/fonts`, folder `ofl/<family>/`), downloaded once on
2026-11-30, except the two `-Bold.ttf` files marked "instance" below.

| File | Source | Notes |
|---|---|---|
| `Inter[opsz,wght].ttf` | `ofl/inter/` | variable font (default weight 400) |
| `Inter-Bold.ttf` | instance | static weight-700 instance of the file above, made with `fontTools.varLib.instancer` |
| `Poppins-Regular.ttf`, `Poppins-Bold.ttf` | `ofl/poppins/` | static fonts |
| `PlayfairDisplay[wght].ttf` | `ofl/playfairdisplay/` | variable font (default weight 400), kept unmodified because its licence reserves the font name "Playfair Display" |
| `Montserrat[wght].ttf` | `ofl/montserrat/` | variable font (default weight **100**, thin) |
| `Montserrat-Bold.ttf` | instance | static weight-700 instance of the file above (so Pillow doesn't draw the thin default) |

The two instances are Modified Versions under the OFL. Neither Inter nor
Montserrat declares a Reserved Font Name, so they keep their names.

## Licence

Every family is under the SIL Open Font License 1.1, which allows bundling
and embedding. Each family's licence sits next to its fonts and must travel
with them: `Inter-OFL.txt`, `Poppins-OFL.txt`, `PlayfairDisplay-OFL.txt`,
`Montserrat-OFL.txt`. Converting glyphs to paths inside a logo is ordinary use
of the font.

## How matching works

`image_postprocess.resolve_font_file` matches a file to a family name by
ignoring case, spaces and punctuation in the part of the filename before the
first `-` (anything in `[...]` is ignored), and prefers bold weights. For
example, for the family `Inter Tight`, any of these match:

- `InterTight-Bold.ttf` (preferred)
- `InterTight-SemiBold.ttf`
- `InterTight[wght].ttf` (variable font)
- `InterTight-Regular.ttf`

Italic files are only used when nothing else matches.

- **SVG engine:** a heading font with no file here falls back to **Inter**.
  A character the heading font lacks is also taken from Inter; a character
  neither has makes the lockup fail with `LockupError` (it is never dropped
  silently). A variable font is drawn at weight 700 when it has a `wght` axis.
- **Image engine:** unchanged. With no matching file it uses Pillow's bundled
  default font. Pillow draws a variable font at its default weight, which is
  why the bold instances above exist.

## Adding fonts

Drop `.ttf` or `.otf` files here (OFL only, with the family's `OFL.txt` saved
as `<Family>-OFL.txt`). The heading fonts the pipeline can pick are listed in
`app/ai/font_library.py`. Useful next ones, all OFL on Google Fonts: Inter
Tight (the default heading font), Manrope, Plus Jakarta Sans, Outfit, Sora,
Space Grotesk, Fraunces, DM Serif Display.

The Docker image copies this folder (`COPY assets ./assets` in
`backend/Dockerfile`), so fonts added here also work in deployment.

## Logo trial

`scripts/logo_trial.py` runs the SVG engine on the 10 made-up briefs in
`scripts/fixtures/image_trial_briefs.json` to compare logo models. From
`backend/`:

```
python -m scripts.logo_trial --models openai/gpt-4o-mini,other/model   # dry run: plan + sample prompts, no calls
python -m scripts.logo_trial --briefs bakery,plumber --n 1 --run         # real run: costs money
```

Without `--run` nothing is called and nothing is written. With `--run` the
report lands in `storage_data/logo_trial/<run-id>/report.html` (plus
`results.csv`/`.json`). The trial picks a bundled font per style card
(Inter, Montserrat, Playfair Display, Poppins) so the lockups show them.
