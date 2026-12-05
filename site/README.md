# XSL pool frontend

Static HTML/CSS/JS for the Argonpool XSL pages.

## Pages

- `/xsl/` — data page: network hashrate, block reward, Scruple intro, miner download
- `/xsl/pool.html` — pool page: pool hashrate, miners, blocks, lookup, payouts
- `/xsl/en/` and `/xsl/en/pool.html` — English versions

The rail links to NEB on the live Argonpool deployment; NEB itself is not part
of this repository.

## Assets

Put this directory at the web root (for example `/var/www/argonpool`) and keep
the absolute asset paths:

- `skin-b.css`, `glass.css`, `rail-mini.css`, `rail-mini.js`
- `liquid.js` (nav pill)
- `xsl3.js` (stats, lookup, countdown)
- `xsl-chart.js` (SVG hashrate chart)

The pages expect the pool API at `/api/xsl/stats`, `/api/xsl/miner`,
`/api/xsl/history` and the miner downloads at `/xsl/miner`,
`/xsl/miner-windows`. See `pool/nginx/xsl-pool.conf.example`.

The miner commands use `https://pool.argonpool.com:80` because that host's
provider filters 443/8443; change the port if your TLS listener differs.

## Customize

- Replace `argonpool.com` links and the X handle in the pages if you fork.
- Replace the pool's public address/paths in `pool/config.example.env`, not in
  the frontend.
- Keep the Chinese/English pair in sync when editing; the top-right `中文 | EN`
  switch uses separate URLs.

No build step and no JavaScript framework are required.
