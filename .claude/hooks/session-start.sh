#!/usr/bin/env bash
# SessionStart hook：拉取远端最新进度，并把 PROGRESS.md 注入到 Claude 上下文
# 这个 hook 输出到 stdout 的内容会被 Claude Code 加入会话上下文。
set -u
cd "${CLAUDE_PROJECT_DIR:-$(pwd)}" 2>/dev/null || exit 0

CONF=".claude/sync.conf"
[ -f "$CONF" ] && . "$CONF"
PROGRESS="${PROGRESS_FILE:-.claude/PROGRESS.md}"
AUTO_PULL="${AUTO_PULL:-on}"

input="$(cat 2>/dev/null || true)"
source_evt="$(printf '%s' "$input" | sed -n 's/.*"source"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n1)"

export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND="${GIT_SSH_COMMAND:-ssh -o BatchMode=yes -o ConnectTimeout=10}"

echo "## 跨设备进度同步 (claude-sync)"
echo "本机: $(hostname 2>/dev/null || echo unknown)  时间: $(date '+%Y-%m-%d %H:%M %Z')"

if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  branch="$(git rev-parse --abbrev-ref HEAD 2>/dev/null)"
  echo "分支: $branch"

  # 只在全新启动时拉取；resume / compact / clear 时不重复拉取
  if [ "$AUTO_PULL" = "on" ] && { [ "$source_evt" = "startup" ] || [ -z "$source_evt" ]; } \
     && git remote get-url origin >/dev/null 2>&1; then
    if out="$(git pull --rebase --autostash -q origin "$branch" 2>&1)"; then
      echo "git pull: 已与 origin/$branch 同步"
    else
      echo "⚠️ git pull 失败（可能离线或有冲突），以下进度可能不是最新的："
      printf '%s\n' "$out" | tail -n 5 | sed 's/^/    /'
      if git status --porcelain 2>/dev/null | grep -q '^UU\|^AA'; then
        echo "⚠️ 存在合并冲突，请先帮用户解决冲突（尤其是 $PROGRESS）。"
      fi
    fi
  fi

  echo
  echo "### 最近提交"
  git log -5 --pretty='- %h %s (%an, %cr)' 2>/dev/null
  dirty="$(git status --porcelain 2>/dev/null | head -n 15)"
  if [ -n "$dirty" ]; then
    echo
    echo "### 本机未提交的改动"
    printf '%s\n' "$dirty" | sed 's/^/    /'
  fi
fi

echo
if [ -f "$PROGRESS" ]; then
  echo "### 项目进度（$PROGRESS）"
  cat "$PROGRESS"
  echo
  echo "> 请基于以上进度继续工作。完成有意义的步骤后更新 $PROGRESS。"
else
  echo "（还没有 $PROGRESS。在本次会话中做出进展后，请按 CLAUDE.md 中的格式创建它。）"
fi
exit 0
