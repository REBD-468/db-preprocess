---
description: 交接：更新进度、提交并推送，方便在另一台电脑继续
argument-hint: [可选：给下一台电脑的备注]
---

我准备换到另一台电脑继续这个项目。请：

1. 用 2～5 条要点总结本次会话做了什么、为什么这么做、卡在哪里。
2. 把这份总结交给 `progress-keeper` 子代理，让它更新 `.claude/PROGRESS.md`。额外备注：$ARGUMENTS
3. 检查 `git status`：
   - 如果有未提交的代码改动，列出来问我：提交为 WIP、stash，还是保持不动。**不要自行决定提交代码。**
4. 提交 `.claude/PROGRESS.md`（提交信息：`chore(progress): handoff from <hostname>`），然后 `git pull --rebase --autostash` 再 `git push`。
5. 最后告诉我：在另一台电脑上只需 `git pull` 后打开 Claude Code，即可自动接上进度。
