"""SVG logo engine foundations (Phase 2, M10, T10.3). Library only: no AI,
no network, no DB, no routes.

- sanitize: defusedxml parse + element/attribute allow-list (FR-P2-63).
- audit: production checks on a sanitised symbol (score + findings).
- render: SVG -> PNG via resvg-py, re-encoded by image_postprocess.
- lockup: symbol + exact brand name as vector paths (fontTools), light and
  dark; black / white / mono symbol variants.
- icons: favicon.ico, apple-touch / PWA icons, site.webmanifest, head snippet.

svglib, audit, lockup.symbol_variants and icons are adapted from the
MIT-licensed "logo-design-skill" by kaankiziltug
(github.com/kaankiziltug/logo-design-skill, skills/logo-design/scripts/:
svglib.py, svg_audit.py, export_variants.py); see LICENSE-logo-design-skill
in this folder. The skill's reference logo library is not included (FR-P2-65).
"""
