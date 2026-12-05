# Contributing

1. Open an issue describing the bug or feature.
2. Keep `pool.py` dependency-free (Python standard library only).
3. Never include wallet material, `.env`, node cookies, production hostnames,
   IP addresses or API keys in a pull request.
4. For miner changes, update the patches in `miner/patches/` against the
   official Scruple tag used by the build scripts, and test both Linux and
   Windows builds.
5. For frontend changes, test Chinese and English pages at desktop and mobile
   widths.
6. Run `python3 -m py_compile pool/pool.py` before opening a PR.
