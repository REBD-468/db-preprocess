#!/usr/bin/env bash
# Stop hook：如果本轮改了代码但 PROGRESS.md 没跟着更新，就让 Claude 先更新进度再结束。
# 通过 stop_hook_active 防止无限循环。
set -u
cd "${CLAUDE_PROJECT_DIR:-$(pwd)}" 2>/dev/null || exit 0

CONF=".claude/sync.conf"
[ -f "$CONF" ] && . "$CONF"
PROGRESS="${PROGRESS_FILE:-.claude/PROGRESS.md}"
[ "${PROGRESS_GUARD:-on}" = "on" ] || exit 0

input="$(cat 2>/dev/null || true)"
if printf '%s' "$input" | grep -Eq '"stop_hook_active"[[:space:]]*:[[:space:]]*true'; then
  exit 0
fi

git rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 0

stale=""
while IFS= read -r line; do
  f="${line:3}"
  f="${f#\"}"; f="${f%\"}"
  case "$f" in *" -> "*) f="${f##* -> }";; esac
  [ "$f" = "$PROGRESS" ] && continue
  case "$f" in .claude/*) continue;; esac
  [ -f "$f" ] || continue
  if [ ! -f "$PROGRESS" ] || [ "$f" -nt "$PROGRESS" ]; then
    stale="$f"; break
  fi
done <<EOF
$(git status --porcelain --untracked-files=normal 2>/dev/null)
EOF

if [ -n "$stale" ]; then
  reason="代码已有改动（例如 $stale），但 $PROGRESS 还没有反映。请简短更新 $PROGRESS：进行中的工作、下一步、关键决策。只更新进度文件，然后结束。"
  reason="${reason//\"/\\\"}"
  printf '{"decision":"block","reason":"%s"}\n' "$reason"
fi
exit 0
