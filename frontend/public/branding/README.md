# StayHub Branding & Logo Assets

This directory holds replaceable brand assets served from `/branding/` in the frontend.

## Current Assets (Temporary Placeholders)
- `logo-placeholder.svg` — Temporary placeholder mark rendered by `frontend/src/components/BrandLogo.jsx`.
- `favicon.svg` — Temporary browser tab favicon referenced in `frontend/index.html`.

## How to Replace With Final Logo Assets
When final reference photographs / brand assets are ready:
1. Drop your final logo files into this directory:
   - `logo-light.svg` (or `.png`) — For light backgrounds (topbar)
   - `logo-dark.svg` (or `.png`) — For dark backgrounds (optional hero/footer)
   - `favicon.svg` (or `favicon.png` / `favicon.ico`)
2. Update `LOGO_SRC` in `frontend/src/components/BrandLogo.jsx` (and `<link rel="icon" ...>` in `frontend/index.html` if switching file extension).
