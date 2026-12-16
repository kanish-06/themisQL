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
