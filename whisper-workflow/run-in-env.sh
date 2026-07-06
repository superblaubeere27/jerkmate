#!/usr/bin/env bash
# Run a command inside the Nix dev shell + Python venv.
# Usage: ./run-in-env.sh python align.py --json ... --audio ...
#        ./run-in-env.sh python transcribe.py ...
#        ./run-in-env.sh bash  # interactive shell

cd "$(dirname "$0")" || exit 1
exec nix develop --command bash -c '
  source .venv/bin/activate
  unset PYTHONPATH
  exec "$@"
' bash "$@"