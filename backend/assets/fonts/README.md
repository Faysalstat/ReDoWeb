# Local fonts for the logo lockup

`image_postprocess.render_logo_full` draws the site name next to the logo mark
for a new site's ZIP (`brand/logo-full.png`). It uses the blueprint's heading
font when a matching font file is in this folder, and Pillow's plain built-in
font otherwise. The app never downloads fonts.

## Adding fonts

Drop `.ttf` or `.otf` files here. `image_postprocess.resolve_font_file` matches
a file to a family name by ignoring case, spaces and punctuation in the part of
the filename before the first `-`, and prefers bold weights. For example, for
the family `Inter Tight`, any of these match:

- `InterTight-Bold.ttf` (preferred)
- `InterTight-SemiBold.ttf`
- `InterTight[wght].ttf` (variable font)
- `InterTight-Regular.ttf`

Italic files are only used when nothing else matches.

## Which fonts

Use fonts under the SIL Open Font License (OFL), which allows bundling. The
heading fonts the pipeline can pick are listed in `app/ai/font_library.py`.
Useful ones to add first, all OFL and on Google Fonts (download the static
TTFs by hand from fonts.google.com or github.com/google/fonts):

| Family | File to add |
|---|---|
| Inter Tight (default heading font) | `InterTight-Bold.ttf` |
| Inter | `Inter-Bold.ttf` |
| Manrope | `Manrope-Bold.ttf` |
| Plus Jakarta Sans | `PlusJakartaSans-Bold.ttf` |
| Outfit | `Outfit-Bold.ttf` |
| Sora | `Sora-Bold.ttf` |
| Space Grotesk | `SpaceGrotesk-Bold.ttf` |
| Playfair Display | `PlayfairDisplay-Bold.ttf` |
| Fraunces | `Fraunces-Bold.ttf` |
| DM Serif Display | `DMSerifDisplay-Regular.ttf` |

Keep each font's `OFL.txt` next to it (for example `InterTight-OFL.txt`); the
licence asks for it to travel with the font files.

The Docker image copies this folder (`COPY assets ./assets` in
`backend/Dockerfile`), so fonts added here also work in deployment.
