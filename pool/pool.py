#!/usr/bin/env python3
"""Scruple (XSL) PPLNS pool server.

- Speaks the same JSON-RPC shape as a Scruple node on 0.0.0.0:8080, so the
  patched `scruple` miner can point `--rpc` at this process.
- Serves `get_block_template` with the pool's payout address and an extra
  `share_target_hex` (16,384x easier than consensus).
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
import queue
import re
import secrets
import select
import shutil
import signal
import sqlite3
import html
import subprocess
import ssl
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


def _stream_to(f, wfile):
    """Copy a file to the socket; a client hanging up mid-download is not an error."""
    try:
        shutil.copyfileobj(f, wfile)
    except (ssl.SSLError, ConnectionResetError, BrokenPipeError):
        pass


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
TLS_HOST = os.environ.get("XSL_TLS_HOST", "0.0.0.0").strip() or "0.0.0.0"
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


MAX_ADDR_LEN = 200


def valid_addr(a):
    if not isinstance(a, str) or not a or len(a) > MAX_ADDR_LEN:
        return False
    if LEGACY_ADDR_RE.fullmatch(a) is not None:
        return True
    return _valid_bech32m(a)
FEE_PERCENT = 0.0
SHARE_MULTIPLIER = 16_384
PPLNS_WINDOW_SECS = 2 * 3600
# How long a miner stays listed in the table after their last share.
MINER_LIST_WINDOW_SECS = 6 * 3600
ONLINE_WINDOW_SECS = 30 * 60          # "online" = submitted at least one share in this window
WORKER_ONLINE_SECS = 120              # worker ping/report freshness for the live device view
MINER_TABLE_LIMIT = 200               # rows returned for the miner table (client paginates)
RECENT_BLOCKS_LIMIT = 120             # rows returned for the block table (client paginates)
PAYOUT_INTERVAL_SECS = 3600
PAYOUT_NEXT_TS = 0.0
MIN_PAYOUT_GRAINS = 1_000_000          # 0.01 XSL
PAYOUT_FEE_RESERVE_GRAINS = 200_000    # 0.002 XSL
MAX_PAYOUT_ADDRESSES = int(os.environ.get("XSL_PAYOUT_MAX_ADDRESSES", "100"))
PAYOUT_CONFIRM_BLOCKS = int(os.environ.get("XSL_PAYOUT_CONFIRM_BLOCKS", "6"))
TEMPLATE_MAX_AGE_SECS = int(os.environ.get("XSL_TEMPLATE_MAX_AGE_SECS", "300"))
BLOCK_REWARD_GRAINS = 100_000_000      # 1 XSL
LISTEN = (os.environ.get("XSL_LISTEN_HOST", "127.0.0.1"), int(os.environ.get("XSL_LISTEN_PORT", "8080")))
DL_LAST = {}
DL_LOCK = threading.Lock()
DL_COOLDOWN_SECS = 5
STATS_MEMO = {"t": 0.0, "body": None}


def dl_ok(key):
    now = time.time()
    with DL_LOCK:
        last = DL_LAST.get(key, 0.0)
        if now - last < DL_COOLDOWN_SECS:
            return False
        DL_LAST[key] = now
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
            -- 2026-12-10: top-miner correlated work subqueries; 3.1s -> 83ms
            CREATE INDEX IF NOT EXISTS idx_shares_addr_ts ON shares(address, ts);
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
                orphan INTEGER NOT NULL DEFAULT 0,
                round_work REAL,
                expected_work REAL,
                effort_pct REAL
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
            CREATE TABLE IF NOT EXISTS workers(
                address TEXT NOT NULL,
                worker TEXT NOT NULL,
                agent TEXT,
                reported_hps REAL NOT NULL DEFAULT 0,
                accepted INTEGER NOT NULL DEFAULT 0,
                rejected INTEGER NOT NULL DEFAULT 0,
                first_seen INTEGER NOT NULL,
                last_seen INTEGER NOT NULL,
                PRIMARY KEY(address, worker)
            );
            CREATE INDEX IF NOT EXISTS idx_workers_last_seen ON workers(last_seen);
            CREATE TABLE IF NOT EXISTS share_rejects(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                address TEXT,
                worker TEXT,
                reason TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_share_rejects_ts ON share_rejects(ts);
            CREATE TABLE IF NOT EXISTS worker_shares(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                address TEXT NOT NULL,
                worker TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_worker_shares_addr_ts ON worker_shares(address, ts);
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
        for col in ("round_work", "expected_work", "effort_pct"):
            cols = [row[1] for row in c.execute("PRAGMA table_info(blocks)").fetchall()]
            if col not in cols:
                c.execute(f"ALTER TABLE blocks ADD COLUMN {col} REAL")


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

class _VerifyWorker:
    """One xsl-verify subprocess; a single caller at a time (self.lock)."""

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
                ready, _, _ = select.select([self.proc.stdout], [], [], 120)
                if not ready:
                    self.proc.kill()
                    try:
                        self.proc.wait(timeout=2)
                    except Exception:
                        pass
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
            try:
                out = json.loads(line)
            except Exception:
                # A malformed line means the pipe is out of sync; start a
                # fresh verifier rather than letting every later request read
                # the wrong response.
                try:
                    self.proc.kill()
                except Exception:
                    pass
                self.proc = None
                raise RuntimeError("verifier returned invalid JSON")
            if not out.get("ok"):
                raise RuntimeError(out.get("error") or "verify failed")
            return out


class Verifier:
    """Pool of independent xsl-verify subprocesses.

    XSL_VERIFY_WORKERS (default 1) sets how many verifications may run at
    the same time.  Each worker owns one long-lived subprocess and one lock;
    callers take a free worker from self._free and only block when every
    worker is busy.  The old single-process class serialised everything on
    one global lock, which capped the gateway at ~4-5 verifications/s.
    """

    def __init__(self, path, workers=None):
        if workers is None:
            try:
                workers = int(os.environ.get("XSL_VERIFY_WORKERS", "1") or "1")
            except Exception:
                workers = 1
        self.path = path
        self.workers = max(1, workers)
        self._free = queue.Queue()
        for _ in range(self.workers):
            self._free.put(_VerifyWorker(path))

    def verify(self, block_hex, seed_hex, height=None):
        w = self._free.get()
        try:
            return w.verify(block_hex, seed_hex, height)
        finally:
            self._free.put(w)


VERIFIER = Verifier(VERIFY)
TEMPLATES = {}
TEMPLATES_LOCK = threading.Lock()
CANON_CACHE = {}
CANON_LOCK = threading.Lock()
CANON_CACHE_SECS = 1.0


def prev_is_canonical(prev, template_height):
    """Return True only if prev is still the canonical tip below the template.

    Height and TTL checks catch the common stale-template case. They do not
    catch a same-height reorg where the network replaces the tip but the
    template height is unchanged. Verify the exact prev hash with get_block;
    a 1s cache keeps a share burst from hammering the local node.
    """
    prev = str(prev or "").lower()
    try:
        height = int(template_height or 0)
    except Exception:
        return False
    if not prev or height <= 1:
        return True
    now = time.time()
    with CANON_LOCK:
        ent = CANON_CACHE.get(prev)
    if ent and now - ent[0] <= CANON_CACHE_SECS:
        return ent[1]
    try:
        # get_block omits block_id on this node; get_headers.hash is the
        # canonical block identifier and is what reconcile_orphans uses.
        res = node_rpc("get_headers", {"from_height": height - 1, "count": 1})
        headers = res.get("headers") or []
        canonical = str(headers[0].get("hash") or "").lower() if headers else ""
        if not canonical:
            block = node_rpc("get_block", {"height": height - 1})
            canonical = str(block.get("block_id") or "").lower()
        if not canonical:
            # A template whose parent cannot be proven canonical must not be
            # accepted. TTL/height alone do not protect a same-height reorg.
            log.warning("canonical check: no canonical hash for height %s; rejecting template", height - 1)
            ok = False
        else:
            ok = canonical == prev
    except Exception as e:
        # Fail closed: an RPC error is not proof that the template's parent is
        # still canonical. A stale share is worse than a brief share drought.
        log.warning("canonical check: get_headers height %s failed: %s; rejecting template", height - 1, e)
        ok = False
    with CANON_LOCK:
        CANON_CACHE[prev] = (now, ok)
        if len(CANON_CACHE) > 4096:
            cutoff = now - 60
            for k in [k for k, v in CANON_CACHE.items() if v[0] < cutoff]:
                CANON_CACHE.pop(k, None)
    return ok


def cache_template(tpl):
    prev = str(tpl.get("prev_hash") or "").lower()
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
    prev = str(prev or "").lower()
    with TEMPLATES_LOCK:
        meta = TEMPLATES.get(prev)
    if not meta:
        return None
    # A template is only useful for the block that was current when it was
    # issued. Without this check a miner could save an old (possibly easier)
    # target and submit stale shares long after the network moved on.
    if time.time() - float(meta.get("ts") or 0) > TEMPLATE_MAX_AGE_SECS:
        return None
    try:
        net_height = int(network_stats().get("height") or 0)
    except Exception:
        net_height = 0
    if net_height and int(meta.get("height") or 0) < net_height + 1:
        return None
    if not prev_is_canonical(prev, meta.get("height")):
        return None
    return meta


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


def record_share(addr, height, work, hash_hex, is_block=False, ip=None, ts=None):
    now = int(ts) if ts is not None else int(time.time())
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
    # Freeze this round's effort at block-discovery time.  network_stats()
    # reports difficulty as work/300, so expected_work is the network work
    # required for one block at the target current when this block was found.
    try:
        expected_work = float(network_stats().get("hashrate_hs") or 0.0) * 300.0
    except Exception:
        expected_work = 0.0
    with DB_LOCK, db() as c:
        if c.execute("SELECT 1 FROM blocks WHERE height=?", (height,)).fetchone():
            return False
        # Work submitted since the previous pool block.  This is deliberately
        # the live round, not the 2h PPLNS payout window.
        prev = c.execute(
            "SELECT ts FROM blocks WHERE height<? ORDER BY height DESC LIMIT 1", (height,)
        ).fetchone()
        prev_ts = int(prev["ts"]) if prev else 0
        round_work = float(c.execute(
            "SELECT COALESCE(SUM(work),0) AS w FROM shares WHERE ts>? AND ts<=?",
            (prev_ts, now),
        ).fetchone()["w"] or 0.0)
        effort_pct = (round_work / expected_work * 100.0) if expected_work > 0 and round_work > 0 else None
        # The winning share is part of the work that found the block. It may
        # have been recorded a second after the header timestamp (or already
        # exist as a normal share); move it into the window so the finder is
        # not accidentally excluded from their own block's PPLNS split.
        if block_hash:
            c.execute(
                "UPDATE shares SET block=1, ts=? WHERE hash=? AND ts>?",
                (now, str(block_hash).lower(), now),
            )
        rows = c.execute(
            "SELECT address, SUM(work) AS w FROM shares WHERE ts>=? AND ts<=? GROUP BY address",
            (now - PPLNS_WINDOW_SECS, now),
        ).fetchall()
        total = sum(r["w"] or 0.0 for r in rows)
        credited = 0
        if total <= 0:
            log.warning(
                "block %s credited 0 grains: no shares in the PPLNS window; "
                "the entire reward stays with the pool", height,
            )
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
            "INSERT INTO blocks(height, hash, block_id, finder, ts, reward, credited, round_work, expected_work, effort_pct) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (height, block_hash, block_id, finder, now, BLOCK_REWARD_GRAINS, credited, round_work, expected_work, effort_pct),
        )
    log.info("block %s credited %s grains to %s miners (finder %s)", height, credited, len(rows) if total > 0 else 0, finder)
    return True


# ---------------------------------------------------------------------------
# Chain reconciliation: never lose a block the node accepted
# ---------------------------------------------------------------------------
RECONCILE_INTERVAL_SECS = 300
RECONCILE_SAFETY_BLOCKS = 3
RECONCILE_MAX_PER_RUN = 60
ORPHAN_SCAN_BLOCKS = 60      # recent heights re-checked against the header chain each cycle

POOL_ADDR_HEX = POOL_ADDRESS.split(":", 1)[1].lower() if ":" in POOL_ADDRESS else ""


def _parse_pool_addr(addr):
    """Return (addr_version, 32-byte addr_hash) for the pool payout address."""
    if not isinstance(addr, str) or not addr:
        return None
    if LEGACY_ADDR_RE.fullmatch(addr) is not None:
        return int(addr[3]), bytes.fromhex(addr.split(":", 1)[1])
    if not _valid_bech32m(addr):
        return None
    low = addr.lower()
    sep = low.rfind("1")
    payload = [BECH32_CHARSET.index(c) for c in low[sep + 1:-6]]
    if not payload:
        return None
    version = payload[0]
    decoded = _convert_bits(payload[1:], 5, 8, False)
    if decoded is None or len(decoded) != 32:
        return None
    return version, decoded


POOL_ADDR = _parse_pool_addr(POOL_ADDRESS)


def _read_leb128(buf, pos):
    value = 0
    shift = 0
    while True:
        if pos >= len(buf) or shift > 63:
            raise ValueError("truncated varint")
        byte = buf[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def _coinbase_pays_pool(raw_hex):
    """True only when every coinbase output pays POOL_ADDRESS in full.

    Parses the serialized block instead of substring-searching it. The old
    substring check could be fooled by attacker-controlled bytes (the coinbase
    scriptSig) while the actual reward went to a different address, and a
    "1 grain to the pool, the rest to me" coinbase would also have passed a
    naive any-output check.
    """
    if not raw_hex or POOL_ADDR is None:
        return False
    try:
        raw = bytes.fromhex(raw_hex)
    except (TypeError, ValueError):
        return False
    try:
        pos = 85  # fixed-size block header (1 + 32 + 32 + 8 + 4 + 8)
        ntx, pos = _read_leb128(raw, pos)
        if ntx < 1:
            return False
        if raw[pos] != 1:  # coinbase tx flag
            return False
        pos += 1
        _height, pos = _read_leb128(raw, pos)
        nout, pos = _read_leb128(raw, pos)
        if nout < 1 or nout > 64:
            return False
        want_ver, want_hash = POOL_ADDR
        total = 0
        for _ in range(nout):
            out_ver = raw[pos]
            out_hash = raw[pos + 1:pos + 33]
            pos += 33
            amount, pos = _read_leb128(raw, pos)
            if len(out_hash) != 32 or out_ver != want_ver or out_hash != want_hash:
                return False
            total += amount
        return total >= BLOCK_REWARD_GRAINS
    except (IndexError, ValueError):
        return False


def _pool_coinbase_in(raw_hex):
    """True when this raw block's coinbase pays POOL_ADDRESS (strict parse)."""
    return _coinbase_pays_pool(raw_hex)


def queue_pending_credit(height, block_hash, finder, block_id, error, block_ts=None):
    try:
        ts = int(time.time())
        queued_ts = int(block_ts) if block_ts else ts
        with DB_LOCK, db() as c:
            c.execute(
                "INSERT OR REPLACE INTO pending_credits(height, hash, finder, block_id, block_ts, error, ts) "
                "VALUES(?,?,?,?,?,?,?)",
                (int(height), block_hash, finder, block_id, queued_ts, str(error)[:300], ts),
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
        canonical = str(blk.get("hash") or "").lower() or None
        with DB_LOCK, db() as c:
            existing = c.execute(
                "SELECT block_id FROM blocks WHERE height=?", (h,)
            ).fetchone()
        if existing:
            existing_id = str(existing["block_id"] or "").lower()
            if not canonical:
                continue
            if not existing_id:
                # Legacy/pre-migration rows have no canonical block identifier.
                # blocks.hash is the RandomX PoW, not the node's BLAKE3 id, so
                # it cannot be used to prove which chain block this row belongs
                # to.  Never guess: an automatic backfill could turn an old
                # orphan's unpaid credits into a payable block.
                log.error(
                    "reconcile: block %s has an empty block_id; manual reconciliation required "
                    "(paid/assigned credits are preserved; no automatic backfill)",
                    h,
                )
                continue
            if existing_id == canonical:
                continue
            # A reorg replaced this height. Reverse only the old block's
            # unlocked credits; paid/assigned credits are never rewritten.
            # If anything is kept, leave the old row in place and require a
            # human, because deleting a paid block would make accounting
            # ambiguous.
            res = flag_orphan(h, reason="reorg replacement")
            if res["kept"]:
                log.error("reconcile: height %s replaced by %s but %s credit(s) kept; manual review",
                          h, canonical[:16], res["kept"])
                continue
            with DB_LOCK, db() as c:
                c.execute("DELETE FROM blocks WHERE height=?", (h,))
            log.warning("reconcile: height %s replaced (%s -> %s); old unlocked credits reversed",
                        h, existing_id[:16], canonical[:16])
        ts = int(blk.get("timestamp") or time.time())
        block_id = canonical
        try:
            if credit_block(h, block_id or "", POOL_ADDRESS, block_id, block_ts=ts):
                credited += 1
                log.warning("reconcile: credited missing pool block %s found on chain", h)
        except Exception as e:
            log.exception("reconcile: credit for block %s failed: %s", h, e)
            # Do not advance past a failed height: a transient DB lock must
            # not make the block permanently invisible once it leaves the
            # safety window. Next loop resumes at h-1 and retries h.
            set_meta("reconcile_height", max(0, h - 1))
            return credited
    set_meta("reconcile_height", end)
    return credited


def flag_orphan(height, reason="reorg"):
    """Mark a block orphan and reverse its still-unpaid credits.

    blocks.orphan is the only signal the payout path trusts and nothing else
    writes it, so a reorg has to persist it here. Credits already paid or
    parked on a payout run are never rewritten (that is a pool-side loss);
    the block is still flagged and `kept` reports how many rows were left.
    """
    height = int(height)
    out = {"height": height, "flag": False, "removed": 0, "grains": 0, "kept": 0}
    with DB_LOCK, db() as c:
        if not c.execute("SELECT 1 FROM blocks WHERE height=?", (height,)).fetchone():
            out["reason"] = "no-block"
            return out
        c.execute("UPDATE blocks SET orphan=1 WHERE height=? AND COALESCE(orphan,0)=0", (height,))
        out["flag"] = True
        rows = c.execute(
            "SELECT id, address, grains, paid, payout_run_id FROM credits WHERE block_height=?",
            (height,),
        ).fetchall()
        # Reverse every still-unlocked credit. A paid or run-assigned credit
        # must stay untouched (the wallet may already have paid it), but that
        # must not block reversal of the *other*, unpaid credits from the same
        # orphan block. The old early return left those liabilities stuck
        # forever because the payout path excludes orphan blocks.
        for r in rows:
            if int(r["paid"] or 0) or r["payout_run_id"] is not None:
                out["kept"] += 1
                continue
            bal = c.execute("SELECT grains FROM balances WHERE address=?", (r["address"],)).fetchone()
            if not bal or int(bal["grains"]) < int(r["grains"]):
                out["kept"] += 1
                log.error("orphan: height %s credit %s exceeds balance; keeping it for manual review",
                          height, r["id"])
                continue
            c.execute("DELETE FROM credits WHERE id=?", (r["id"],))
            c.execute("UPDATE balances SET grains=grains-? WHERE address=?", (int(r["grains"]), r["address"]))
            out["removed"] += 1
            out["grains"] += int(r["grains"])
        if out["removed"] == 0 and out["kept"] == 0:
            # Orphan with no credit rows at all: zero the display-only
            # credited column so it cannot look like an unpaid liability.
            c.execute("UPDATE blocks SET credited=0 WHERE height=? AND COALESCE(orphan,0)=1 AND credited>0",
                      (height,))
        if out["grains"]:
            # Display/accounting column only; the money invariant is credits vs
            # balances, but leaving this at the original amount makes a reorged
            # block look fully credited on the dashboard.
            c.execute("UPDATE blocks SET credited=MAX(0, credited-?) WHERE height=?",
                      (int(out["grains"]), height))
        if out["kept"]:
            out["reason"] = "some credits kept (paid/assigned/inconsistent balance)"
            log.error("orphan: height %s kept %s credit(s); removed %s unlocked credit(s)",
                      height, out["kept"], out["removed"])
    log.warning("orphan: height %s flagged (%s), removed %s credit(s) / %s grains",
                height, reason, out["removed"], out["grains"])
    return out


def reconcile_orphans_once():
    """Persist orphan flags for DB blocks the node's header chain replaced."""
    try:
        tip = int(node_rpc("info", {}).get("height") or 0)
    except Exception as e:
        log.warning("orphan scan: info failed: %s", e)
        return 0
    if tip <= 0:
        return 0
    floor = max(1, tip - ORPHAN_SCAN_BLOCKS)
    with DB_LOCK, db() as c:
        rows = c.execute(
            "SELECT height, block_id FROM blocks WHERE height>=? AND block_id IS NOT NULL "
            "AND block_id<>'' AND COALESCE(orphan,0)=0 ORDER BY height",
            (floor,),
        ).fetchall()
    if not rows:
        return 0
    stored = {int(r["height"]): str(r["block_id"]).lower() for r in rows}
    lo, hi = min(stored), max(stored)
    try:
        res = node_rpc("get_headers", {"from_height": lo, "count": hi - lo + 1})
    except Exception as e:
        log.warning("orphan scan: get_headers failed: %s", e)
        return 0
    chain = {
        int(h.get("height", lo + i)): str(h.get("hash") or "").lower()
        for i, h in enumerate(res.get("headers") or [])
    }
    flagged = 0
    for h, stored_id in stored.items():
        canonical = chain.get(h) or ""
        if canonical and canonical != stored_id:
            flag_orphan(h)
            flagged += 1
    return flagged


def reconcile_thread():
    while True:
        try:
            reconcile_pending_credits()
            o = reconcile_orphans_once()
            if o:
                log.warning("reconcile flagged %s orphan block(s)", o)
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


def handle_submit_block(params, ip=None, share_work=None):
    block_hex = params.get("block_hex")
    miner_addr = params.get("address")
    if not isinstance(miner_addr, str) or not valid_addr(miner_addr):
        raise RuntimeError("missing or invalid address")
    if not isinstance(block_hex, str) or len(block_hex) < 170:
        raise RuntimeError("missing or short block_hex")
    if len(block_hex) > 2_200_000:
        raise RuntimeError("block_hex too large")
    prev = block_hex[2:66].lower()
    meta = template_for_prev(prev)
    if meta is None:
        # Never score work for a template we did not hand out. The old fallback
        # re-read a fresh template and attributed this share to the *current*
        # height/seed/target, which mis-recorded height and let anyone trigger
        # one node RPC per bogus submission.
        raise RuntimeError("unknown template (stale prev_hash); request a new template")
    height = meta.get("height")
    seed = meta.get("seed")
    expected_bits = meta.get("target_bits")
    if not seed:
        raise RuntimeError("no seed for template")
    if expected_bits is None:
        raise RuntimeError("no target bits for template")
    # Cheap rejection before launching the expensive RandomX verifier.
    if not _coinbase_pays_pool(block_hex):
        log.warning("rejected submission from %s: coinbase does not pay pool address", miner_addr)
        raise RuntimeError("coinbase does not pay the pool address")
    out = VERIFIER.verify(block_hex, seed, height)
    if int(out.get("target_bits") or -1) != int(expected_bits):
        # The verifier derives its share target from the submitted header. If
        # the header target differs from the pool template, a miner could
        # submit a fake easy-target "share" outside the pool's share target.
        raise RuntimeError("target bits mismatch")
    hash_hex = out["hash"]
    block_id = str(out.get("block_hash") or "").lower() or None
    work = float(share_work) if share_work is not None else work_for_target(share_target_for(int(expected_bits)))
    if out.get("network"):
        try:
            res = node_rpc("submit_block", {"block_hex": block_hex})
        except Exception as e:
            log.warning("node rejected block %s: %s", hash_hex[:16], e)
            record_share(miner_addr, height, work, hash_hex, False, ip)
            return {"block": False, "share": True, "height": height, "hash": hash_hex, "error": str(e)}
        h = res.get("height", height)
        block_ts = None
        try:
            blk = node_rpc("get_block", {"height": h})
            block_ts = int(blk.get("timestamp") or 0) or None
        except Exception:
            block_ts = None
        try:
            record_share(miner_addr, h, work, hash_hex, True, ip, ts=block_ts)
            credit_block(h, hash_hex, miner_addr, block_id, block_ts=block_ts)
        except Exception as e:
            # The node already accepted the block: it is on chain and the
            # reward is in our wallet. Never let the credit vanish because the
            # DB was locked or the process was interrupted mid-write; queue a
            # marker the reconciler retries, and still report the block.
            log.exception("block %s accepted by node but credit failed: %s", h, e)
            queue_pending_credit(h, hash_hex, miner_addr, block_id, e, block_ts=block_ts)
            return {"block": True, "height": h, "hash": hash_hex, "credited": False, "error": str(e)}
        return {"block": True, "height": h, "hash": hash_hex, "became_tip": res.get("became_tip", False)}
    # `xsl-verify` currently hard-codes a 256x share target (its output
    # `share` flag and `share_target`), while this pool now uses
    # SHARE_MULTIPLIER.  Do not trust that flag for non-network shares:
    # accept any hash at or below the pool's own share target, using the
    # hash the verifier already validated against the header.
    if int(hash_hex, 16) <= share_target_for(int(expected_bits)):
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
    m = None
    for line in p.stdout.splitlines():
        if line.strip().startswith("spendable:"):
            m = re.search(r"\((\d+)\s+grains", line)
            if m:
                break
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
        total_credits = sum(int(r["g"] or 0) for r in rows)
        expected_total = int(run["total_grains"] or 0)
        if not rows or total_credits != expected_total:
            err = ("finalize invariant failed: credits=%s run_total=%s; "
                   "manual reconciliation required" % (total_credits, expected_total))
            c.execute("UPDATE payout_runs SET status='uncertain', error=? WHERE id=?",
                      (err[:300], run_id))
            log.error("payout run %s %s", run_id, err)
            return
        for r in rows:
            bal = c.execute("SELECT grains FROM balances WHERE address=?",
                            (r["address"],)).fetchone()
            if not bal or int(bal["grains"]) < int(r["g"]):
                err = ("finalize balance invariant failed for %s: credit=%s balance=%s; "
                       "manual reconciliation required" % (
                           r["address"], r["g"], None if not bal else bal["grains"]))
                c.execute("UPDATE payout_runs SET status='uncertain', error=? WHERE id=?",
                          (err[:300], run_id))
                log.error("payout run %s %s", run_id, err)
                return
        for r in rows:
            c.execute(
                "UPDATE credits SET paid=1 WHERE payout_run_id=? AND address=? AND paid=0",
                (run_id, r["address"]),
            )
            c.execute("UPDATE balances SET grains=grains-? WHERE address=?",
                      (r["g"], r["address"]))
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
        scan_error = False
        for h in range(max(1, int(start) - 1), int(height) + 1):
            try:
                block = node_rpc("get_block", {"height": h})
            except Exception:
                scan_error = True
                continue
            if txid in (block.get("txids") or []):
                found = h
                break
        if found is not None:
            confirmations = int(height) - int(found) + 1
            needed = max(1, int(PAYOUT_CONFIRM_BLOCKS))
            if confirmations >= needed:
                _finalize_run(run["id"], found)
            else:
                log.info(
                    "payout run %s found at height %s: %s/%s confirmations; waiting",
                    run["id"], found, confirmations, needed,
                )
            continue
        if scan_error:
            # An RPC failure is not evidence that the tx disappeared. Leave the
            # run broadcast and retry; an uncertain run needs a human.
            log.warning("payout run %s: block scan incomplete; deferring finalization", run["id"])
            continue
        if int(height) - int(start) >= PAYOUT_CONFIRM_BLOCKS:
            try:
                tx = node_rpc("get_tx", {"txid": txid})
            except Exception as e:
                # A failed get_tx is also not proof of absence.
                log.warning("payout run %s: get_tx failed (%s); deferring", run["id"], e)
                continue
            if not tx:
                _fail_run(run["id"], "tx not found in blocks or mempool after confirmation window; manual reconciliation required", False)
            elif int(height) - int(start) >= PAYOUT_CONFIRM_BLOCKS * 2:
                _fail_run(run["id"], "tx still unmined after twice the confirmation window; manual reconciliation required", False)
            else:
                log.warning("payout run %s still unmined after %s blocks (tx in mempool)",
                            run["id"], int(height) - int(start))


def payout_once():
    finalize_payout_runs()
    # A send can succeed and then the DB update setting status='broadcast' can
    # fail (lock/IO). On the next payout, turn that leftover prepared run into
    # uncertain rather than leaving its credits assigned forever.
    reconcile_payout_runs()
    net = network_stats()
    height = net.get("height")
    if not height:
        log.warning("payout: no network height; skipping")
        return
    with DB_LOCK, db() as c:
        credit_rows = c.execute(
            "SELECT id, address, grains, block_height FROM credits "
            "WHERE paid=0 AND payout_run_id IS NULL AND block_height IS NOT NULL "
            "AND mature_height<=? AND grains>0 ORDER BY id",
            (int(height),),
        ).fetchall()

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
        bad_heights = set()
        for h in heights:
            stored_id = stored.get(h)
            if not stored_id:
                log.error("payout: block %s has no stored block_id; excluding its credits", h)
                bad_heights.add(h)
                continue
            try:
                res = node_rpc("get_headers", {"from_height": h, "count": 1})
                headers = res.get("headers") or []
                block = headers[0] if headers else {}
            except Exception as e:
                log.warning("payout: canonical check failed at height %s: %s", h, e)
                return
            canonical = str(block.get("hash") or "").lower()
            if not canonical:
                log.error("payout: no header returned for height %s; aborting payout", h)
                return
            if canonical != stored_id:
                log.error(
                    "payout: block %s is no longer canonical (stored_id=%s chain=%s); "
                    "flagging orphan and excluding its credits",
                    h, stored_id, canonical,
                )
                try:
                    flag_orphan(h)
                except Exception as e:
                    log.exception("payout: flag_orphan(%s) failed: %s", h, e)
                    return
                bad_heights.add(h)
                continue
        if bad_heights:
            credit_rows = [r for r in credit_rows if int(r["block_height"]) not in bad_heights]
            if not credit_rows:
                log.warning("payout: all mature credits were on orphan heights %s; nothing to pay",
                            sorted(bad_heights))
                return
    # Read balances only after orphan/canonical filtering.  The previous
    # implementation snapshotted balances first; a concurrent flag_orphan()
    # could then remove a selected credit/balance before the batch was bound,
    # leaving a payout run that had to be manually reconciled as uncertain.
    with DB_LOCK, db() as c:
        balances = {
            r["address"]: int(r["grains"])
            for r in c.execute("SELECT address, grains FROM balances").fetchall()
        }
    try:
        spendable = spendable_grains()
    except Exception as e:
        log.warning("payout: balance query failed: %s", e)
        return
    budget = max(0, int(spendable) - PAYOUT_FEE_RESERVE_GRAINS)
    liab = sum(int(v) for v in balances.values())
    log.info(
        "payout: wallet spendable=%s, liabilities(balances)=%s, pool keep≈%s",
        spendable, liab, max(0, int(spendable) - liab - PAYOUT_FEE_RESERVE_GRAINS),
    )
    groups = {}
    for r in credit_rows:
        addr = r["address"]
        if not valid_addr(addr):
            log.warning("payout: invalid credit address %r id=%s; skipping", addr, r["id"])
            continue
        g = groups.setdefault(addr, {"grains": 0, "ids": []})
        g["grains"] += int(r["grains"])
        g["ids"].append(int(r["id"]))
    selected = []
    spent = 0
    for addr, g in groups.items():
        if g["grains"] < MIN_PAYOUT_GRAINS:
            continue
        if spent + g["grains"] > budget:
            continue
        if balances.get(addr, 0) < g["grains"]:
            log.error(
                "payout: balance mismatch for %s (credits %s > balance %s); aborting",
                addr, g["grains"], balances.get(addr, 0),
            )
            return
        selected.append({"address": addr, "grains": g["grains"], "ids": g["ids"]})
        spent += g["grains"]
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
            # Re-check the selected credits and their balance while holding the
            # same DB lock that assigns them.  Moving the balance snapshot after
            # orphan filtering narrowed the race, but did not close the window:
            # flag_orphan() can still remove an unassigned credit between the
            # snapshot and this transaction.  Once these credits carry the
            # payout_run_id, flag_orphan() deliberately keeps them.
            stale = None
            for r in batch:
                ph = ",".join("?" for _ in r["ids"])
                row = c.execute(
                    "SELECT COALESCE(SUM(grains),0) AS g, COUNT(*) AS n "
                    "FROM credits WHERE id IN (%s) AND payout_run_id IS NULL" % ph,
                    r["ids"],
                ).fetchone()
                bal = c.execute(
                    "SELECT grains FROM balances WHERE address=?", (r["address"],)
                ).fetchone()
                if (int(row["g"] or 0) != int(r["grains"])
                        or int(row["n"] or 0) != len(r["ids"])
                        or not bal or int(bal["grains"]) < int(r["grains"])):
                    stale = r
                    break
            if stale is not None:
                log.error(
                    "payout: credit/balance changed for %s before assignment "
                    "(credits %s, balance %s); deferring this batch",
                    stale["address"], stale["grains"],
                    (bal["grains"] if bal else None),
                )
                continue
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
            assigned = c.execute(
                "SELECT COALESCE(SUM(grains),0) AS g, COUNT(*) AS n FROM credits "
                "WHERE payout_run_id=? AND paid=0", (run_id,),
            ).fetchone()
            expected_n = sum(len(r["ids"]) for r in batch)
            if int(assigned["g"] or 0) != int(total) or int(assigned["n"] or 0) != expected_n:
                err = ("credit assignment invariant failed: assigned=%s/%s expected=%s/%s"
                       % (assigned["g"], assigned["n"], total, expected_n))
                c.execute("UPDATE payout_runs SET status='uncertain', error=? WHERE id=?",
                          (err[:300], run_id))
        if int(assigned["g"] or 0) != int(total) or int(assigned["n"] or 0) != expected_n:
            log.error("payout run %s: %s; not sending", run_id, err)
            continue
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
RATE_PER_10S = int(os.environ.get("XSL_RATE_PER_10S", "300"))

# submit_block is the expensive path (one RandomX verification per call).
# Give it its own, much smaller per-IP window so a public caller cannot
# drown the single-threaded verifier with template-coinbase rehashes.
SUBMIT_RATE = {}
SUBMIT_RATE_LOCK = threading.Lock()
SUBMIT_PER_10S = int(os.environ.get("XSL_SUBMIT_PER_10S", "20"))


def submit_ok(ip):
    now = time.time()
    with SUBMIT_RATE_LOCK:
        if len(SUBMIT_RATE) > 4096:
            for key, (win, _count) in list(SUBMIT_RATE.items()):
                if now - win > 60:
                    SUBMIT_RATE.pop(key, None)
        win, count = SUBMIT_RATE.get(ip, (now, 0))
        if now - win > 10:
            SUBMIT_RATE[ip] = (now, 1)
            return True
        if count >= SUBMIT_PER_10S:
            return False
        SUBMIT_RATE[ip] = (win, count + 1)
        return True


def sanitize_err(e):
    """Short error for API responses, with local filesystem paths scrubbed."""
    msg = str(e) or "unknown error"
    for p in (COOKIE_PATH, DB_PATH, WALLET, WALLET_PASS_FILE, DATA_DIR, BASE):
        if p:
            msg = msg.replace(p, "***")
    return msg[:200]


def record_reject(address, reason):
    """Persist a legacy-RPC rejection so rejection stats cover both miners."""
    try:
        with DB_LOCK, db() as c:
            c.execute(
                "INSERT INTO share_rejects(ts, address, worker, reason) VALUES(?,?,?,?)",
                (int(time.time()), str(address or "")[:200], None, sanitize_err(reason)),
            )
    except Exception:
        pass


def rate_ok(ip):
    # Limit every caller, loopback included. The old blanket bypass for
    # 127.0.0.1 meant any request that reached the handler through local nginx
    # (or anything else on the box) skipped the limit entirely; the real client
    # IP is already recovered by _client_ip() from X-Real-IP on trusted proxies.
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
        if count >= RATE_PER_10S:
            return False
        RATE[ip] = (win, count + 1)
        return True


def observed_hashrate(work_1h, first_1h, work_window, now):
    """Estimate H/s from work over the observed span, not a fixed 600 s.

    A slow miner can submit one share every 10-20 minutes; dividing the last
    hour's work by a fixed 600 s both hides that miner at 0 H/s and inflates
    anyone who just started.  Use the actual span inside the last hour, with a
    10-minute floor and a 1-hour ceiling.  If the last hour is empty, decay to
    the PPLNS window's average so a stopped miner falls to 0 only after their
    shares leave the paying window.
    """
    try:
        work_1h = float(work_1h or 0.0)
        work_window = float(work_window or 0.0)
        first_1h = int(first_1h) if first_1h is not None else None
    except (TypeError, ValueError):
        return 0.0
    if work_1h > 0 and first_1h is not None:
        span = max(600.0, min(3600.0, float(now - first_1h)))
        return work_1h / span
    if work_window > 0:
        return work_window / float(PPLNS_WINDOW_SECS)
    return 0.0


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
        s1 = c.execute(
            "SELECT COUNT(*) AS n FROM shares WHERE address=? AND ts>=?",
            (addr, now - 3600),
        ).fetchone()
        w1 = c.execute(
            "SELECT COALESCE(SUM(work),0) AS w, MIN(ts) AS first_ts "
            "FROM shares WHERE address=? AND ts>=?",
            (addr, now - 3600),
        ).fetchone()
        w2 = c.execute(
            "SELECT COALESCE(SUM(work),0) AS w FROM shares WHERE address=? AND ts>=?",
            (addr, now - PPLNS_WINDOW_SECS),
        ).fetchone()
        workers = [dict(r) for r in c.execute(
            "SELECT worker, agent, reported_hps, accepted, rejected, first_seen, last_seen "
            "FROM workers WHERE address=? AND last_seen>=? "
            "ORDER BY last_seen DESC, reported_hps DESC",
            (addr, now - 86400),
        ).fetchall()]
        acc_w = {r["worker"]: dict(r) for r in c.execute(
            "SELECT worker, "
            "SUM(CASE WHEN ts>=? THEN 1 ELSE 0 END) AS a1h, "
            "SUM(CASE WHEN ts>=? THEN 1 ELSE 0 END) AS a24h "
            "FROM worker_shares WHERE address=? AND ts>=? GROUP BY worker",
            (now - 3600, now - 86400, addr, now - 86400),
        ).fetchall()}
        rej_w = {r["worker"]: dict(r) for r in c.execute(
            "SELECT worker, "
            "SUM(CASE WHEN ts>=? THEN 1 ELSE 0 END) AS r1h, "
            "SUM(CASE WHEN ts>=? THEN 1 ELSE 0 END) AS r24h "
            "FROM share_rejects WHERE address=? AND ts>=? GROUP BY worker",
            (now - 3600, now - 86400, addr, now - 86400),
        ).fetchall()}
        for w in workers:
            a = acc_w.get(w["worker"]) or {}
            rj = rej_w.get(w["worker"]) or {}
            w["accepted_1h"] = int(a.get("a1h") or 0)
            w["accepted_24h"] = int(a.get("a24h") or 0)
            w["rejected_1h"] = int(rj.get("r1h") or 0)
            w["rejected_24h"] = int(rj.get("r24h") or 0)
        active_workers = [w for w in workers if int(w.get("last_seen") or 0) >= now - WORKER_ONLINE_SECS]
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
    h_obs = observed_hashrate(w1["w"], w1["first_ts"], w2["w"], now)
    reported_hps = sum(float(w.get("reported_hps") or 0.0) for w in active_workers)
    return {
        "address": addr,
        "shares_1h": s1["n"],
        "shares_total": total["n"],
        "shares_24h": s24["n"],
        "hashrate_10m": h_obs,
        "hashrate_observed": h_obs,
        "hashrate_24h": (s24["w"] or 0.0) / 86400.0,
        "devices_24h": len(workers),
        "workers": workers,
        "workers_online": len(active_workers),
        "reported_hps": reported_hps,
        # Keep the API shape identical to stats_json()'s top-miner rows.
        "hashrate_display": reported_hps if reported_hps > 0 else h_obs,
        "rejected_total": sum(int(w.get("rejected") or 0) for w in workers),
        "pending_grains": bal["grains"] if bal else 0,
        "paid_grains": paid["g"] or 0,
        "blocks_found": blocks["n"],
        "last_seen": m["last_seen"],
        "recent_shares": recent,
    }


NET_CACHE = {"ts": 0, "height": None, "hashrate_hs": 0.0, "target_bits": 0}
NET_HASH_WINDOW = 15  # mean solve time of the last N blocks (explorer basis)
NET_LOCK = threading.Lock()
BLOCK_STATUS_CACHE = {"ts": 0.0, "key": None, "headers": {}}
BLOCK_STATUS_LOCK = threading.Lock()
HEADER_RANGE_MAX = 2000        # node caps one get_headers reply here (scruple chain.rs MAX_HEADERS_RANGE)
HEADER_STATUS_MAX_CHUNKS = 8   # at most 8 pages (16,000 heights) per stats refresh
HISTORY_INTERVAL_SECS = 60
HISTORY_KEEP_SECS = 7 * 86400


def network_stats():
    now = time.time()
    with NET_LOCK:
        if now - NET_CACHE["ts"] < 60 and NET_CACHE["height"] is not None:
            return dict(NET_CACHE)
    try:
        info = node_rpc("info", {})
        tpl = node_rpc("get_block_template", {"address": POOL_ADDRESS})
        bits = int(tpl.get("target_bits_u32") or 0)
        target = bits_to_target(bits) if bits else 0
        work = (1 << 256) / target if target else 0.0
        # pools.scruple.money basis: expected work of the current difficulty
        # divided by the 5-minute target block time. (An earlier build divided
        # by the realized mean solve time of the last 15 blocks; that tracked
        # short lucky streaks and swung 8-27 MH/s hour to hour.)
        hashrate_hs = work / 300.0 if work else 0.0
        data = {
            "ts": now,
            "height": info.get("height") or tpl.get("height"),
            "hashrate_hs": hashrate_hs,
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


def get_headers_paged(lo, hi, max_chunks):
    """Header hashes for heights [lo, hi], newest page first.

    The node caps a single get_headers reply at MAX_HEADERS_RANGE (2000), so a
    request for a wider span silently stops before the newest heights and they
    render as "unverified". Page through the range instead, newest chunk first,
    so the latest blocks always resolve even if max_chunks is reached.
    """
    out = {}
    end = int(hi)
    lo = max(0, int(lo))
    chunks = 0
    while end >= lo and chunks < max_chunks:
        start = max(lo, end - (HEADER_RANGE_MAX - 1))
        res = node_rpc("get_headers", {"from_height": start, "count": end - start + 1})
        headers = res.get("headers") or []
        chunks += 1
        if not headers:
            break
        chunk_min = None
        for i, header in enumerate(headers):
            h = int(header.get("height", start + i))
            out[h] = str(header.get("hash") or "").lower()
            if chunk_min is None or h < chunk_min:
                chunk_min = h
        if chunk_min is None or chunk_min > end:
            break
        end = chunk_min - 1
    return out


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
        lo, hi = min(heights), max(heights)
        try:
            by_height = get_headers_paged(lo, hi, HEADER_STATUS_MAX_CHUNKS)
            with BLOCK_STATUS_LOCK:
                BLOCK_STATUS_CACHE.update({"ts": now, "key": key, "headers": dict(by_height)})
        except Exception as e:
            by_height = {}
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
        hashrate_live = c.execute(
            "SELECT COALESCE(SUM(work),0) AS w FROM shares WHERE ts>=?", (now - 60,)
        ).fetchone()["w"] / 60.0
        hashrate_5m = c.execute(
            "SELECT COALESCE(SUM(work),0) AS w FROM shares WHERE ts>=?", (now - 300,)
        ).fetchone()["w"] / 300.0
        # Count only addresses that the miner table can actually show, so the
        # header number never disagrees with the rows. Online = share inside
        # the window, or (official client) a live worker heartbeat.
        miners_5m = c.execute(
            "SELECT COUNT(*) AS n FROM miners m WHERE m.shares>0 AND m.last_seen>=? "
            "AND (m.last_seen>=? OR EXISTS("
            "SELECT 1 FROM workers w WHERE w.address=m.address AND w.last_seen>=?))",
            (now - MINER_LIST_WINDOW_SECS, now - 300, now - WORKER_ONLINE_SECS),
        ).fetchone()["n"]
        miners_online = c.execute(
            "SELECT COUNT(*) AS n FROM miners m WHERE m.shares>0 AND m.last_seen>=? "
            "AND (m.last_seen>=? OR EXISTS("
            "SELECT 1 FROM workers w WHERE w.address=m.address AND w.last_seen>=?))",
            (now - MINER_LIST_WINDOW_SECS, now - ONLINE_WINDOW_SECS, now - WORKER_ONLINE_SECS),
        ).fetchone()["n"]
        miners_all = c.execute("SELECT COUNT(*) AS n FROM miners WHERE shares>0").fetchone()["n"]
        workers_5m = c.execute(
            "SELECT COUNT(*) AS n FROM workers WHERE last_seen>=?", (now - 300,)
        ).fetchone()["n"]
        workers_online = c.execute(
            "SELECT COUNT(*) AS n FROM workers WHERE last_seen>=?", (now - ONLINE_WINDOW_SECS,)
        ).fetchone()["n"]
        reported_hashrate = c.execute(
            "SELECT COALESCE(SUM(reported_hps),0) AS h FROM workers WHERE last_seen>=?",
            (now - WORKER_ONLINE_SECS,),
        ).fetchone()["h"]
        active_workers = {
            r["address"]: dict(r) for r in c.execute(
                "SELECT address, COUNT(*) AS workers_online, "
                "COALESCE(SUM(reported_hps),0) AS reported_hps, MAX(last_seen) AS last_worker_seen "
                "FROM workers WHERE last_seen>=? GROUP BY address",
                (now - WORKER_ONLINE_SECS,),
            ).fetchall()
        }
        accepted_1h = c.execute(
            "SELECT COUNT(*) AS n FROM shares WHERE ts>=?", (now - 3600,)
        ).fetchone()["n"]
        rejected_1h = c.execute(
            "SELECT COUNT(*) AS n FROM share_rejects WHERE ts>=?", (now - 3600,)
        ).fetchone()["n"]
        shares_total = c.execute("SELECT COUNT(*) AS n FROM shares").fetchone()["n"]
        shares_24h = c.execute(
            "SELECT COUNT(*) AS n FROM shares WHERE ts>=?", (now - 86400,)
        ).fetchone()["n"]
        share_windows = {r["address"]: dict(r) for r in c.execute(
            "SELECT address, SUM(CASE WHEN ts>=? THEN 1 ELSE 0 END) AS s1h, "
            "SUM(CASE WHEN ts>=? THEN 1 ELSE 0 END) AS s24h "
            "FROM shares WHERE ts>=? GROUP BY address",
            (now - 3600, now - 86400, now - 86400),
        ).fetchall()}
        blocks_total = c.execute("SELECT COUNT(*) AS n FROM blocks").fetchone()["n"]
        blocks_orphans = c.execute("SELECT COUNT(*) AS n FROM blocks WHERE COALESCE(orphan,0)=1").fetchone()["n"]
        pending = c.execute("SELECT COALESCE(SUM(grains),0) AS g FROM balances").fetchone()["g"]
        last_block = c.execute("SELECT height, hash, block_id, orphan, ts, credited FROM blocks ORDER BY height DESC LIMIT 1").fetchone()
        recent_blocks = [dict(r) for r in c.execute(
            "SELECT height, hash, block_id, orphan, finder, ts, credited, round_work, expected_work, effort_pct FROM blocks "
            "ORDER BY height DESC LIMIT ?", (RECENT_BLOCKS_LIMIT,)
        ).fetchall()]
        top = [dict(r) for r in c.execute(
            "SELECT m.address, m.shares, m.work, m.last_seen, m.first_seen, "
            "COALESCE((SELECT SUM(s.work) FROM shares s WHERE s.address=m.address AND s.ts>=?),0) AS work_1h, "
            "(SELECT MIN(s.ts) FROM shares s WHERE s.address=m.address AND s.ts>=?) AS first_1h, "
            "COALESCE((SELECT SUM(s.work) FROM shares s WHERE s.address=m.address AND s.ts>=?),0) AS work_window "
            "FROM miners m WHERE m.last_seen>=? AND m.shares>0",
            (now - 3600, now - 3600, now - PPLNS_WINDOW_SECS, now - MINER_LIST_WINDOW_SECS),
        ).fetchall()]
        for m in top:
            # Address total: prefer the official client's reported HPS; fall back
            # to accepted work over the observed hour for legacy RPC miners.
            m["hashrate_observed"] = observed_hashrate(
                m.get("work_1h"), m.get("first_1h"), m.get("work_window"), now
            )
            m["hashrate_10m"] = m["hashrate_observed"]
            w = active_workers.get(m["address"]) or {}
            m["workers_online"] = int(w.get("workers_online") or 0)
            m["reported_hps"] = float(w.get("reported_hps") or 0.0)
            m["hashrate_display"] = m["reported_hps"] if m["reported_hps"] > 0 else m["hashrate_10m"]
            m["hashrate_est"] = m["hashrate_display"]
            wnd = share_windows.get(m["address"]) or {}
            m["shares_1h"] = int(wnd.get("s1h") or 0)
            m["shares_24h"] = int(wnd.get("s24h") or 0)
            # A live worker heartbeat (official client, <=120 s) means the
            # miner is connected even if it has not found a share recently.
            # Legacy RPC miners keep the 30-minute share window fallback.
            m["online"] = bool(w) or int(m.get("last_seen") or 0) >= now - ONLINE_WINDOW_SECS
        # Biggest miner first; the displayed column must be the sort key.
        top.sort(key=lambda m: (m["hashrate_display"], int(m.get("last_seen") or 0)), reverse=True)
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
        "hashrate_60s": hashrate_live,
        "hashrate_5m": hashrate_5m,
        "reported_hashrate_hs": reported_hashrate,
        "workers_online_5m": workers_5m,
        "workers_online_30m": workers_online,
        "share_accepts_1h": accepted_1h,
        "share_rejects_1h": rejected_1h,
        "rejection_rate_1h": (rejected_1h / (accepted_1h + rejected_1h)) if (accepted_1h + rejected_1h) else 0.0,
        "miners_online_5m": miners_5m,
        "miners_online_30m": miners_online,
        "miners_online_window_min": ONLINE_WINDOW_SECS // 60,
        "miners_total": miners_all,
        "shares_1h": accepted_1h,
        "shares_24h": shares_24h,
        "shares_total": shares_total,
        "blocks_total": blocks_total,
        "blocks_orphans": blocks_orphans,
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
        miners += f"<tr><td>{a[:18]}…</td><td>{m.get('shares_24h', m['shares'])}</td><td>{fmt_hs(m.get('hashrate_est') or 0)}</td><td>{time.strftime('%H:%M', time.localtime(m['last_seen']))}</td></tr>"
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
<div class="sub">0% fee · share diff 1/{st['share_multiplier']} · PPLNS {st['pplns_window_hours']}h · payouts every {st['payout_interval_hours']}h · min {st['min_payout_xsl']:.8f} XSL</div>
<div class="grid">
<div class="card"><div class="k">Pool hashrate (10m)</div><div class="v">{fmt_hs(st['hashrate_hs'])}</div></div>
<div class="card"><div class="k">Miners online (5m)</div><div class="v">{st['miners_online_5m']}</div></div>
<div class="card"><div class="k">Blocks found</div><div class="v">{st['blocks_total']}</div></div>
<div class="card"><div class="k">Pending payouts</div><div class="v">{st['pending_grains']/1e8:.6f} XSL</div></div>
<div class="card"><div class="k">Shares (24h)</div><div class="v">{st.get('shares_24h', st['shares_total'])}</div></div>
</div>
<div class="card"><div class="k">Pool address</div><div style="margin-top:6px"><code>{html.escape(st['address'])}</code></div>
<div class="k" style="margin-top:10px">Miner download (official v0.1.1: Linux x86_64 / Windows x86_64)</div>
<div style="margin-top:4px"><a href="miner" style="color:#58a6ff">scruple-pool-miner-linux-x86_64.tar.gz</a> · <a href="miner-windows" style="color:#58a6ff">scruple-pool-miner-windows-x86_64.zip</a></div>
<div class="k" style="margin-top:10px">Miner command (use a fixed `--to` address, not `--wallet`)</div>
<div style="margin-top:4px"><code>./scruple mine --network mainnet --pool wss://pool.argonpool.com/ws --worker myrig --to &lt;YOUR_XSL_ADDRESS&gt; --threads N --full-mem</code></div></div>
<h2>Recent blocks</h2><table><tr><th>Height</th><th>Hash</th><th>Credited</th><th>Time</th></tr>{rows or '<tr><td colspan=4>No blocks yet</td></tr>'}</table>
<h2>Miners</h2><table><tr><th>Address</th><th>Shares 24h</th><th>Est. H/s</th><th>Last seen</th></tr>{miners or '<tr><td colspan=4>No miners yet</td></tr>'}</table>
<h2>Recent payouts</h2><table><tr><th>Address</th><th>XSL</th><th>Txid</th><th>Time</th></tr>{pays or '<tr><td colspan=4>No payouts yet</td></tr>'}</table>
<div class="sub">Pool endpoint: <code>wss://pool.argonpool.com/ws</code> (legacy RPC <code>https://pool.argonpool.com:80</code> still accepted)</div>
</div><script src="https://argonpool.com/rail.js" defer></script></body></html>"""


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with a hard cap on concurrent worker threads."""

    max_workers = 64
    # Slow handshakes / idle keep-alive connections from one address must not
    # be able to occupy every worker. The default leaves room for the local
    # nginx proxy and a NATed group while still raising the bar for a
    # single-source slowloris.
    max_per_ip = int(os.environ.get("XSL_MAX_CONN_PER_IP", "32"))

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(self.max_workers)
        self._ip_active = {}
        self._ip_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def _release_ip(self, ip):
        with self._ip_lock:
            n = self._ip_active.get(ip, 0) - 1
            if n <= 0:
                self._ip_active.pop(ip, None)
            else:
                self._ip_active[ip] = n

    def process_request(self, request, client_address):
        ip = client_address[0]
        # HTTP requests from the site nginx arrive from loopback, not from the
        # miner's public address.  Applying the small per-miner cap to that one
        # loopback bucket throttles every site user together; use the global
        # worker cap for trusted proxies instead.
        limit = self.max_workers if ip in TRUSTED_PROXIES else self.max_per_ip
        with self._ip_lock:
            if self._ip_active.get(ip, 0) >= limit:
                request.close()
                return
            self._ip_active[ip] = self._ip_active.get(ip, 0) + 1
        if not self._slots.acquire(blocking=False):
            self._release_ip(ip)
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._release_ip(ip)
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()
            self._release_ip(client_address[0])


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
    timeout = 10

    def version_string(self):
        # Do not advertise the Python interpreter version to scanners.
        return self.server_version

    def _reject(self, code, body):
        # An unread request body must never be parsed as the next keep-alive
        # request; close the connection on every early rejection.
        self.close_connection = True
        return self._send(code, body)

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
        try:
            self.wfile.write(data)
        except OSError:
            # Covers ssl.SSLError, ConnectionResetError, BrokenPipeError and
            # other socket write failures without letting one client kill a
            # request thread with a traceback.
            self.close_connection = True

    def do_HEAD(self):
        path = self.path.split("?", 1)[0]
        if path in ("/miner", "/miner-windows"):
            f = MINER_TAR if path == "/miner" else MINER_WIN_ZIP
            if os.path.exists(f):
                name = ("scruple-pool-miner-linux-x86_64.tar.gz"
                        if path == "/miner" else
                        "scruple-pool-miner-windows-x86_64.zip")
                ctype = "application/gzip" if path == "/miner" else "application/zip"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
                self.send_header("Content-Length", str(os.path.getsize(f)))
                self.end_headers()
                return
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path in ("/health", "/healthz"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "11")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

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
        if path in ("/miner", "/miner-windows") and not dl_ok(self._client_ip() + ":" + path):
            return self._send(429, '{"ok":false,"error":"too many downloads, retry in 5s"}')
        if path == "/miner-windows":
            if os.path.exists(MINER_WIN_ZIP):
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="scruple-pool-miner-windows-x86_64.zip"')
                self.send_header("Content-Length", str(os.path.getsize(MINER_WIN_ZIP)))
                self.end_headers()
                with open(MINER_WIN_ZIP, "rb") as f:
                    _stream_to(f, self.wfile)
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
                    _stream_to(f, self.wfile)
                return
            return self._send(404, '{"ok":false,"error":"miner tarball missing"}')
        return self._send(404, '{"ok":false,"error":"not found"}')

    def do_POST(self):
        ip = self._client_ip()
        if not rate_ok(ip):
            return self._reject(429, '{"ok":false,"error":"rate limited"}')
        # The miner JSON-RPC client always posts to "/" (HTTP/1.1 request line).
        # Only that path is served: anything else used to hit the same dispatch
        # anyway, so a public client could trigger node RPCs on arbitrary URLs.
        if self.path.split("?", 1)[0] not in ("/", "/api/xsl", "/api/xsl/"):
            return self._reject(404, '{"ok":false,"error":"not found"}')
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._reject(400, '{"ok":false,"error":"bad content-length"}')
        if n <= 0 or n > 2_200_000:
            return self._reject(400, '{"ok":false,"error":"bad body size"}')
        raw = self.rfile.read(n)
        try:
            req = json.loads(raw.decode())
            method = req.get("method")
            params = req.get("params") or {}
        except Exception:
            return self._reject(400, json.dumps({"ok": False, "error": "bad json"}))
        if method == "submit_block" and not submit_ok(ip):
            return self._reject(429, json.dumps({"ok": False, "error": "submit rate limited"}))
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
            if method == "submit_block":
                addr = params.get("address") if isinstance(params, dict) else None
                if isinstance(addr, str) and addr:
                    record_reject(addr, e)
            return self._send(200, json.dumps({"ok": False, "error": sanitize_err(e)}))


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
        tls_srv = TLSThreadingHTTPServer((TLS_HOST, TLS_PORT), Handler)
        tls_srv.daemon_threads = True

        def _load_tls_context():
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(TLS_CERT, TLS_KEY)
            return ctx

        tls_srv.ssl_context = _load_tls_context()

        def _reload_tls(signum, frame):
            try:
                tls_srv.ssl_context = _load_tls_context()
                log.warning("TLS certificate reloaded via SIGHUP")
            except Exception as e:
                log.exception("TLS certificate reload failed; keeping old certificate: %s", e)

        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, _reload_tls)

        def serve_tls():
            while True:
                try:
                    tls_srv.serve_forever(poll_interval=0.5)
                    return
                except Exception:
                    log.exception("TLS listener stopped; restarting")
                    time.sleep(1)

        threading.Thread(target=serve_tls, daemon=True).start()
        log.info("TLS listener on %s:%s", TLS_HOST, TLS_PORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
