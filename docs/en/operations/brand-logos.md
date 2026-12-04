# Brand logos

A project logo has exactly one home, and no repository keeps a copy of it.
`brand-logos` is that rule as a build-time command: it hunts the logo down
before anything touches the network, refuses anything that is not a WebP
file, and locks the bytes that were embedded.

A project logo has exactly one home: `res/logos/<slug>.webp` in the
`celestia-island.github.io` repository. Repositories keep **no copy**. That rule
had no tool until now — one member kept a copy, another inlined an SVG, a third
drew its own geometry — so `brand-logos` is the rule as a command. It runs
during a build (see [Build](../guides/build.md)), finds the logo near the build **before** it goes to the network,
refuses anything that is not a WebP file, and locks what was embedded. Only the
build machine is aware of the hunt; the shipped artifact carries the bytes and
never asks again.

These examples need an **installed** `celestia-devtools` that already carries
the command — it lands with a release, and the build machine has to reinstall to
get it. Until then the installed binary answers
`error: unknown command 'brand-logos'` (exit `2`), and the development spelling
is `PYTHONPATH=src python3 -m celestia_devtools brand-logos …` (run from a
`celestia-devtools` checkout, where `src/` holds the package).

```bash
# --out /tmp/logos is outside every git repository, so nothing could commit the
# copy and the guard allows it; this repository does NOT ignore the default
# <repo_root>/brand/logos, so a consuming repo either ignores it or names --out
python3 -m celestia_devtools brand-logos fetch --out /tmp/logos arona celestia
python3 -m celestia_devtools brand-logos verify --out /tmp/logos arona celestia
python3 -m celestia_devtools brand-logos verify --out /tmp/logos --allow-unlocked arona  # a logo the lock does not list
```

**Both subcommands address the same directory**: `--out` defaults to
`<repo_root>/brand/logos` for `fetch` and `verify` alike, with `repo_root`
resolved the same way in both — `celestia_devtools.brand.logos`'s module
docstring is where that contract (and `--repo-root`'s precedence) is stated, so
a `fetch` from one subdirectory and a `verify` from another agree.

**Either subcommand refuses a tracked `--out`.** Two questions, in order: does
the index already carry anything under `--out` (a copy committed before
`.gitignore` learned the rule — tracked *and* matched by the ignore rule, the
state `git check-ignore` alone cannot see), and is `--out` ignored by git? The
first failing answer exits `1` before anything is written (and `verify` will not
certify such a copy). **`--allow-tracked` skips both questions**: with it a
tracked or an unignored `--out` is written to, because it is the explicit,
review-visible exception to "各仓不持副本" ("repositories keep no copy") — a migration build over a repository
that still carries an old copy can go green, and the flag in the recipe or
command line is what a reviewer sees. Without the flag the rule holds. The
guard follows the resolved `--out` alone — never the cwd and
never `--repo-root` — walking up from its nearest existing ancestor to the
repository that would receive the files. The first run, with `--out` not created
yet, is judged the same way and creates nothing first; outside every repository
there is nothing to commit, so the command says so once (naming where the walk
started only when `--out` does not exist yet).

Per slug, `fetch` tries in this order:

- `$CELESTIA_LOGOS_ROOT` — an explicit `celestia-island.github.io` checkout;
- a sibling checkout, found the same way `locate` finds siblings (a
  `_worktree/<repo>/<slug>` tree's siblings live under the workspace root);
- the network: the `main` raw URL the workspace ledger names for the family's
  logos,
  `https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/<slug>.webp`,
  through the same proxy cascade (`core/netproxy`) `release-audit` uses. Not
  the Pages host: `https://celestia-island.github.io/` redirects away from the
  site and answers `404` for every `/res/logos/*.webp`, while `main` carries
  them.

A sibling checkout that lacks *this* slug does not stop the hunt — that is
exactly the "没有对应资源" case the network backfills. Each slug's real source
(`sibling` / `network`) is printed and recorded; a sibling run also records the
**branch and head** it served from, and warns when that branch is not `main` or
when `res/logos/` carries uncommitted changes.

```console
$ celestia-devtools brand-logos fetch arona celestia --out /tmp/logos
ok arona sibling e83e2a1f884d 315760
ok celestia sibling 4f5c9efbcbda 25614
```

The line shape is `ok <slug> <source> <sha256 前 12 位> <bytes>` (the first 12
hex characters of the sha256); the two
numbers above are one real `--out /tmp/logos` sibling run on this machine and
will differ on another checkout.

**The default directory is not ignored for you.** `--out` defaults to
`<repo_root>/brand/logos`, and no repository ignores that path by itself — a
consuming repo must add it (or any other output directory) to its
`.gitignore`, or name a directory **its own** rules already ignore. This
repository ignores neither: `git check-ignore target` exits `1` and `.gitignore`
never names `target`, so `--out target/logos` here is refused like any other
unignored path. A directory outside every repository (`--out /tmp/logos`) needs
no rule at all: nothing could commit it. Without either, the guard refuses the
run, which is the point of the rule.

**Fail-closed content check.** The bytes must start with `RIFF` with `WEBP` at
offset 8, and be `0 < size <= --max-bytes` (`4 MiB` by default, well above the
family's largest logo at 892,162 bytes; override with `--max-bytes N`, which
both subcommands take). An HTML error page, an empty body, an oversized file or
a transport error fails that slug, naming it and its source — a build that
embeds a 404 page cannot go green. A `3xx` from the Pages host is followed
(urllib's redirect handler is on by default) and ends as an `HTTPError` named
per slug, so it never reaches the byte check; an HTML body that does reach the
check is refused as `not a RIFF container`.

**The lock** (`<out>/logos.lock.json`) records `file`, `sha256`, `bytes`,
`source` and `fetched_at` per slug. A second `fetch` is idempotent while the
file matches its entry; a file that disagrees with the lock is **drift** and
fails, and `--refresh` is the deliberate re-fetch that adopts the new bytes and
rewrites the entry. A lock that cannot be read, or that carries a schema this
command does not know, is a hard failure — never a quiet reset. `verify` is
the reader of that lock and never touches the network; a logo whose bytes
verify but which the lock does not list is a failure by default (the lock is
what makes drift detectable), and `--allow-unlocked` accepts it on its own
evidence — the case of a hand-placed copy before its first locked `fetch`.

**One writer at a time.** `fetch` holds an exclusive `flock` on
`<out>/.brand-logos.lock` across its write phase and `verify` holds a shared
one, so two builds sharing an `--out` cannot leave the logo and the lock
permanently disagreeing. That mutex file is never an entry of the lock's
contents.

Writes are atomic (temporary sibling + `os.replace`), so a failure never leaves
a half-written logo or a truncated lock, and the finished files get their
ordinary mode (`0644` minus the umask) instead of the temporary's `0600`. Every
line printed to stderr — tracebacks included — goes through one scrub: a
`scheme://user:pass@host` credential is masked in place and the sentence around
it survives. The command does **not** call `netproxy.redact()` (that helper
answers "what is this URL's host" and would truncate a sentence); proxy
*detection* still comes from `core/netproxy`.

A platform without `fcntl` runs unlocked and says so. Exit codes: `0` every slug
resolved, `1` any slug failed (each listed on stderr), `2` usage error, `3`
internal error (a traceback only under `--verbose` or
`CELESTIA_BRAND_LOGOS_DEBUG=1`).
