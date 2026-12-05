# Deploy

The commands below assume a Debian/Ubuntu host and a dedicated `xsl` user.
Replace all example paths/domains. Never commit real credentials.

## 1. Build the node and helper binaries

Build the official Scruple node from the pinned tag (or use a release), then
build the pool helper from the same source with the pool patches:

```bash
git clone --depth 1 --branch v0.0.2 https://github.com/scruple-money/scruple.git
cd scruple
git apply /path/to/miner/patches/0001-pool-share-target.patch
git apply /path/to/miner/patches/0002-xsl-verify.patch
cargo build --release --bin scruple --bin xsl-verify
sudo install -m 0755 target/release/scruple /usr/local/bin/scruple
sudo install -m 0755 target/release/xsl-verify /usr/local/bin/xsl-verify
```

`xsl-verify` is only needed by the pool server; miners need `scruple`.

## 2. Create the service user and directories

```bash
sudo useradd --system --home /opt/xsl-pool --shell /usr/sbin/nologin xsl
sudo mkdir -p /opt/xsl-pool/{node-data,pool}
sudo chown -R xsl:xsl /opt/xsl-pool
```

## 3. Run the node

Start `scruple` under systemd as `xsl`, with:

- data dir `/opt/xsl-pool/node-data`
- RPC bound to `127.0.0.1:18332`
- P2P port as required
- a node cookie at `/opt/xsl-pool/node-data/.cookie`

Wait for sync. Do not expose the RPC port.

## 4. Create the pool wallet

Create a wallet owned by `xsl`, for example:

```bash
sudo -u xsl scruple wallet create --out /opt/xsl-pool/pool-wallet.json
```

Write the passphrase to `/opt/xsl-pool/.walletpass` (mode 600, owner `xsl`).
Copy the wallet address into `XSL_POOL_ADDRESS`. Back up the wallet and
passphrase offline; losing either loses pool funds.

## 5. Configure the pool

```bash
sudo cp pool/config.example.env /etc/xsl-pool.env
sudo chmod 600 /etc/xsl-pool.env
sudo editor /etc/xsl-pool.env
```

Set `XSL_POOL_ADDRESS`, paths, `XSL_LISTEN_HOST=127.0.0.1`, and the miner
package paths if you want the download endpoints.

Run:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now xsl-pool.service
```

Use `pool/systemd/xsl-pool.service.example` as a starting point.

## 6. Put nginx in front

Use `pool/nginx/xsl-pool.conf.example`; set your domain and TLS certificate.
Only expose 80/443. Proxy the exact `/api/xsl/*`, `/xsl/miner` and
`/xsl/miner-windows` locations to `127.0.0.1:8080`.

## 7. Deploy the frontend

Copy `site/` to `/var/www/argonpool` (or your web root) and keep the absolute
asset paths used by the pages. The pages call:

- `/api/xsl/stats`
- `/api/xsl/miner?address=...`
- `/api/xsl/history?hours=24`
- `/xsl/miner`, `/xsl/miner-windows`

## 8. Build miner packages (optional)

- Linux: `miner/build-linux.sh`
- Windows: `miner/build-windows.sh` (requires mingw-w64 and the Windows Rust target)

Place the outputs at the paths in `XSL_MINER_TAR` / `XSL_MINER_WIN_ZIP`.

## 9. Verify

```bash
curl -fsS http://127.0.0.1:8080/health
curl -fsS http://127.0.0.1:8080/api/stats | jq '.hashrate_hs, .blocks_total'
curl -fsS 'http://127.0.0.1:8080/api/history?hours=24' | jq '.points | length'
curl -fsS 'http://127.0.0.1:8080/api/miner?address=<ADDRESS>' | jq '.found'
```

Then check the public pages and the language switch.

## Security

- Keep the wallet passphrase and node cookie off the web root.
- Run the pool as an unprivileged user.
- Bind the pool to localhost; terminate TLS at nginx.
- Back up the wallet, passphrase and database.
- Review `SECURITY.md`.
