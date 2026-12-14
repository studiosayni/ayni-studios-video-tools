#!/bin/sh
# One-time setup of a media-root clone: install the commit guard and check the tools the publish flow needs.
set -e
HERE=$(cd "$(dirname "$0")/.." && pwd); cd "$HERE"
git config core.hooksPath tools/githooks && chmod +x tools/githooks/* && echo "commit guard installed (core.hooksPath = tools/githooks)"
[ -n "$(git config user.name)" ] || echo "set your name first: git config user.name \"Your Name\""
command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1 && echo "gh: logged in" || echo "gh: install GitHub CLI (brew install gh) and run gh auth login, needed for publish.py --pr"
command -v ffmpeg >/dev/null 2>&1 && echo "ffmpeg: ok" || echo "ffmpeg: missing (brew install ffmpeg)"
for s in footage-describe footage-describe-batch footage-sync people-link asset-describe; do
  [ -x ".claude/skills/$s/venv/bin/python" ] && echo "$s: ready" || echo "$s: run .claude/skills/$s/setup.sh"
done
# One worker file must be in ~/.claude/agents on each machine for the request-file mode; this repo keeps the copy.
#   footage-describer: started by the describe and people-link skills (copy in the footage-describe skill)
for pair in "footage-describer:.claude/skills/footage-describe/scripts/footage-describer.agent.md"; do
  n=${pair%%:*}; R=${pair#*:}; A="$HOME/.claude/agents/$n.md"
  if [ ! -f "$A" ]; then mkdir -p "$HOME/.claude/agents" && cp "$R" "$A" && echo "$n: installed in ~/.claude/agents"
  elif cmp -s "$A" "$R"; then echo "$n: ok"
  else echo "$n: the copy in ~/.claude/agents differs from $R; compare the two and keep one"; fi
done
