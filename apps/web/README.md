# themisQL web app

Next.js + TypeScript + Tailwind frontend for themisQL (M7). Provides a chat-style
question input, live pipeline timeline (SSE transitions), provenance drawer with
validated SQL, metric bindings, explain summary, and a one-click "Replay
Without LLM" button.

## Run locally

```bash
# From repo root
docker compose up --build -d   # starts target-db, app-db, seed, api
npm --prefix apps/web install  # install deps (once)
npm --prefix apps/web run dev  # starts Next.js on http://localhost:3000
```

The frontend expects the API at `http://localhost:8000` (configurable via
`NEXT_PUBLIC_API_BASE_URL`). CORS is pre-configured for `http://localhost:3000`
in the API.

## Dark mode

The app uses a **dark-first** theme with a **zero-flash hydration** strategy:

- On first load (no saved preference), the default theme is **dark** (`#090d16` background).
- An inline script in `<head>` reads `localStorage.getItem('theme')` **before first paint** and applies either `data-theme="dark"` or `data-theme="light"` to `<html>`.
- The theme preference is persisted to `localStorage` and survives page reloads.
- A **Dark / Light** toggle button in the header (next to the API endpoint badge) lets users switch modes instantly.

### Color palette

| Role | Dark | Light |
|------|------|-------|
| Background | `#090d16` | `#f8fafc` |
| Elevated surface | `#111827` | `#ffffff` |
| Muted surface | `#1f2937` | `#f1f5f9` |
| Border | `#374151` | `#e2e8f0` |
| Primary text | `#f3f4f6` | `#0f172a` |
| Muted text | `#9ca3af` | `#64748b` |
| Primary (indigo) | `#818cf8` | `#4f46e5` |
| Success | `#34d399` | `#059669` |
| Warning | `#fbbf24` | `#d97706` |
| Danger | `#f87171` | `#dc2626` |
| Code background | `#0b0f1a` | `#0f172a` |

All components use CSS variables (`var(--bg)`, `var(--text)`, etc.) so the theme switch is instantaneous without any flash.