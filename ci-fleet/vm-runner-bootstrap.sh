#!/usr/bin/env bash
# Idempotent post-revert bootstrap for the self-hosted CI VMs (node-ci-1..4).
#
# WHY THIS EXISTS
#   The CI VMs are stateless by design: when one misbehaves it is reverted to its
#   baseline snapshot (see the `ci-ops` skill). Anything hand-edited on the guest
#   is therefore lost on revert. Two pieces of guest state are load-bearing for
#   every Rust job and every cross-repo checkout, and both have broken in
#   production:
#
#   1. ~/.cargo/config.toml — the crates.io source. The fleet ran a source
#      replacement (TUNA, then rsproxy from 2026-11-01 when TUNA began
#      answering 403) until 2026-12-26, when rsproxy began flapping 504 and
#      the fleet went back to crates.io direct (crates.io is not blocked from
#      these nodes). A mirror is now opt-in: CARGO_MIRROR=rsproxy re-enables
#      the replacement for a session that needs it.
#
#   2. ~/.gitconfig url.<alias>.insteadOf — the org's internal linkage (see
#      celestia-devtools README / `npm/link_siblings.py`): github.com URLs are
#      rewritten onto `gh-ci-<repo>` SSH aliases so private org repos can be
#      cloned with per-repo deploy keys and no cross-repo PAT.
#      NOTE: `actions/checkout` overrides HOME, so a checkout of ANOTHER repo
#      misses ~/.ssh/config and cannot resolve the alias — cross-repo checkouts
#      must use a plain `git clone gh-ci-<repo>:celestia-island/<repo>.git`.
#
# Run as the runner user (lab) after a baseline revert, or as the last step of
# any VM provisioning. Safe to re-run: every change is compared before writing.
#
#   ./vm-runner-bootstrap.sh          # apply
#   ./vm-runner-bootstrap.sh --check  # report only, exit 1 if drift found

set -euo pipefail

REPOS=(akivili arona entelecheia evernight kei-wire shittim-chest)
# Empty = crates.io direct (the fleet default since 2026-12-26). Set to a
# known mirror name to bake a source replacement instead. Only `rsproxy` is
# known; any other name exits 2 rather than baking a mislabelled source.
CARGO_MIRROR_NAME="${CARGO_MIRROR:-}"
CARGO_MIRROR_URL="sparse+https://rsproxy.cn/index/"
if [ -n "$CARGO_MIRROR_NAME" ] && [ "$CARGO_MIRROR_NAME" != "rsproxy" ]; then
  printf '%s\n' "unknown CARGO_MIRROR='$CARGO_MIRROR_NAME' (only rsproxy is known)" >&2
  exit 2
fi
CHECK_ONLY=0
[ "${1:-}" = "--check" ] && CHECK_ONLY=1

drift=0
changed=0

say()  { printf '%s\n' "$*"; }
ok()   { printf '  [ok]    %s\n' "$*"; }
warn() { printf '  [warn]  %s\n' "$*"; drift=$((drift + 1)); }
act()  { printf '  [apply] %s\n' "$*"; changed=$((changed + 1)); }

# ── 1. cargo source mirror ────────────────────────────────────────────────────
want_cargo() {
  if [ -n "$CARGO_MIRROR_NAME" ]; then
    cat <<EOF
# Managed by celestia-devtools ci-fleet/vm-runner-bootstrap.sh — do not hand-edit.
# Source replacement for the $CARGO_MIRROR_NAME mirror, opted in via
# CARGO_MIRROR=$CARGO_MIRROR_NAME. The fleet default is crates.io direct.
EOF
    cat <<EOF
[source.crates-io]
replace-with = "$CARGO_MIRROR_NAME"

[source.$CARGO_MIRROR_NAME]
registry = "$CARGO_MIRROR_URL"
EOF
  else
    cat <<EOF
# Managed by celestia-devtools ci-fleet/vm-runner-bootstrap.sh — do not hand-edit.
# crates.io direct (no source replacement) since 2026-12-26: rsproxy flapped 504
# and crates.io is not blocked from these nodes. A mirror is opt-in via
# CARGO_MIRROR=rsproxy; see the script header.
EOF
  fi
  cat <<EOF

[net]
git-fetch-with-cli = true
EOF
}

say "== cargo source replacement =="
cfg="$HOME/.cargo/config.toml"
# The marker must track the MODE, not the URL: with no mirror the wanted file
# carries no URL at all, so a stale rsproxy config has to read as drift.
if [ -n "$CARGO_MIRROR_NAME" ]; then
  cargo_marker="$CARGO_MIRROR_URL"
else
  cargo_marker="crates.io direct (no source replacement)"
fi
cargo_ok=0
if [ -f "$cfg" ] && grep -qF "$cargo_marker" "$cfg"; then
  # Direct mode is a claim about the WHOLE file: the marker alone must not
  # bless a config that kept the comment and re-added a `replace-with`.
  if [ -z "$CARGO_MIRROR_NAME" ] && grep -qE '^[[:space:]]*replace-with[[:space:]]*=' "$cfg"; then
    cargo_ok=0
  else
    cargo_ok=1
  fi
fi
if [ "$cargo_ok" = 1 ]; then
  ok "already on ${CARGO_MIRROR_NAME:-crates.io direct}"
else
  if [ "$CHECK_ONLY" = 1 ]; then
    warn "$cfg is not on ${CARGO_MIRROR_NAME:-crates.io direct}"
  else
    mkdir -p "$HOME/.cargo"
    [ -f "$cfg" ] && cp -p "$cfg" "$cfg.bak-$(date +%Y%m%d-%H%M%S)"
    want_cargo > "$cfg"
    act "wrote $cfg"
  fi
fi

# ── 2. internal linkage: url.<alias>.insteadOf ───────────────────────────────
say "== internal repo linkage (insteadOf) =="
for r in "${REPOS[@]}"; do
  for suffix in "" ".git"; do
    src="https://github.com/celestia-island/${r}${suffix}"
    dst="gh-ci-${r}:celestia-island/${r}${suffix}"
    cur="$(git config --global --get "url.${dst}.insteadOf" 2>/dev/null || true)"
    if printf '%s\n' "$cur" | grep -qxF "$src"; then
      continue
    fi
    if [ "$CHECK_ONLY" = 1 ]; then
      warn "missing insteadOf: $src -> $dst"
    else
      git config --global --add "url.${dst}.insteadOf" "$src"
      act "added insteadOf $src"
    fi
  done
done

# ── 3. per-repo deploy keys / ssh aliases (presence only) ────────────────────
say "== ssh aliases and deploy keys =="
for r in "${REPOS[@]}"; do
  alias_="gh-ci-${r}"
  if grep -qE "^Host[[:space:]]+(${alias_}|.*[[:space:]]${alias_})$" "$HOME/.ssh/config" 2>/dev/null; then
    if ls "$HOME/.ssh/id_ed25519_ci_${r}" >/dev/null 2>&1; then
      ok "$alias_ + key present"
    else
      warn "$alias_ configured but ~/.ssh/id_ed25519_ci_${r} is missing (deploy key not provisioned)"
    fi
  else
    warn "$alias_ alias missing from ~/.ssh/config (deploy key not provisioned)"
  fi
done

# ── 4. live checks (only when we can actually reach out) ────────────────────
if [ "$CHECK_ONLY" = 0 ]; then
  say "== live checks =="
  if [ -n "$CARGO_MIRROR_NAME" ]; then
    code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 15 "${CARGO_MIRROR_URL#sparse+}config.json" || echo "000")"
    if [ "$code" = "200" ]; then ok "$CARGO_MIRROR_NAME index answers 200"; else warn "$CARGO_MIRROR_NAME index answered $code"; fi
  else
    code="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 15 https://index.crates.io/config.json || echo "000")"
    if [ "$code" = "200" ]; then ok "crates.io sparse index answers 200"; else warn "crates.io sparse index answered $code"; fi
  fi
  if timeout 25 git ls-remote "gh-ci-entelecheia:celestia-island/entelecheia.git" refs/heads/master >/dev/null 2>&1; then
    ok "cross-repo alias resolves (entelecheia)"
  else
    warn "cross-repo alias for entelecheia does not resolve"
  fi
fi

say ""
if [ "$CHECK_ONLY" = 1 ]; then
  say "check complete: $drift drift item(s)"
  [ "$drift" = 0 ] || exit 1
else
  say "apply complete: $changed change(s), $drift warning(s)"
fi
