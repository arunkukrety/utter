# Utter website

The landing page, built with Next.js and exported as a static site.

```bash
npm install
npm run dev      # http://localhost:3000
npm run build    # writes the static site to out/
```

`app/Landing.tsx` is generated from the design canvas (`Landing.dc.html`), so styles are inline,
exactly as designed. Images and the two background videos live in `public/media/`.

## Deploy on Cloudflare

Either way, set the project's root directory to `website`.

**Workers (recommended):** in the Cloudflare dashboard, create a Worker from this GitHub repo.

- Build command: `npm run build`
- Deploy command: `npx wrangler deploy` (uses `wrangler.jsonc`, which serves `out/`)

**Pages:** create a Pages project from this repo.

- Build command: `npm run build`
- Build output directory: `out`

Every push to `main` then rebuilds and deploys the site.

## Still to fill in

- Pricing: daily minutes for each plan (`[X] minutes a day`) and whether Pro includes meetings (`[CHECK]`).
- Download links for macOS, Windows and the Android beta (`[LINK]`).
- Privacy: the line about what the server keeps (`[UPDATE IF SAVING IS TURNED OFF]`).
