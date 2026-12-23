# LiteLLM Daily Radar（LiteLLM 社区每日动态与 Rust 核心改动看板）

每日自动追踪 [`BerriAI/litellm`](https://github.com/BerriAI/litellm) 与配套 Rust 追踪仓库 [`BerriAI/lens`](https://github.com/BerriAI/lens) 的社区演进、Release 版本发布、功能修改、安全/破坏性变更与 **Rust 核心改动深度专题**。

- **在线看板（GitHub Pages）**：https://zydovech.github.io/litellm-daily-radar/
- **定时更新节奏**：每天 `09:00 Asia/Shanghai`（UTC+8）由 Antigravity AI 定时任务深度分析并推送，同时配有 `09:30 Asia/Shanghai` 的 GitHub Actions 幂等兜底工作流。

## 核心特性

1. **100% 召回率采集**：采用 GraphQL `repository.pullRequests(states: MERGED, orderBy: UPDATED_AT)` 分页全量拉取，规避 GitHub Search API 漏检与单页截断问题，并与 `main` 分支 `litellm/rust` 提交记录交叉校验。
2. **三层文件路径 Rust 精准识别**：不依赖 PR 标签或标题，按修改文件路径精确划分：
   - **Cargo Workspace (`workspace`)**：`litellm/rust/`（98 个 crates）、`*.rs`、`Cargo.toml` / `Cargo.lock`
   - **Bridge & Router (`bridge`)**：`litellm/rust_bridge/`、`litellm/router_rust/`、`litellm/proxy/rust_forward/`、`litellm/packaging/litellm-proxy/`、`litellm/repositories/rust_database.py`
   - **Tests & Packaging (`other`)**：Rust 测试套件、Rust CI 工作流与 Maturin Wheel 打包
   - **配套 Rust 仓库**：同步追踪 `BerriAI/lens` 的合入与新建 Rust PR 及版本发布
3. **交互式可视化看板**：零构建依赖（原生 HTML/CSS/JS + 内联 SVG 图表），支持历史多日趋势图、Rust Crate 改动热度点击过滤、8 大功能领域分布、Release `Action Required` 高亮、安全/热点 Issue 追踪及明暗双主题切换。

## 目录结构

```text
.
├── index.html                  # GitHub Pages 看板入口
├── styles.css                  # 明暗双主题样式系统
├── app.js                      # 交互图表与多维过滤逻辑
├── data/
│   ├── index.json              # 历史日期索引与趋势统计
│   └── reports/YYYY-MM-DD.json # 每日结构化数据（含 AI 中文技术摘要）
├── reports/
│   └── YYYY-MM-DD.md           # 每日归档 Markdown 日报
├── scripts/
│   └── collect_litellm_daily.py # Python 3 零依赖采集与渲染脚本
└── .github/workflows/
    ├── pages.yml               # GitHub Pages 自动部署
    └── daily-collect.yml       # 09:30 UTC+8 幂等兜底采集
```

## 手动运行采集

```bash
# 采集指定日期（Asia/Shanghai 窗口：前一日 09:00 ~ 当日 09:00）
python3 scripts/collect_litellm_daily.py --date 2026-12-23

# 在 AI 补充中文摘要后，仅重新渲染 Markdown 与 data/index.json
python3 scripts/collect_litellm_daily.py --render-only 2026-12-23
```
