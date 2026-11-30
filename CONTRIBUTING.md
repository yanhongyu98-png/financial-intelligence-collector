# 两边共同维护此仓库

仓库：<https://github.com/yanhongyu98-png/financial-intelligence-collector>

## 连接与权限

仓库当前公开可读，只读克隆无需登录。每个要推送修改的执行环境都需要自己的有效连接；分享链接或代码压缩包不会自动授予写入权限。浏览器登录不代表命令行 Git 已取得凭据，需在实际使用的工具中验证。

- 两边使用同一个 GitHub 账号时，在各自环境连接该账号并授权本仓库即可，无需邀请自己。
- 使用不同 GitHub 账号时，由仓库所有者邀请已确认的账号成为协作者，对方接受邀请后才能使用相应权限。
- 连接账号后，还要确认环境具有修改文件、推送分支或创建 PR 的工具。能查看代码不等于能够上传修改。
- 在平台提供的登录/连接入口完成授权，不通过聊天、仓库文件或压缩包传递访问令牌。

如果环境提供 Git 和 GitHub CLI，可以先检查（不修改仓库）：

```bash
gh api user --jq .login
gh repo view yanhongyu98-png/financial-intelligence-collector \
  --json nameWithOwner,viewerPermission
```

若工具不可用，明确反馈现有能力。`viewerPermission` 表示账号权限；仍需实际推送任务分支并取得提交链接，才能确认整个上传流程可用。

## 修改流程

两边各用独立的 clone 或 worktree。下面以新任务为例，已有任务分支可以继续使用；先确认工作区无未保存的修改：

```bash
git status --short
git fetch origin
git switch -c codex/short-task origin/main
# 另一边可用 analyst/short-task 等不同分支名。
```

按 `AGENTS.md` 完成修改和相关检查。检查差异后，只暂存本任务的文件：

```bash
git diff
git add path/to/changed-file
git commit -m "Describe the change"
git push -u origin HEAD
gh pr create --base main
```

`short-task` 和文件路径是占位符，实际执行时替换。PR 正文说明问题、改动和验证结果。

PR 合并前检查目标分支是否有新改动；需要同步时把最新 `origin/main` 合入自己的分支，解决冲突后重跑受影响检查。不要用强推、重置或覆盖文件来消除别人的工作。同一任务由另一边接手时，交接现有分支和 PR，避免重复实现。

本说明约定协作流程，未自动启用 GitHub 分支保护或要求额外人工批准。

## 交接内容

每次交接给出：任务目的、分支、提交/PR 链接、已完成修改、实际验证结果和剩余问题。仓库代码以已合并的 `main` 为共同起点；运行数据保存在各自持久存储，不通过 Git 同步 SQLite 数据库。

只有文件编辑能力时，可以提交补丁或修改后的文件供有写入能力的一边检查后上传，并明确“尚未推送”。不要将本地保存、ZIP 更新、PR 创建和 PR 合并混为同一状态。
