#!/usr/bin/env sh
# Scan for secrets and personal data with gitleaks.
#
#   tools/pii_scan.sh --staged   what is about to be committed (the pre-commit hook)
#   tools/pii_scan.sh --all      every commit in history (what CI runs)
#
# Uses .gitleaks.local.toml (gitignored, holds your real values) when it exists,
# otherwise the committed generic rules in .gitleaks.toml.
set -eu

cd "$(git rev-parse --show-toplevel)"

if ! command -v gitleaks >/dev/null 2>&1; then
  echo "pii_scan: gitleaks is not installed. See README.md, 'Personal-info check'." >&2
  exit 1
fi

if [ -f .gitleaks.local.toml ]; then
  config=.gitleaks.local.toml
else
  config=.gitleaks.toml
  echo "pii_scan: no .gitleaks.local.toml, so only the generic rules run." >&2
fi

mode="${1:---staged}"
case "$mode" in
  --staged) exec gitleaks git --pre-commit --staged --redact --verbose --no-banner --config "$config" . ;;
  --all)    exec gitleaks git --redact --verbose --no-banner --config "$config" . ;;
  *) echo "usage: $0 [--staged|--all]" >&2; exit 2 ;;
esac
