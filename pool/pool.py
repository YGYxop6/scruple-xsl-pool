#!/usr/bin/env python3
"""Scruple (XSL) PPLNS pool server.

- Speaks the same JSON-RPC shape as a Scruple node on 0.0.0.0:8080, so the
  patched `scruple` miner can point `--rpc` at this process.
- Serves `get_block_template` with the pool's payout address and an extra
  `share_target_hex` (256x easier than consensus).
- Verifies every submitted block with RandomX via the `xsl-verify` helper,
  forwards consensus-valid blocks to the local node, records shares, and
  credits PPLNS rewards when a block is found.
- Pays miners once per hour from the pool wallet using the Scruple CLI.

This is intentionally a single-file service with SQLite; it is sized for a
few hundred miners on a 4 vCPU / 4 GB host.
"""

import json
import logging
import os
import re
import secrets
import select
import shutil
import sqlite3
import html
import subprocess
import ssl
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.environ.get("XSL_POOL_HOME", "/opt/xsl-pool")
DATA_DIR = os.environ.get("XSL_NODE_DATA_DIR", "/root/scruple/data")
DB_PATH = os.environ.get("XSL_POOL_DB", f"{BASE}/pool/pool.db")
WALLET = os.environ.get("XSL_POOL_WALLET", f"{BASE}/pool-wallet.json")
WALLET_PASS_FILE = os.environ.get("XSL_POOL_WALLET_PASS_FILE", f"{BASE}/.walletpass")
COOKIE_PATH = os.environ.get("XSL_NODE_COOKIE", f"{DATA_DIR}/.cookie")
BIN = os.environ.get("XSL_NODE_BIN", "/usr/local/bin/scruple")
VERIFY = os.environ.get("XSL_VERIFY_BIN", "/usr/local/bin/xsl-verify")
MINER_TAR = os.environ.get("XSL_MINER_TAR", f"{BASE}/pool/scruple-pool-miner-linux-x86_64.tar.gz")
MINER_WIN_ZIP = os.environ.get("XSL_MINER_WIN_ZIP", f"{BASE}/pool/scruple-pool-miner-windows-x86_64.zip")

NODE_RPC = os.environ.get("XSL_NODE_RPC", "http://127.0.0.1:18332")
POOL_ADDRESS = os.environ.get("XSL_POOL_ADDRESS", "").strip()
PUBLIC_HOST = os.environ.get("XSL_PUBLIC_HOST", "pool.example.com").strip()
TLS_CERT = os.environ.get("XSL_TLS_CERT", "").strip()
TLS_KEY = os.environ.get("XSL_TLS_KEY", "").strip()
TLS_PORT = int(os.environ.get("XSL_TLS_PORT", "0") or "0")
ADMIN_TOKEN = os.environ.get("XSL_ADMIN_TOKEN", "").strip()
TRUSTED_PROXIES = {
    p.strip() for p in os.environ.get("XSL_TRUSTED_PROXIES", "127.0.0.1,::1").split(",") if p.strip()
}
LEGACY_ADDR_RE = re.compile(r"^xsl[12]:[0-9a-fA-F]{64}\Z")
BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
BECH32M_CONST = 0x2BC830A3


def _convert_bits(data, from_bits=5, to_bits=8, pad=False):
    acc = 0
    bits = 0
    maxv = (1 << to_bits) - 1
    out = bytearray()
    for value in data:
        if value >> from_bits:
            return None
        acc = (acc << from_bits) | value
        bits += from_bits
        while bits >= to_bits:
            bits -= to_bits
            out.append((acc >> bits) & maxv)
    if pad:
        if bits:
            out.append((acc << (to_bits - bits)) & maxv)
    elif bits >= from_bits or ((acc << (to_bits - bits)) & maxv) != 0:
        return None
    return bytes(out)



def _bech32_polymod(values):
    chk = 1
    generator = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    for value in values:
        top = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ value
        for i in range(5):
            if (top >> i) & 1:
                chk ^= generator[i]
    return chk


def _bech32_hrp_expand(hrp):
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def _valid_bech32m(addr):
    if not isinstance(addr, str) or not addr:
        return False
    if addr != addr.lower() and addr != addr.upper():
        return False
    low = addr.lower()
    if any(ord(c) < 33 or ord(c) > 126 for c in low):
        return False
    sep = low.rfind("1")
    if sep <= 0 or sep + 7 > len(low):
        return False
    hrp = low[:sep]
    if hrp != "xsl":
        return False
    try:
        values = [BECH32_CHARSET.index(c) for c in low[sep + 1:]]
    except ValueError:
        return False
    if _bech32_polymod(_bech32_hrp_expand(hrp) + values) != BECH32M_CONST:
        return False
    payload = values[:-6]
    if not payload:
        return False
    version = payload[0]
    if version not in (1, 2):
        return False
    decoded = _convert_bits(payload[1:], 5, 8, False)
    return decoded is not None and len(decoded) == 32


def valid_addr(a):
    if not isinstance(a, str):
        return False
    if LEGACY_ADDR_RE.fullmatch(a) is not None:
        return True
    return _valid_bech32m(a)
FEE_PERCENT = 1.0
SHARE_MULTIPLIER = 256
PPLNS_WINDOW_SECS = 2 * 3600
# How long a miner stays listed in the table after their last share.
MINER_LIST_WINDOW_SECS = 6 * 3600
ONLINE_WINDOW_SECS = 30 * 60          # "online" = submitted at least one share in this window
MINER_TABLE_LIMIT = 200               # rows returned for the miner table (client paginates)
RECENT_BLOCKS_LIMIT = 120             # rows returned for the block table (client paginates)
PAYOUT_INTERVAL_SECS = 3600
PAYOUT_NEXT_TS = 0.0
MIN_PAYOUT_GRAINS = 1_000_000          # 0.01 XSL
PAYOUT_FEE_RESERVE_GRAINS = 200_000    # 0.002 XSL
MAX_PAYOUT_ADDRESSES = int(os.environ.get("XSL_PAYOUT_MAX_ADDRESSES", "100"))
PAYOUT_CONFIRM_BLOCKS = int(os.environ.get("XSL_PAYOUT_CONFIRM_BLOCKS", "6"))
BLOCK_REWARD_GRAINS = 100_000_000      # 1 XSL
LISTEN = (os.environ.get("XSL_LISTEN_HOST", "0.0.0.0"), int(os.environ.get("XSL_LISTEN_PORT", "8080")))
DL_LAST = {}
DL_LOCK = threading.Lock()
DL_COOLDOWN_SECS = 20
STATS_MEMO = {"t": 0.0, "body": None}


def dl_ok(ip):
    now = time.time()
    with DL_LOCK:
        last = DL_LAST.get(ip, 0.0)
        if now - last < DL_COOLDOWN_SECS:
            return False
        DL_LAST[ip] = now
        if len(DL_LAST) > 4096:
            cutoff = now - 600
            for k in [k for k, v in DL_LAST.items() if v < cutoff]:
                DL_LAST.pop(k, None)
        return True

os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(f"{BASE}/pool/pool.log"), logging.StreamHandler()],
)
log = logging.getLogger("xslpool")

DB_LOCK = threading.Lock()


def db():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db():
    with DB_LOCK, db() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS shares(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                ts INTEGER NOT NULL,
                height INTEGER,
                work REAL NOT NULL,
                hash TEXT UNIQUE,
                block INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_shares_ts ON shares(ts);
            CREATE INDEX IF NOT EXISTS idx_shares_addr ON shares(address);
            CREATE TABLE IF NOT EXISTS miners(
                address TEXT PRIMARY KEY,
                first_seen INTEGER NOT NULL,
                last_seen INTEGER NOT NULL,
                shares INTEGER NOT NULL DEFAULT 0,
                work REAL NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_miners_last_seen ON miners(last_seen);
            CREATE TABLE IF NOT EXISTS blocks(
                height INTEGER PRIMARY KEY,
                hash TEXT NOT NULL,
                block_id TEXT,
                finder TEXT,
                ts INTEGER NOT NULL,
                reward INTEGER NOT NULL,
                credited INTEGER NOT NULL,
                orphan INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS balances(
                address TEXT PRIMARY KEY,
                grains INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS credits(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                grains INTEGER NOT NULL,
                block_height INTEGER NOT NULL,
                mature_height INTEGER NOT NULL,
                ts INTEGER NOT NULL,
                paid INTEGER NOT NULL DEFAULT 0,
                payout_run_id INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_credits_mature ON credits(paid, mature_height);
            CREATE TABLE IF NOT EXISTS payout_runs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                status TEXT NOT NULL,
                address_count INTEGER NOT NULL,
                total_grains INTEGER NOT NULL,
                txid TEXT,
                broadcast_height INTEGER,
                confirmed_height INTEGER,
                error TEXT
            );
            CREATE TABLE IF NOT EXISTS payouts(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                address TEXT NOT NULL,
                grains INTEGER NOT NULL,
                txid TEXT,
                ts INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meta(
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS pending_credits(
                height INTEGER PRIMARY KEY,
                hash TEXT,
                finder TEXT,
                block_id TEXT,
                block_ts INTEGER,
                error TEXT,
                ts INTEGER
            );
            CREATE TABLE IF NOT EXISTS hashrate_history(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                network_hashrate REAL NOT NULL DEFAULT 0,
                pool_hashrate REAL NOT NULL DEFAULT 0,
                height INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_hashrate_history_ts ON hashrate_history(ts);
            """
        )
        for table, col in (("shares", "ip"), ("miners", "last_ip"), ("credits", "payout_run_id"), ("blocks", "block_id"), ("blocks", "orphan")):
            cols = [row[1] for row in c.execute(f"PRAGMA table_info({table})").fetchall()]
            if col not in cols:
                c.execute(
                    f"ALTER TABLE {table} ADD COLUMN {col} TEXT"
                    if col in ("ip", "last_ip", "block_id")
                    else f"ALTER TABLE {table} ADD COLUMN {col} INTEGER"
                )


def get_meta(key, default=None):
    with DB_LOCK, db() as c:
        row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(key, value):
    with DB_LOCK, db() as c:
        c.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )


# ---------------------------------------------------------------------------
# Node RPC
# ---------------------------------------------------------------------------

def node_rpc(method, params):
    cookie = open(COOKIE_PATH).read().strip()
    body = json.dumps({"method": method, "params": params}).encode()
    req = urllib.request.Request(
        NODE_RPC,
        data=body,
        headers={"Content-Type": "application/json", "X-Scruple-Cookie": cookie},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as f:
        resp = json.loads(f.read().decode())
    if not resp.get("ok"):
        raise RuntimeError(resp.get("error") or "node rpc error")
    return resp.get("result")


# ---------------------------------------------------------------------------
# Target math
# ---------------------------------------------------------------------------

def bits_to_target(bits):
    exp = bits >> 24
    mant = bits & 0x007FFFFF
    if exp <= 3:
        return mant >> (8 * (3 - exp))
    return mant << (8 * (exp - 3))


def target_to_hex(t):
    return f"{t:064x}"


def share_target_for(bits):
    return min((1 << 256) - 1, bits_to_target(bits) * SHARE_MULTIPLIER)


def work_for_target(t):
    return float((1 << 256) / t) if t else 0.0


# ---------------------------------------------------------------------------
# RandomX verifier (persistent helper process)
# ---------------------------------------------------------------------------

class Verifier:
    def __init__(self, path):
        self.path = path
        self.proc = None
        self.lock = threading.Lock()

    def _start(self):
        self.proc = subprocess.Popen(
            [self.path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )

    def verify(self, block_hex, seed_hex, height=None):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            req = json.dumps({"block_hex": block_hex, "seed_hex": seed_hex, "height": height})
            try:
                self.proc.stdin.write(req + "\n")
                self.proc.stdin.flush()
                ready, _, _ = select.select([self.proc.stdout], [], [], 10)
                if not ready:
                    self.proc.kill()
                    self.proc = None
                    raise RuntimeError("verifier timed out")
                line = self.proc.stdout.readline()
            except Exception as e:
                if self.proc is not None:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
                self.proc = None
                if isinstance(e, RuntimeError):
                    raise
                line = ""
            if not line:
                self.proc = None
                raise RuntimeError("verifier died")
            out = json.loads(line)
            if not out.get("ok"):
                raise RuntimeError(out.get("error") or "verify failed")
            return out


VERIFIER = Verifier(VERIFY)
TEMPLATES = {}
TEMPLATES_LOCK = threading.Lock()


def cache_template(tpl):
    prev = tpl.get("prev_hash")
    if prev:
        with TEMPLATES_LOCK:
            TEMPLATES[prev] = {
                "height": tpl.get("height"),
                "seed": tpl.get("seed_hash"),
                "target_bits": tpl.get("target_bits_u32"),
                "ts": time.time(),
            }
            if len(TEMPLATES) > 2000:
                cutoff = time.time() - 7200
                for k in [k for k, v in TEMPLATES.items() if v["ts"] < cutoff]:
                    TEMPLATES.pop(k, None)
    return tpl


def template_for_prev(prev):
    with TEMPLATES_LOCK:
        return TEMPLATES.get(prev)


# ---------------------------------------------------------------------------
# Share / block handling
# ---------------------------------------------------------------------------

def touch_miner(addr, work=0.0, is_share=False, ip=None):
    now = int(time.time())
    with DB_LOCK, db() as c:
        c.execute(
            """INSERT INTO miners(address, first_seen, last_seen, shares, work, last_ip)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(address) DO UPDATE SET
                 last_seen=excluded.last_seen,
                 shares=miners.shares+excluded.shares,
                 work=miners.work+excluded.work,
                 last_ip=COALESCE(excluded.last_ip, miners.last_ip)""",
            (addr, now, now, 1 if is_share else 0, work, ip),
        )


def record_share(addr, height, work, hash_hex, is_block=False, ip=None):
    now = int(time.time())
    with DB_LOCK, db() as c:
        cur = c.execute(
            "INSERT OR IGNORE INTO shares(address, ts, height, work, hash, block, ip) VALUES(?,?,?,?,?,?,?)",
            (addr, now, height, work, hash_hex, 1 if is_block else 0, ip),
        )
        inserted = cur.rowcount > 0
    if inserted:
        touch_miner(addr, work, True, ip)
    return inserted


def credit_block(height, block_hash, finder, block_id=None, block_ts=None):
    now = int(block_ts) if block_ts else int(time.time())
    pool_fee = int(BLOCK_REWARD_GRAINS * FEE_PERCENT / 100.0)
    distributable = BLOCK_REWARD_GRAINS - pool_fee
    with DB_LOCK, db() as c:
        if c.execute("SELECT 1 FROM blocks WHERE height=?", (height,)).fetchone():
            return False
        rows = c.execute(
            "SELECT address, SUM(work) AS w FROM shares WHERE ts>=? AND ts<=? GROUP BY address",
            (now - PPLNS_WINDOW_SECS, now),
        ).fetchall()
        total = sum(r["w"] or 0.0 for r in rows)
        credited = 0
        if total > 0:
            # Largest-remainder split so the credited grains sum to exactly
            # `distributable`; plain int() truncation loses a few grains per block.
            splits = []
            acc = 0
            for r in rows:
                exact = distributable * (r["w"] or 0.0) / total
                base = int(exact)
                splits.append([r["address"], base, exact - base])
                acc += base
            remainder = distributable - acc
            if remainder > 0:
                splits.sort(key=lambda s: s[2], reverse=True)
                for i in range(min(remainder, len(splits))):
                    splits[i][1] += 1
            for address, credit, _frac in splits:
                if credit > 0:
                    c.execute(
                        "INSERT INTO balances(address, grains) VALUES(?,?) "
                        "ON CONFLICT(address) DO UPDATE SET grains=grains+excluded.grains",
                        (address, credit),
                    )
                    c.execute(
                        "INSERT INTO credits(address, grains, block_height, mature_height, ts, paid) "
                        "VALUES(?,?,?,?,?,0)",
                        (address, credit, int(height), int(height) + 24, now),
                    )
                    credited += credit
        if credited != distributable and total > 0:
            log.warning("block %s credited %s of %s distributable grains", height, credited, distributable)
        c.execute(
            "INSERT INTO blocks(height, hash, block_id, finder, ts, reward, credited) VALUES(?,?,?,?,?,?,?)",
            (height, block_hash, block_id, finder, now, BLOCK_REWARD_GRAINS, credited),
        )
    log.info("block %s credited %s grains to %s miners (finder %s)", height, credited, len(rows) if total > 0 else 0, finder)
    return True


# ---------------------------------------------------------------------------
# Chain reconciliation: never lose a block the node accepted
# ---------------------------------------------------------------------------
RECONCILE_INTERVAL_SECS = 300
RECONCILE_SAFETY_BLOCKS = 3
RECONCILE_MAX_PER_RUN = 60

POOL_ADDR_HEX = POOL_ADDRESS.split(":", 1)[1].lower() if ":" in POOL_ADDRESS else ""


def _pool_coinbase_in(raw_hex):
    """True when the coinbase region of this raw block pays POOL_ADDRESS.

    Only the start of the block (80-byte header + first tx) is inspected: an
    ordinary tx paying the pool address later in the block must never be
    mistaken for a block this pool found.
    """
    if not raw_hex or not POOL_ADDR_HEX:
        return False
    return POOL_ADDR_HEX in raw_hex[160:160 + 2400].lower()


def queue_pending_credit(height, block_hash, finder, block_id, error):
    try:
        ts = int(time.time())
        with DB_LOCK, db() as c:
            c.execute(
                "INSERT OR REPLACE INTO pending_credits(height, hash, finder, block_id, block_ts, error, ts) "
                "VALUES(?,?,?,?,?,?,?)",
                (int(height), block_hash, finder, block_id, ts, str(error)[:300], ts),
            )
        log.warning("queued pending credit for block %s", height)
    except Exception as e:
        log.exception("failed to queue pending credit for block %s: %s", height, e)


def reconcile_pending_credits():
    with DB_LOCK, db() as c:
        rows = c.execute("SELECT height, hash, finder, block_id, block_ts FROM pending_credits").fetchall()
    for r in rows:
        h = int(r["height"])
        try:
            with DB_LOCK, db() as c:
                done = c.execute("SELECT 1 FROM blocks WHERE height=?", (h,)).fetchone()
            if not done:
                credit_block(h, r["hash"], r["finder"] or POOL_ADDRESS, r["block_id"], block_ts=r["block_ts"])
            with DB_LOCK, db() as c:
                c.execute("DELETE FROM pending_credits WHERE height=?", (h,))
            log.warning("reconciled pending credit for block %s", h)
        except Exception as e:
            log.exception("pending credit for block %s still failing: %s", h, e)


def reconcile_blocks_once():
    """Credit any pool block present on chain that is missing from the DB."""
    tip = int(node_rpc("info", {}).get("height") or 0)
    if tip <= 0:
        return 0
    last = get_meta("reconcile_height")
    if last is None:
        # First run after deploy: cover only the restart window, then set the
        # baseline so historic gaps are never credited retroactively.
        start, end = max(tip - RECONCILE_SAFETY_BLOCKS, 1), tip
        log.info("reconcile baseline initialising at height %s", tip)
    else:
        start = max(int(last) - RECONCILE_SAFETY_BLOCKS, 1)
        end = min(tip, start + RECONCILE_MAX_PER_RUN - 1)
    credited = 0
    for h in range(start, end + 1):
        try:
            blk = node_rpc("get_block", {"height": h})
        except Exception as e:
            log.warning("reconcile: get_block %s failed: %s", h, e)
            return credited
        if not blk or not _pool_coinbase_in(blk.get("raw_hex", "")):
            continue
        with DB_LOCK, db() as c:
            if c.execute("SELECT 1 FROM blocks WHERE height=?", (h,)).fetchone():
                continue
        ts = int(blk.get("timestamp") or time.time())
        try:
            if credit_block(h, blk.get("hash", ""), POOL_ADDRESS, None, block_ts=ts):
                credited += 1
                log.warning("reconcile: credited missing pool block %s found on chain", h)
        except Exception as e:
            log.exception("reconcile: credit for block %s failed: %s", h, e)
    set_meta("reconcile_height", end)
    return credited


def reconcile_thread():
    while True:
        try:
            reconcile_pending_credits()
            n = reconcile_blocks_once()
            if n:
                log.warning("reconcile credited %s block(s)", n)
        except Exception as e:
            log.exception("reconcile loop error: %s", e)
        time.sleep(RECONCILE_INTERVAL_SECS)


def migrate_credits():
    """One-time migration for databases created before per-credit maturity.

    Balances from before the credits table are conservatively assigned to the
    latest credited block, so they cannot be paid before that block matures.
    """
    now = int(time.time())
    with DB_LOCK, db() as c:
        if c.execute("SELECT COUNT(*) AS n FROM credits").fetchone()["n"] > 0:
            return
        last = c.execute("SELECT MAX(height) AS h FROM blocks WHERE credited>0").fetchone()["h"]
        if last is None:
            return
        rows = c.execute("SELECT address, grains FROM balances WHERE grains>0").fetchall()
        for r in rows:
            c.execute(
                "INSERT INTO credits(address, grains, block_height, mature_height, ts, paid) "
                "VALUES(?,?,?,?,?,0)",
                (r["address"], int(r["grains"]), int(last), int(last) + 24, now),
            )
    if rows:
        log.info("migrated %s balances to credits (mature_height=%s)", len(rows), int(last) + 24)


def handle_get_template(params, ip=None):
    miner_addr = params.get("address")
    if not isinstance(miner_addr, str) or not miner_addr:
        raise RuntimeError("missing address")
    if not valid_addr(miner_addr):
        raise RuntimeError("invalid address")
    tpl = node_rpc("get_block_template", {"address": POOL_ADDRESS})
    cache_template(tpl)
    st = share_target_for(tpl["target_bits_u32"])
    tpl["share_target_hex"] = target_to_hex(st)
    tpl["pool"] = True
    return tpl


def handle_submit_block(params, ip=None):
    block_hex = params.get("block_hex")
    miner_addr = params.get("address")
    if not isinstance(miner_addr, str) or not valid_addr(miner_addr):
        raise RuntimeError("missing or invalid address")
    if not isinstance(block_hex, str) or len(block_hex) < 170:
        raise RuntimeError("missing or short block_hex")
    if len(block_hex) > 2_200_000:
        raise RuntimeError("block_hex too large")
    prev = block_hex[2:66]
    meta = template_for_prev(prev)
    if meta is None:
        # Refresh once; the seed only changes at epoch boundaries, so the current
        # template's seed is a safe fallback for a share from the same epoch.
        tpl = node_rpc("get_block_template", {"address": POOL_ADDRESS})
        cache_template(tpl)
        meta = template_for_prev(prev) or {
            "height": tpl.get("height"),
            "seed": tpl.get("seed_hash"),
            "target_bits": tpl.get("target_bits_u32"),
        }
    height = meta.get("height")
    seed = meta.get("seed")
    expected_bits = meta.get("target_bits")
    if not seed:
        raise RuntimeError("no seed for template")
    if expected_bits is None:
        raise RuntimeError("no target bits for template")
    out = VERIFIER.verify(block_hex, seed, height)
    if int(out.get("target_bits") or -1) != int(expected_bits):
        # The verifier derives its share target from the submitted header. If
        # the header target differs from the pool template, a miner could
        # submit a fake easy-target "share" outside the pool's share target.
        raise RuntimeError("target bits mismatch")
    hash_hex = out["hash"]
    block_id = str(out.get("block_hash") or "").lower() or None
    work = work_for_target(share_target_for(int(expected_bits)))
    if out.get("network"):
        try:
            res = node_rpc("submit_block", {"block_hex": block_hex})
        except Exception as e:
            log.warning("node rejected block %s: %s", hash_hex[:16], e)
            record_share(miner_addr, height, work, hash_hex, False, ip)
            return {"block": False, "share": True, "height": height, "hash": hash_hex, "error": str(e)}
        h = res.get("height", height)
        try:
            record_share(miner_addr, h, work, hash_hex, True, ip)
            credit_block(h, hash_hex, miner_addr, block_id)
        except Exception as e:
            # The node already accepted the block: it is on chain and the
            # reward is in our wallet. Never let the credit vanish because the
            # DB was locked or the process was interrupted mid-write; queue a
            # marker the reconciler retries, and still report the block.
            log.exception("block %s accepted by node but credit failed: %s", h, e)
            queue_pending_credit(h, hash_hex, miner_addr, block_id, e)
            return {"block": True, "height": h, "hash": hash_hex, "credited": False, "error": str(e)}
        return {"block": True, "height": h, "hash": hash_hex, "became_tip": res.get("became_tip", False)}
    if out.get("share"):
        record_share(miner_addr, height, work, hash_hex, False, ip)
        return {"block": False, "share": True, "height": height, "hash": hash_hex}
    raise RuntimeError("low difficulty share")


# ---------------------------------------------------------------------------
# Payouts
# ---------------------------------------------------------------------------

def spendable_grains():
    pw = open(WALLET_PASS_FILE).read().strip()
    env = os.environ.copy()
    env["SCRUPLE_PASSPHRASE"] = pw
    p = subprocess.run(
        [BIN, "balance", "--network", "mainnet", "--data-dir", DATA_DIR,
         "--rpc", "127.0.0.1:18332", "--wallet", WALLET],
        env=env, capture_output=True, text=True, timeout=120,
    )
    m = re.search(r"\((\d+)\s+grains", p.stdout)
    if not m:
        raise RuntimeError(f"balance parse failed: {p.stdout[-200:]} {p.stderr[-200:]}")
    return int(m.group(1))


def reconcile_payout_runs():
    """A prepared run means we crashed before/around broadcast. Do not auto-retry."""
    with DB_LOCK, db() as c:
        rows = c.execute("SELECT id FROM payout_runs WHERE status='prepared'").fetchall()
        for r in rows:
            c.execute(
                "UPDATE payout_runs SET status='uncertain', error=? WHERE id=?",
                ("prepared before restart; manual reconciliation required", r["id"]),
            )
    if rows:
        log.error("payout: %s prepared run(s) marked uncertain; manual reconciliation required", len(rows))


def _finalize_run(run_id, confirmed_height):
    now = int(time.time())
    with DB_LOCK, db() as c:
        run = c.execute("SELECT * FROM payout_runs WHERE id=?", (run_id,)).fetchone()
        if not run or run["status"] != "broadcast":
            return
        rows = c.execute(
            "SELECT address, SUM(grains) AS g FROM credits "
            "WHERE payout_run_id=? AND paid=0 GROUP BY address",
            (run_id,),
        ).fetchall()
        for r in rows:
            c.execute(
                "UPDATE credits SET paid=1 WHERE payout_run_id=? AND address=? AND paid=0",
                (run_id, r["address"]),
            )
            c.execute("UPDATE balances SET grains=grains-? WHERE address=?", (r["g"], r["address"]))
            c.execute(
                "INSERT INTO payouts(address, grains, txid, ts) VALUES(?,?,?,?)",
                (r["address"], r["g"], run["txid"], now),
            )
        c.execute(
            "UPDATE payout_runs SET status='confirmed', confirmed_height=? WHERE id=?",
            (int(confirmed_height), run_id),
        )
    set_meta("last_payout", now)
    log.info("payout run %s confirmed at height %s txid=%s", run_id, confirmed_height, run["txid"])


def _fail_run(run_id, error, release):
    with DB_LOCK, db() as c:
        c.execute(
            "UPDATE payout_runs SET status=?, error=? WHERE id=?",
            ("failed" if release else "uncertain", error, run_id),
        )
        if release:
            c.execute("UPDATE credits SET payout_run_id=NULL WHERE payout_run_id=?", (run_id,))
    log.warning("payout run %s %s: %s", run_id, "failed/released" if release else "uncertain", error)


def finalize_payout_runs():
    net = network_stats()
    height = net.get("height")
    if not height:
        return
    with DB_LOCK, db() as c:
        runs = [dict(r) for r in c.execute(
            "SELECT id, txid, broadcast_height FROM payout_runs WHERE status='broadcast'"
        ).fetchall()]
    for run in runs:
        txid = run["txid"]
        start = run["broadcast_height"]
        if not txid or start is None:
            continue
        found = None
        for h in range(int(start) + 1, int(height) + 1):
            try:
                block = node_rpc("get_block", {"height": h})
            except Exception:
                continue
            if txid in (block.get("txids") or []):
                found = h
                break
        if found is not None:
            _finalize_run(run["id"], found)
            continue
        if int(height) - int(start) >= PAYOUT_CONFIRM_BLOCKS:
            try:
                tx = node_rpc("get_tx", {"txid": txid})
            except Exception:
                tx = None
            if not tx:
                _fail_run(run["id"], "tx not found in blocks or mempool after confirmation window; manual reconciliation required", False)


def payout_once():
    finalize_payout_runs()
    net = network_stats()
    height = net.get("height")
    if not height:
        log.warning("payout: no network height; skipping")
        return
    with DB_LOCK, db() as c:
        credit_rows = c.execute(
            "SELECT id, address, grains, block_height FROM credits "
            "WHERE paid=0 AND payout_run_id IS NULL AND mature_height<=? AND grains>0 ORDER BY id",
            (int(height),),
        ).fetchall()
        balances = {
            r["address"]: int(r["grains"])
            for r in c.execute("SELECT address, grains FROM balances").fetchall()
        }

    # A credit is only payable while the block that created it is still
    # canonical. Without this check a reorg can leave orphaned block credits
    # payable after maturity, and the blocks.height primary key prevents the
    # replacement block from being credited again.
    heights = sorted({int(r["block_height"]) for r in credit_rows if r["block_height"] is not None})
    orphan_heights = set()
    if heights:
        with DB_LOCK, db() as c:
            placeholders = ",".join("?" for _ in heights)
            orphan_heights = {
                int(row["height"])
                for row in c.execute(
                    f"SELECT height FROM blocks WHERE orphan=1 AND height IN ({placeholders})",
                    heights,
                ).fetchall()
            }
        if orphan_heights:
            before = len(credit_rows)
            credit_rows = [
                r for r in credit_rows
                if int(r["block_height"]) not in orphan_heights
            ]
            heights = sorted({int(r["block_height"]) for r in credit_rows if r["block_height"] is not None})
            log.warning(
                "payout: excluded %s credit(s) from orphan block(s) %s",
                before - len(credit_rows), sorted(orphan_heights),
            )
    if heights:
        with DB_LOCK, db() as c:
            placeholders = ",".join("?" for _ in heights)
            stored = {
                int(row["height"]): str(row["block_id"] or "").lower()
                for row in c.execute(
                    f"SELECT height, block_id FROM blocks WHERE height IN ({placeholders})",
                    heights,
                ).fetchall()
            }
        for h in heights:
            stored_id = stored.get(h)
            if not stored_id:
                log.warning("payout: block %s has no stored block_id; skipping canonical check", h)
                continue
            try:
                res = node_rpc("get_headers", {"from_height": h, "count": 1})
                headers = res.get("headers") or []
                block = headers[0] if headers else {}
            except Exception as e:
                log.warning("payout: canonical check failed at height %s: %s", h, e)
                return
            canonical = str(block.get("hash") or "").lower()
            if not canonical or canonical != stored_id:
                log.error(
                    "payout: block %s is no longer canonical (stored_id=%s chain=%s); "
                    "aborting payout for manual reconciliation",
                    h, stored_id, canonical,
                )
                return
    try:
        spendable = spendable_grains()
    except Exception as e:
        log.warning("payout: balance query failed: %s", e)
        return
    budget = max(0, int(spendable) - PAYOUT_FEE_RESERVE_GRAINS)
    groups = {}
    spent = 0
    for r in credit_rows:
        addr = r["address"]
        if not valid_addr(addr):
            log.warning("payout: invalid credit address %r id=%s; skipping", addr, r["id"])
            continue
        g = groups.setdefault(addr, {"grains": 0, "ids": []})
        amount = int(r["grains"])
        if spent + amount > budget:
            continue
        g["grains"] += amount
        g["ids"].append(int(r["id"]))
        spent += amount
    selected = []
    for addr, g in groups.items():
        if g["grains"] < MIN_PAYOUT_GRAINS:
            continue
        if balances.get(addr, 0) < g["grains"]:
            log.error(
                "payout: balance mismatch for %s (credits %s > balance %s); aborting",
                addr, g["grains"], balances.get(addr, 0),
            )
            return
        selected.append({"address": addr, "grains": g["grains"], "ids": g["ids"]})
    if not selected:
        log.info("payout: nothing mature above threshold (height=%s)", height)
        return

    batches = [selected[i:i + MAX_PAYOUT_ADDRESSES] for i in range(0, len(selected), MAX_PAYOUT_ADDRESSES)]
    for batch in batches:
        total = sum(r["grains"] for r in batch)
        try:
            spendable = spendable_grains()
        except Exception as e:
            log.warning("payout: balance query failed: %s", e)
            return
        if spendable < total + PAYOUT_FEE_RESERVE_GRAINS:
            log.warning("payout: need %s + reserve, spendable %s; skipping batch", total, spendable)
            break
        with DB_LOCK, db() as c:
            cur = c.execute(
                "INSERT INTO payout_runs(ts, status, address_count, total_grains) VALUES(?,?,?,?)",
                (int(time.time()), "prepared", len(batch), total),
            )
            run_id = cur.lastrowid
            for r in batch:
                c.execute(
                    "UPDATE credits SET payout_run_id=? WHERE id IN (%s) AND payout_run_id IS NULL"
                    % ",".join("?" for _ in r["ids"]),
                    [run_id] + r["ids"],
                )
        cmd = [BIN, "send", "--network", "mainnet", "--data-dir", DATA_DIR,
               "--rpc", "127.0.0.1:18332", "--wallet", WALLET,
               "--fee-rate", "1", "--fast-fluff"]
        for r in batch:
            cmd += ["--to", f"{r['address']}={r['grains']/1e8:.8f}"]
        pw = open(WALLET_PASS_FILE).read().strip()
        env = os.environ.copy()
        env["SCRUPLE_PASSPHRASE"] = pw
        log.info("payout run %s: sending %s grains to %s miners (height=%s, spendable=%s)",
                 run_id, total, len(batch), height, spendable)
        try:
            p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=900)
        except Exception as e:
            _fail_run(run_id, f"send exception (tx may have reached the node): {e}", False)
            continue
        if p.returncode != 0:
            # A non-zero CLI exit does not prove the node rejected the tx; it may
            # have broadcast and still exited non-zero. Never release credits here.
            _fail_run(run_id, f"send rc={p.returncode}: {p.stderr[-200:]}", False)
            continue
        m = re.search(r'"txid"\s*:\s*"([0-9a-f]{64})"', p.stdout)
        txid = m.group(1) if m else None
        if not txid:
            _fail_run(run_id, "send rc=0 but no txid parsed", False)
            continue
        broadcast_height = network_stats().get("height") or height
        with DB_LOCK, db() as c:
            c.execute(
                "UPDATE payout_runs SET status='broadcast', txid=?, broadcast_height=? WHERE id=?",
                (txid, int(broadcast_height) if broadcast_height else None, run_id),
            )
        log.info("payout run %s broadcast: txid=%s height=%s", run_id, txid, broadcast_height)


def payout_confirm_thread():
    while True:
        try:
            finalize_payout_runs()
        except Exception as e:
            log.exception("payout confirm loop error: %s", e)
        time.sleep(120)


def init_payout_schedule():
    now = time.time()
    try:
        n = float(get_meta("next_payout", 0) or 0)
    except Exception:
        n = 0.0
    if n <= now or n > now + PAYOUT_INTERVAL_SECS + 120:
        n = now + PAYOUT_INTERVAL_SECS
    set_meta("next_payout", int(n))
    return n


def payout_thread():
    global PAYOUT_NEXT_TS
    if not PAYOUT_NEXT_TS:
        PAYOUT_NEXT_TS = init_payout_schedule()
    while True:
        wait = PAYOUT_NEXT_TS - time.time()
        if wait > 0:
            time.sleep(min(wait, 60))
            continue
        try:
            payout_once()
        except Exception as e:
            log.exception("payout loop error: %s", e)
        PAYOUT_NEXT_TS = time.time() + PAYOUT_INTERVAL_SECS
        set_meta("next_payout", int(PAYOUT_NEXT_TS))


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

RATE = {}
RATE_LOCK = threading.Lock()


def rate_ok(ip):
    # Requests proxied by the site's nginx arrive from 127.0.0.1; rate-limiting
    # that bucket would throttle every site visitor. Trust loopback only.
    if ip in ("127.0.0.1", "::1"):
        return True
    now = time.time()
    with RATE_LOCK:
        if len(RATE) > 4096:
            for key, (win, _count) in list(RATE.items()):
                if now - win > 60:
                    RATE.pop(key, None)
        win, count = RATE.get(ip, (now, 0))
        if now - win > 10:
            RATE[ip] = (now, 1)
            return True
        if count >= 100:
            return False
        RATE[ip] = (win, count + 1)
        return True


def miner_lookup(addr):
    now = int(time.time())
    with DB_LOCK, db() as c:
        m = c.execute(
            "SELECT first_seen, last_seen, shares, work, last_ip FROM miners WHERE address=? AND shares>0",
            (addr,),
        ).fetchone()
        if not m:
            return None
        total = c.execute(
            "SELECT COUNT(*) AS n FROM shares WHERE address=?", (addr,)
        ).fetchone()
        s24 = c.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(work),0) AS w FROM shares WHERE address=? AND ts>=?",
            (addr, now - 86400),
        ).fetchone()
        w10 = c.execute(
            "SELECT COALESCE(SUM(work),0) AS w FROM shares WHERE address=? AND ts>=?",
            (addr, now - 600),
        ).fetchone()
        ips = c.execute(
            "SELECT COUNT(DISTINCT ip) AS n FROM shares WHERE address=? AND ts>=? AND ip IS NOT NULL AND ip<>''",
            (addr, now - 86400),
        ).fetchone()
        bal = c.execute("SELECT grains FROM balances WHERE address=?", (addr,)).fetchone()
        paid = c.execute(
            "SELECT COALESCE(SUM(grains),0) AS g FROM payouts WHERE address=?", (addr,)
        ).fetchone()
        blocks = c.execute(
            "SELECT COUNT(*) AS n FROM blocks WHERE finder=?", (addr,)
        ).fetchone()
        recent = [dict(r) for r in c.execute(
            "SELECT height, ts, work, hash, block FROM shares WHERE address=? ORDER BY id DESC LIMIT 10",
            (addr,),
        ).fetchall()]
    return {
        "address": addr,
        "shares_total": total["n"],
        "shares_24h": s24["n"],
        "hashrate_10m": (w10["w"] or 0.0) / 600.0,
        "hashrate_24h": (s24["w"] or 0.0) / 86400.0,
        "devices_24h": ips["n"],
        "pending_grains": bal["grains"] if bal else 0,
        "paid_grains": paid["g"] or 0,
        "blocks_found": blocks["n"],
        "last_seen": m["last_seen"],
        "recent_shares": recent,
    }


NET_CACHE = {"ts": 0, "height": None, "hashrate_hs": 0.0, "target_bits": 0}
NET_LOCK = threading.Lock()
BLOCK_STATUS_CACHE = {"ts": 0.0, "key": None, "headers": {}}
BLOCK_STATUS_LOCK = threading.Lock()
HISTORY_INTERVAL_SECS = 60
HISTORY_KEEP_SECS = 7 * 86400


def network_stats():
    now = time.time()
    with NET_LOCK:
        if now - NET_CACHE["ts"] < 20 and NET_CACHE["height"] is not None:
            return dict(NET_CACHE)
    try:
        info = node_rpc("info", {})
        tpl = node_rpc("get_block_template", {"address": POOL_ADDRESS})
        bits = int(tpl.get("target_bits_u32") or 0)
        target = bits_to_target(bits) if bits else 0
        work = (1 << 256) / target if target else 0.0
        data = {
            "ts": now,
            "height": info.get("height") or tpl.get("height"),
            "hashrate_hs": work / 300.0 if work else 0.0,
            "target_bits": bits,
        }
    except Exception as e:
        log.warning("network stats unavailable: %s", e)
        with NET_LOCK:
            return dict(NET_CACHE)
    with NET_LOCK:
        NET_CACHE.update(data)
        return dict(NET_CACHE)


def backfill_history():
    """Seed the chart with real network hashrate from recent block headers."""
    info = node_rpc("info", {})
    tip = int(info.get("height") or 0)
    if tip <= 2:
        return
    start = max(1, tip - 300)
    res = node_rpc("get_headers", {"from_height": start, "count": tip - start + 1})
    headers = res.get("headers") or []
    if len(headers) < 2:
        return
    raw = []
    for h in headers:
        ts = int(h.get("timestamp") or 0)
        try:
            work = int(str(h.get("work") or "0"), 16)
        except Exception:
            work = 0
        if ts > 0 and work > 0:
            raw.append((ts, float(work) / 300.0, int(h.get("height") or 0)))
    if not raw:
        return
    with DB_LOCK, db() as c:
        n = 0
        for ts, hr, height in raw:
            w = c.execute(
                "SELECT COALESCE(SUM(work),0) AS w FROM shares WHERE ts>=? AND ts<=?",
                (ts - 600, ts),
            ).fetchone()["w"]
            pool_hs = float((w or 0.0) / 600.0)
            existing = c.execute("SELECT 1 FROM hashrate_history WHERE ts=?", (ts,)).fetchone()
            if existing:
                c.execute(
                    "UPDATE hashrate_history SET network_hashrate=?, pool_hashrate=?, height=? WHERE ts=?",
                    (hr, pool_hs, height, ts),
                )
            else:
                c.execute(
                    "INSERT INTO hashrate_history(ts,network_hashrate,pool_hashrate,height) VALUES(?,?,?,?)",
                    (ts, hr, pool_hs, height),
                )
            n += 1
    log.info("history backfilled %d block headers", n)


def record_hashrate():
    now = int(time.time())
    net = network_stats()
    with DB_LOCK, db() as c:
        last = c.execute("SELECT ts FROM hashrate_history ORDER BY id DESC LIMIT 1").fetchone()
        if last and now - int(last["ts"]) < 30:
            return
        w = c.execute(
            "SELECT COALESCE(SUM(work),0) AS w FROM shares WHERE ts>=?", (now - 600,)
        ).fetchone()["w"]
        pool_hs = (w or 0.0) / 600.0
        c.execute(
            "INSERT INTO hashrate_history(ts,network_hashrate,pool_hashrate,height) VALUES(?,?,?,?)",
            (now, float(net.get("hashrate_hs") or 0.0), float(pool_hs), net.get("height")),
        )
        c.execute("DELETE FROM hashrate_history WHERE ts<?", (now - HISTORY_KEEP_SECS,))


def history_thread():
    while True:
        try:
            record_hashrate()
        except Exception as e:
            log.exception("history sampler error: %s", e)
        time.sleep(HISTORY_INTERVAL_SECS)


def history_json(hours=24):
    now = int(time.time())
    try:
        hours = max(1, min(168, int(hours)))
    except Exception:
        hours = 24
    with DB_LOCK, db() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT ts, network_hashrate, pool_hashrate, height FROM hashrate_history "
            "WHERE ts>=? ORDER BY ts ASC LIMIT 10080",
            (now - hours * 3600,),
        ).fetchall()]
    return {"ok": True, "hours": hours, "points": rows}


def mark_block_status(blocks):
    """Annotate blocks as canonical/orphan/unknown using the node's header chain."""
    if not blocks:
        return blocks
    heights = [int(b["height"]) for b in blocks if b.get("height") is not None]
    if not heights:
        return blocks
    key = tuple(
        (int(b["height"]), str(b.get("block_id") or "").lower(), int(b.get("orphan") or 0))
        for b in blocks
    )
    now = time.time()
    with BLOCK_STATUS_LOCK:
        cached = BLOCK_STATUS_CACHE
        if cached["key"] == key and now - cached["ts"] < 15:
            by_height = dict(cached["headers"])
        else:
            by_height = None
    if by_height is None:
        by_height = {}
        lo, hi = min(heights), max(heights)
        try:
            res = node_rpc("get_headers", {"from_height": lo, "count": hi - lo + 1})
            for i, header in enumerate(res.get("headers") or []):
                h = header.get("height", lo + i)
                by_height[int(h)] = str(header.get("hash") or "").lower()
            with BLOCK_STATUS_LOCK:
                BLOCK_STATUS_CACHE.update({"ts": now, "key": key, "headers": dict(by_height)})
        except Exception as e:
            log.warning("block status: header lookup failed: %s", e)
    for b in blocks:
        height = int(b["height"])
        stored_id = str(b.get("block_id") or "").lower()
        canonical = by_height.get(height) or ""
        if int(b.get("orphan") or 0):
            status = "orphan"
        elif not stored_id:
            status = "unknown"
        elif canonical and canonical == stored_id:
            status = "canonical"
        elif canonical:
            status = "orphan"
        else:
            status = "unknown"
        b["status"] = status
        b["orphan"] = status == "orphan"
    return blocks


def stats_json():
    now = int(time.time())
    with DB_LOCK, db() as c:
        hashrate = c.execute(
            "SELECT COALESCE(SUM(work),0) AS w FROM shares WHERE ts>=?", (now - 600,)
        ).fetchone()["w"] / 600.0
        miners_5m = c.execute(
            "SELECT COUNT(DISTINCT address) AS n FROM shares WHERE ts>=?", (now - 300,)
        ).fetchone()["n"]
        miners_online = c.execute(
            "SELECT COUNT(DISTINCT address) AS n FROM shares WHERE ts>=?",
            (now - ONLINE_WINDOW_SECS,),
        ).fetchone()["n"]
        miners_all = c.execute("SELECT COUNT(*) AS n FROM miners WHERE shares>0").fetchone()["n"]
        shares_total = c.execute("SELECT COUNT(*) AS n FROM shares").fetchone()["n"]
        blocks_total = c.execute("SELECT COUNT(*) AS n FROM blocks").fetchone()["n"]
        pending = c.execute("SELECT COALESCE(SUM(grains),0) AS g FROM balances").fetchone()["g"]
        last_block = c.execute("SELECT height, hash, block_id, orphan, ts, credited FROM blocks ORDER BY height DESC LIMIT 1").fetchone()
        recent_blocks = [dict(r) for r in c.execute(
            "SELECT height, hash, block_id, orphan, finder, ts, credited FROM blocks "
            "ORDER BY height DESC LIMIT ?", (RECENT_BLOCKS_LIMIT,)
        ).fetchall()]
        top = [dict(r) for r in c.execute(
            "SELECT m.address, m.shares, m.work, m.last_seen, m.first_seen, "
            "COALESCE((SELECT SUM(s.work) FROM shares s WHERE s.address=m.address AND s.ts>=?),0) AS recent_work, "
            "COALESCE((SELECT SUM(s.work) FROM shares s WHERE s.address=m.address AND s.ts>=?),0) AS work_1h, "
            "(SELECT MIN(s.ts) FROM shares s WHERE s.address=m.address AND s.ts>=?) AS first_1h, "
            "COALESCE((SELECT SUM(s.work) FROM shares s WHERE s.address=m.address AND s.ts>=?),0) AS work_window "
            "FROM miners m WHERE m.last_seen>=? AND m.shares>0",
            (now - 600, now - 3600, now - 3600, now - PPLNS_WINDOW_SECS, now - MINER_LIST_WINDOW_SECS),
        ).fetchall()]
        for m in top:
            # Average over the miner's observed uptime inside the last hour, so a
            # slow miner is not reported as 0 H/s between two shares.
            first_1h = m.get("first_1h") or (now - 600)
            span = max(600, min(3600, now - int(first_1h)))
            hs = (m.get("work_1h") or 0.0) / span
            if hs <= 0:
                hs = (m.get("work_window") or 0.0) / PPLNS_WINDOW_SECS
            m["hashrate_est"] = hs
            m["online"] = int(m.get("last_seen") or 0) >= now - ONLINE_WINDOW_SECS
        # Biggest miner first; the displayed column must be the sort key.
        top.sort(key=lambda m: (m["hashrate_est"], int(m.get("last_seen") or 0)), reverse=True)
        top = top[:MINER_TABLE_LIMIT]
        payouts = [dict(r) for r in c.execute(
            "SELECT address, grains, txid, ts FROM payouts ORDER BY id DESC LIMIT 20"
        ).fetchall()]
        paid_total = c.execute("SELECT COALESCE(SUM(grains),0) AS g FROM payouts").fetchone()["g"]
        last_credited = c.execute("SELECT MAX(height) AS h FROM blocks WHERE credited>0").fetchone()["h"]
    net = network_stats()
    recent_blocks = mark_block_status(recent_blocks)
    last_block = dict(last_block) if last_block else None
    if last_block:
        status_row = next((b for b in recent_blocks if int(b["height"]) == int(last_block["height"])), None)
        last_block["status"] = status_row.get("status", "unknown") if status_row else "unknown"
        last_block["orphan"] = last_block["status"] == "orphan"
    next_attempt = int(PAYOUT_NEXT_TS or (now + PAYOUT_INTERVAL_SECS))
    payout_eta = next_attempt
    if pending > 0 and last_credited and net["height"]:
        blocks_left = max(0, int(last_credited) + 24 - int(net["height"]))
        maturity_ts = now + blocks_left * 300
        while payout_eta < maturity_ts:
            payout_eta += PAYOUT_INTERVAL_SECS
    return {
        "pool": "Scruple XSL PPLNS",
        "address": POOL_ADDRESS,
        "hashrate_hs": hashrate,
        "miners_online_5m": miners_5m,
        "miners_online_30m": miners_online,
        "miners_online_window_min": ONLINE_WINDOW_SECS // 60,
        "miners_total": miners_all,
        "shares_total": shares_total,
        "blocks_total": blocks_total,
        "pending_grains": pending,
        "paid_grains": paid_total,
        "next_payout_ts": next_attempt,
        "payout_eta_ts": int(payout_eta),
        "block_maturity": 24,
        "network_hashrate_hs": net["hashrate_hs"],
        "network_height": net["height"],
        "network_target_bits": net["target_bits"],
        "last_block": dict(last_block) if last_block else None,
        "recent_blocks": recent_blocks,
        "top_miners": top,
        "payouts": payouts,
        "fee_percent": FEE_PERCENT,
        "share_multiplier": SHARE_MULTIPLIER,
        "pplns_window_hours": PPLNS_WINDOW_SECS // 3600,
        "payout_interval_hours": PAYOUT_INTERVAL_SECS // 3600,
        "min_payout_xsl": MIN_PAYOUT_GRAINS / 1e8,
    }


def dashboard_html(st):
    def fmt_hs(v):
        if v >= 1e6:
            return f"{v/1e6:.2f} MH/s"
        if v >= 1e3:
            return f"{v/1e3:.2f} kH/s"
        return f"{v:.0f} H/s"

    rows = ""
    for b in st["recent_blocks"]:
        h = html.escape(str(b.get("hash") or ""))
        rows += f"<tr><td>{html.escape(str(b['height']))}</td><td>{h[:16]}…</td><td>{b['credited']/1e8:.8f}</td><td>{time.strftime('%m-%d %H:%M', time.localtime(b['ts']))}</td></tr>"
    miners = ""
    for m in st["top_miners"]:
        a = html.escape(str(m.get("address") or ""))
        miners += f"<tr><td>{a[:18]}…</td><td>{m['shares']}</td><td>{fmt_hs(m.get('hashrate_est') or 0)}</td><td>{time.strftime('%H:%M', time.localtime(m['last_seen']))}</td></tr>"
    pays = ""
    for p in st["payouts"]:
        a = html.escape(str(p.get("address") or ""))
        t = html.escape(str(p.get("txid") or ""))
        pays += f"<tr><td>{a[:18]}…</td><td>{p['grains']/1e8:.8f}</td><td>{t[:16]}…</td><td>{time.strftime('%m-%d %H:%M', time.localtime(p['ts']))}</td></tr>"
    return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>Scruple XSL Pool</title><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="https://argonpool.com/rail.css">
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,sans-serif;margin:0;background:#0d1117;color:#e6edf3}}
.wrap{{max-width:1100px;margin:0 auto;padding:24px}}
h1{{font-size:22px;margin:0 0 4px}} .sub{{color:#8b949e;font-size:13px;margin-bottom:20px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin-bottom:20px}}
.card{{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:14px}}
.k{{color:#8b949e;font-size:12px}} .v{{font-size:22px;font-weight:600;margin-top:4px}}
table{{width:100%;border-collapse:collapse;background:#161b22;border:1px solid #30363d;border-radius:10px;overflow:hidden;margin-bottom:18px}}
th,td{{padding:8px 10px;border-bottom:1px solid #21262d;text-align:left;font-size:13px}}
th{{color:#8b949e;font-weight:500}} h2{{font-size:16px;margin:22px 0 10px}}
code{{background:#21262d;padding:2px 6px;border-radius:5px;font-size:12px}}
</style></head><body data-project="xsl"><div class="wrap">
<h1>Scruple (XSL) PPLNS Pool</h1>
<div class="sub">1% fee · share diff 1/{st['share_multiplier']} · PPLNS {st['pplns_window_hours']}h · payouts every {st['payout_interval_hours']}h · min {st['min_payout_xsl']:.8f} XSL</div>
<div class="grid">
<div class="card"><div class="k">Pool hashrate (10m)</div><div class="v">{fmt_hs(st['hashrate_hs'])}</div></div>
<div class="card"><div class="k">Miners online (5m)</div><div class="v">{st['miners_online_5m']}</div></div>
<div class="card"><div class="k">Blocks found</div><div class="v">{st['blocks_total']}</div></div>
<div class="card"><div class="k">Pending payouts</div><div class="v">{st['pending_grains']/1e8:.6f} XSL</div></div>
<div class="card"><div class="k">Shares</div><div class="v">{st['shares_total']}</div></div>
</div>
<div class="card"><div class="k">Pool address</div><div style="margin-top:6px"><code>{html.escape(st['address'])}</code></div>
<div class="k" style="margin-top:10px">Miner download (Linux x86_64, patched for pool shares)</div>
<div style="margin-top:4px"><a href="miner" style="color:#58a6ff">scruple-pool-miner-linux-x86_64.tar.gz</a></div>
<div class="k" style="margin-top:10px">Miner command (use a fixed `--to` address, not `--wallet`)</div>
<div style="margin-top:4px"><code>./scruple mine --network mainnet --data-dir data --rpc https://pool.argonpool.com:80 --to &lt;YOUR_XSL_ADDRESS&gt; --threads N --full-mem</code></div></div>
<h2>Recent blocks</h2><table><tr><th>Height</th><th>Hash</th><th>Credited</th><th>Time</th></tr>{rows or '<tr><td colspan=4>No blocks yet</td></tr>'}</table>
<h2>Miners</h2><table><tr><th>Address</th><th>Shares</th><th>Est. H/s</th><th>Last seen</th></tr>{miners or '<tr><td colspan=4>No miners yet</td></tr>'}</table>
<h2>Recent payouts</h2><table><tr><th>Address</th><th>XSL</th><th>Txid</th><th>Time</th></tr>{pays or '<tr><td colspan=4>No payouts yet</td></tr>'}</table>
<div class="sub">Pool endpoint: <code>https://pool.argonpool.com:80</code></div>
</div><script src="https://argonpool.com/rail.js" defer></script></body></html>"""


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with a hard cap on concurrent worker threads."""

    max_workers = 64

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(self.max_workers)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class TLSThreadingHTTPServer(BoundedThreadingHTTPServer):
    """TLS terminated on the accepted socket, never on the listening socket.

    Wrapping the listening socket makes a single bad handshake part of
    get_request(); a non-OSError there can kill serve_forever() and leave the
    socket in LISTEN with a growing backlog while plain HTTP stays alive.
    """

    ssl_context = None

    def get_request(self):
        # Accept raw sockets in the listener thread. TLS handshakes run in the
        # worker threads so one stalled client cannot block accept().
        sock, addr = self.socket.accept()
        return sock, addr

    def finish_request(self, request, client_address):
        try:
            request.settimeout(10)
            tls_sock = self.ssl_context.wrap_socket(request, server_side=True)
            tls_sock.settimeout(20)
        except Exception as e:
            try:
                request.close()
            except Exception:
                pass
            return
        super().finish_request(tls_sock, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "xslpool/0.1"
    timeout = 15

    def _client_ip(self):
        peer = self.client_address[0]
        if peer in TRUSTED_PROXIES:
            forwarded = self.headers.get("X-Real-IP") or self.headers.get("X-Forwarded-For")
            if forwarded:
                candidate = forwarded.split(",", 1)[0].strip()
                if candidate:
                    return candidate
        return peer

    def _admin_ok(self):
        if not ADMIN_TOKEN:
            return False
        supplied = self.headers.get("X-Admin-Token", "")
        return secrets.compare_digest(supplied, ADMIN_TOKEN)

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not rate_ok(self._client_ip()):
            return self._send(429, '{"ok":false,"error":"rate limited"}')
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self.send_response(302)
            self.send_header("Location", "https://argonpool.com/xsl/pool.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path in ("/admin", "/admin/"):
            if not self._admin_ok():
                return self._send(404, '{"ok":false,"error":"not found"}')
            return self._send(200, dashboard_html(stats_json()), "text/html; charset=utf-8")
        if path == "/api/stats":
            now_m = time.time()
            if STATS_MEMO["body"] is not None and now_m - STATS_MEMO["t"] < 3.0:
                return self._send(200, STATS_MEMO["body"])
            body = json.dumps(stats_json(), ensure_ascii=False)
            STATS_MEMO["body"], STATS_MEMO["t"] = body, now_m
            return self._send(200, body)
        if path == "/api/history":
            qs = parse_qs(urlparse(self.path).query)
            return self._send(200, json.dumps(history_json((qs.get("hours") or ["24"])[0]), ensure_ascii=False))
        if path == "/api/miner":
            addr = (parse_qs(urlparse(self.path).query).get("address") or [""])[0].strip()
            if not valid_addr(addr):
                return self._send(400, '{"ok":false,"error":"invalid address"}')
            data = miner_lookup(addr)
            if data is None:
                return self._send(200, json.dumps({"ok": True, "found": False, "address": addr}))
            return self._send(200, json.dumps({"ok": True, "found": True, **data}, ensure_ascii=False))
        if path in ("/health", "/healthz"):
            return self._send(200, '{"ok":true}')
        if path in ("/miner", "/miner-windows") and not dl_ok(self._client_ip()):
            return self._send(429, '{"ok":false,"error":"too many downloads, retry in 20s"}')
        if path == "/miner-windows":
            if os.path.exists(MINER_WIN_ZIP):
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="scruple-pool-miner-windows-x86_64.zip"')
                self.send_header("Content-Length", str(os.path.getsize(MINER_WIN_ZIP)))
                self.end_headers()
                with open(MINER_WIN_ZIP, "rb") as f:
                    shutil.copyfileobj(f, self.wfile)
                return
            return self._send(404, '{"ok":false,"error":"windows miner zip missing"}')
        if path == "/miner":
            if os.path.exists(MINER_TAR):
                self.send_response(200)
                self.send_header("Content-Type", "application/gzip")
                self.send_header("Content-Disposition", 'attachment; filename="scruple-pool-miner-linux-x86_64.tar.gz"')
                self.send_header("Content-Length", str(os.path.getsize(MINER_TAR)))
                self.end_headers()
                with open(MINER_TAR, "rb") as f:
                    shutil.copyfileobj(f, self.wfile)
                return
            return self._send(404, '{"ok":false,"error":"miner tarball missing"}')
        return self._send(404, '{"ok":false,"error":"not found"}')

    def do_POST(self):
        ip = self._client_ip()
        if not rate_ok(ip):
            return self._send(429, '{"ok":false,"error":"rate limited"}')
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._send(400, '{"ok":false,"error":"bad content-length"}')
        if n <= 0 or n > 2_200_000:
            return self._send(400, '{"ok":false,"error":"bad body size"}')
        raw = self.rfile.read(n)
        try:
            req = json.loads(raw.decode())
            method = req.get("method")
            params = req.get("params") or {}
        except Exception as e:
            return self._send(400, json.dumps({"ok": False, "error": f"bad json: {e}"}))
        try:
            if method == "get_block_template":
                res = handle_get_template(params, ip)
            elif method == "submit_block":
                res = handle_submit_block(params, ip)
            elif method == "info":
                res = node_rpc("info", {})
            else:
                return self._send(200, json.dumps({"ok": False, "error": "method not allowed"}))
            return self._send(200, json.dumps({"ok": True, "result": res}))
        except Exception as e:
            return self._send(200, json.dumps({"ok": False, "error": str(e)}))


def main():
    global PAYOUT_NEXT_TS
    if not POOL_ADDRESS:
        raise SystemExit("XSL_POOL_ADDRESS is required (set it in /etc/xsl-pool.env)")
    init_db()
    migrate_credits()
    reconcile_payout_runs()
    PAYOUT_NEXT_TS = init_payout_schedule()
    log.info("starting pool on %s:%s, pool address %s, next payout %s", LISTEN[0], LISTEN[1], POOL_ADDRESS, int(PAYOUT_NEXT_TS))
    try:
        backfill_history()
    except Exception as e:
        log.exception("history backfill error: %s", e)
    threading.Thread(target=payout_thread, daemon=True).start()
    threading.Thread(target=payout_confirm_thread, daemon=True).start()
    threading.Thread(target=history_thread, daemon=True).start()
    threading.Thread(target=reconcile_thread, daemon=True).start()
    BoundedThreadingHTTPServer.request_queue_size = 128
    srv = BoundedThreadingHTTPServer(LISTEN, Handler)
    srv.daemon_threads = True
    if TLS_CERT and TLS_KEY and TLS_PORT:
        tls_srv = TLSThreadingHTTPServer((LISTEN[0], TLS_PORT), Handler)
        tls_srv.daemon_threads = True
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(TLS_CERT, TLS_KEY)
        tls_srv.ssl_context = ctx

        def serve_tls():
            while True:
                try:
                    tls_srv.serve_forever(poll_interval=0.5)
                    return
                except Exception:
                    log.exception("TLS listener stopped; restarting")
                    time.sleep(1)

        threading.Thread(target=serve_tls, daemon=True).start()
        log.info("TLS listener on %s:%s", LISTEN[0], TLS_PORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
