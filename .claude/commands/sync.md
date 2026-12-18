---
description: 立即与远端同步并汇报当前进度
---

请：
1. 运行 `git fetch` 和 `git status -sb`，若落后于远端则 `git pull --rebase --autostash`（有冲突就停下来告诉我）。
2. 读取 `.claude/PROGRESS.md`。
3. 用简短中文汇报：当前目标、进行中的任务、建议立刻做的下一步；如果进度文件与代码实际状态不一致，指出来并让 `progress-keeper` 修正。
