# linkcheck 交接

> 四库统一接手入口见 TangVarie/truth-vault 的 [docs/handoff-2026-11-22-four-repos.md](https://github.com/TangVarie/truth-vault/blob/main/docs/handoff-2026-11-22-four-repos.md)；统一待办与决定只看 TV 的 [OPEN-ITEMS.md](https://github.com/TangVarie/truth-vault/blob/main/OPEN-ITEMS.md) 和 [DECISIONS.md](https://github.com/TangVarie/truth-vault/blob/main/DECISIONS.md)。本仓运行手册见 [docs/部署.md](docs/部署.md)、[docs/Railway上线手册.md](docs/Railway上线手册.md)、[docs/面板.md](docs/面板.md)。

## 2026-11-30 晚 · Railway 闪崩排查与四库收口交接

> 快照时间：**2026-11-30 15:40 UTC（北京时间 23:40）**。跨仓 11-30 晚 5 个 PR 的完整收口说明见 TV 仓 `docs/handoff-2026-11-30-merge-closeout.md`（若还没合入 `main`，看 TV 对应交接 PR）。

### 1. 本仓线上状态与 21:52 闪崩记录

- **当前线上代码**：`main @ f67e993`（PR #96：SocialDataX 备用通道默认关 + 面板开关；TikHub 400 触发降级），本仓无未合代码 PR。
- **Railway 告警核查（唯一发生过 failure 的服务）**：
  - **项目 / 服务**：`飞书表单链接检查`（`91b04aa2-3b1e-4057-a537-49f299388171`）下的定时巡检 cron 服务 **`linkcheck`**（`a276c523-2db8-4916-bd57-1d00281fb38c`）。
  - **失败记录**：`2026-11-30 13:52:24 UTC`（**北京时间 21:52:24**），Deployment `f3442547-b7b5-4b06-a667-739edc6e0980` 报告 `failure` / `Deployment failed`（[Railway 部署链接](https://railway.com/project/91b04aa2-3b1e-4057-a537-49f299388171/service/a276c523-2db8-4916-bd57-1d00281fb38c?id=f3442547-b7b5-4b06-a667-739edc6e0980&environmentId=b292bef3-5ee7-4aa3-8211-dc3e52ede5ad)）。
  - **自动恢复**：3 分钟后的下一轮 cron（Deployment `72b00ec6-5287-4121-a56b-b89206329473`，`13:55:33 → 13:55:54 UTC` / **北京时间 21:55:33 → 21:55:54**）已跑通并返回 **`success`**。
  - **面板服务**：同项目常驻面板 `courageous-harmony`（`courageous-harmony-production-32cb.up.railway.app`）全程 `success`，无崩溃。
- **未核完的部分（留给下一个有 Railway 权限的会话）**：
  - 11-30 晚排查环境没有 Railway token，无法拉取 `f3442547` 容器日志；
  - 结合 `cli.py` 退出码语义（飞书表级读写重试 3 次仍失败、字段元数据读不到/类型错误、部分行写回失败或通道致命错误时返回 `1`）及 11-26 下午飞书 `1255001` 抖动先例（PR #95、`docs/部署.md`），下一轮立刻自愈大概率是单轮瞬时抖动；
  - 请下一位有 Railway 权限的会话或经面板「运行历史」确认 21:52 那一轮是哪张表、报了什么错；若是新的可重试飞书临时码或单表异常，再按 PR #95 模式补处理。

### 2. 跨仓同步与合并注意

- 11-30 15:00 UTC 后，其余三仓今日 5 个 PR 已全部 Squash 合入并验证部署绿灯：`Jev#45`（`41191e1`）、`aw#185`（`36880a00d927cf2cd93cc7c27090180424b363c9`）、`TV#323`（`1243ab2`）、`TV#324`（`9118082`）、`aw#186`（`b3c09ad`）。
- **合并本交接 PR 注意**：合进 `main` 会触发本仓两个 Railway 服务（`linkcheck` cron 与 `courageous-harmony` 面板）重新部署，请避开整轮巡检高峰或在确认面板空闲时合并。
