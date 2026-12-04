<!-- markdownlint-disable MD033 MD041 MD036 -->
<p align="center"><img src="https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/celestia.webp" alt="celestia-devtools" width="200" /></p>

<h1 align="center">Celestia Devtools</h1>

<p align="center"><strong>为高并发 AI agents 准备的机械纪律层</strong></p>

<div align="center">

[![License: SySL](https://img.shields.io/badge/license-SySL%201.0-blue)](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE)
[![GitHub](https://img.shields.io/badge/github-celestia--island%2Fcelestia--devtools-blue)](https://github.com/celestia-island/celestia-devtools)

</div>

<div align="center">

[English](../) ·
**简体中文** ·
[繁體中文](../zht/) ·
[日本語](../ja/) ·
[한국어](../ko/) ·
[Français](../fr/) ·
[Español](../es/) ·
[Русский](../ru/) ·
[العربية](../ar/)

</div>

`celestia-devtools` 是 celestia-island 家族的共享构建与开发工具集——更是它的**纪律层**。整个家族由大量并发的 AI agent 会话共同开发，几乎所有事故都是并发事故：两个 debug 构建抢同一个 CDP 端口、一个会话把别的车道的 PR 正文覆盖掉、一个「已验证」检查对半个 fleet 空转通过。人盯不过来，所以规则以**工具**的形态出厂——git 钩子、本地门禁、审计器、带身份验证的进程契约。

它通过 justfile 被 `entelecheia`、`shittim-chest`、`evernight` 等仓消费，并在两种环境中工作：

| 版本 | 纪律由谁保证 | 入口 |
| --- | --- | --- |
| **通用 harness 版** | 工具本身 + agent 自律——没有白给的东西：装钩子、跑门禁 | [快速开始（通用 harness）](../getting-started/harness-edition.md) |
| **Entelecheia 版** | 平台运行时已自带容器隔离、资源限制、安全纵深与带审计的自我迭代；工具集只覆盖仓库仍须自己回答的部分 | [快速开始（entelecheia）](../getting-started/entelecheia-edition.md) |

> 仍在开发中；命令与 recipe 未来可能发生变化。

## 快速开始

```bash
# 以可编辑模式安装（用于开发）
pip install -e .

# 或从 git 安装
pip install git+https://github.com/celestia-island/celestia-devtools.git

# stage 共享 justfile recipe + 安装 commit-msg 钩子
celestia-devtools init

# 一条命令在本地复现 CI 检查清单
celestia-devtools gate
```

## 文档组织

- **为什么**（[agents at scale](../why/agents-at-scale.md)）——每一道门禁背后的并发失效形态与真实事故。
- **快速开始**（[quickstart](../getting-started/quickstart.md)）——安装、`init`、钩子、第一次门禁。
- **指南**（[justfile](../guides/justfile.md)）——共享 recipe、开发网关环境、per-app 端口分配、桌面应用驱动、一次性 e2e 沙箱。
- **纪律**（[commit governance](../discipline/commit-governance.md)）——提交治理、本地门禁、风格检查器与内容门禁（字符串字面量 / P0 台账 / 领域泄漏 / TypeScript 逃逸）。
- **CI**（[workflows](../ci/workflows.md)）——可复用 workflow、供应链钉版、fleet 审计。
- **运维**（[judge-fleet](../operations/judge-fleet.md)）——fleet 判定、发布说明、徽标、生产部署。
- **参考**（[CLI reference](../reference/cli.md)）——全命令一览表。

## 关于本页

**英文是唯一权威文档**；本页是摘要。已翻译的深入页面：
[构建排障](./build-troubleshooting.md) ·
[提交信息约定](./commit-message-convention.md) ·
[图表政策](./diagram-policy.md)。

## 许可

[Synthetic Source License (SySL), Version 1.0](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE)。
