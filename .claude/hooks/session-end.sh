#!/usr/bin/env bash
# SessionEnd hook：会话结束时提交并推送进度，让其他电脑能接上。
# SYNC_MODE=progress（默认）只提交 .claude/PROGRESS.md
# SYNC_MODE=wip       提交所有改动（作为 WIP 提交）并推送
# SYNC_MODE=off       什么都不做
set -u
cd "${CLAUDE_PROJECT_DIR:-$(pwd)}" 2>/dev/null || exit 0

CONF=".claude/sync.conf"
[ -f "$CONF" ] && . "$CONF"
PROGRESS="${PROGRESS_FILE:-.claude/PROGRESS.md}"
MODE="${SYNC_MODE:-progress}"
AUTO_PUSH="${AUTO_PUSH:-on}"
LOG=".claude/.sync-last.log"

cat >/dev/null 2>&1 || true
[ "$MODE" = "off" ] && exit 0
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 0

export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND="${GIT_SSH_COMMAND:-ssh -o BatchMode=yes -o ConnectTimeout=10}"

host="$(hostname 2>/dev/null || echo unknown)"
stamp="$(date '+%Y-%m-%d %H:%M')"
branch="$(git rev-parse --abbrev-ref HEAD 2>/dev/null)"

{
  echo "[$stamp] session-end on $host ($MODE)"
  case "$MODE" in
    progress)
      if [ -f "$PROGRESS" ] && [ -n "$(git status --porcelain -- "$PROGRESS")" ]; then
        git add -- "$PROGRESS" && git commit -q -m "chore(progress): sync from $host @ $stamp" -- "$PROGRESS"
      fi
      ;;
    wip)
      if [ -n "$(git status --porcelain)" ]; then
        git add -A && git commit -q -m "wip: auto-sync from $host @ $stamp"
      fi
      ;;
  esac

  if [ "$AUTO_PUSH" = "on" ] && git remote get-url origin >/dev/null 2>&1; then
    ahead="$(git rev-list --count "@{u}..HEAD" 2>/dev/null || echo 1)"
    if [ "$ahead" != "0" ]; then
      git pull --rebase --autostash -q origin "$branch" 2>&1 || true
      git push -q -u origin "$branch" 2>&1 && echo "pushed $branch" || echo "push failed (下次启动时会提示)"
    fi
  fi
} >>"$LOG" 2>&1

# 只保留最近 200 行日志
tail -n 200 "$LOG" >"$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
exit 0
