<!-- markdownlint-disable MD033 MD041 MD036 -->
<p align="center"><img src="https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/celestia.webp" alt="celestia-devtools" width="200" /></p>

<h1 align="center">Celestia Devtools</h1>

<p align="center"><strong>為高並發 AI agents 準備的機械紀律層</strong></p>

<div align="center">

[![License: SySL](https://img.shields.io/badge/license-SySL%201.0-blue)](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE)
[![GitHub](https://img.shields.io/badge/github-celestia--island%2Fcelestia--devtools-blue)](https://github.com/celestia-island/celestia-devtools)

</div>

<div align="center">

[English](../) ·
[简体中文](../zhs/) ·
**繁體中文** ·
[日本語](../ja/) ·
[한국어](../ko/) ·
[Français](../fr/) ·
[Español](../es/) ·
[Русский](../ru/) ·
[العربية](../ar/)

</div>

`celestia-devtools` 是 celestia-island 家族的共享建置與開發工具集——更是它的**紀律層**。整個家族由大量並發的 AI agent 會話共同開發，幾乎所有事故都是並發事故：兩個 debug 建置搶同一個 CDP 連接埠、一個會話把別的車道的 PR 本文覆寫掉、一個「已驗證」檢查對半個 fleet 空轉通過。人盯不過來，所以規則以**工具**的形態出廠——git 掛鉤、本地門禁、稽核器、帶身分驗證的處理程序契約。

它透過 justfile 被 `entelecheia`、`shittim-chest`、`evernight` 等倉庫消費，並在兩種環境中工作：

| 版本 | 紀律由誰保證 | 入口 |
| --- | --- | --- |
| **通用 harness 版** | 工具本身 + agent 自律——沒有白給的東西：裝掛鉤、跑門禁 | [快速開始（通用 harness）](../getting-started/harness-edition.md) |
| **Entelecheia 版** | 平台執行階段已內建容器隔離、資源限制、安全縱深與帶稽核的自我迭代；工具集只涵蓋倉庫仍須自己回答的部分 | [快速開始（entelecheia）](../getting-started/entelecheia-edition.md) |

> 目前仍在開發中，指令與 recipe 未來可能發生變化。

## 快速開始

```bash
# 以可編輯模式安裝（用於開發）
pip install -e .

# 或從 git 安裝
pip install git+https://github.com/celestia-island/celestia-devtools.git

# stage 共享 justfile recipe + 安裝 commit-msg 掛鉤
celestia-devtools init

# 一條指令在本地重現 CI 檢查清單
celestia-devtools gate
```

## 文件組織

- **為什麼**（[agents at scale](../why/agents-at-scale.md)）——每道門禁背後的並發失效型態與真實事故。
- **快速開始**（[quickstart](../getting-started/quickstart.md)）——安裝、`init`、掛鉤、第一次門禁。
- **指南**（[justfile](../guides/justfile.md)）——共享 recipe、開發閘道環境、per-app 連接埠分配、桌面應用驅動、一次性 e2e 沙箱。
- **紀律**（[commit governance](../discipline/commit-governance.md)）——提交治理、本地門禁、風格檢查器與內容門禁（字串字面量 / P0 台賬 / 領域洩漏 / TypeScript 逃逸）。
- **CI**（[workflows](../ci/workflows.md)）——可複用 workflow、供應鏈釘版、fleet 稽核。
- **維運**（[judge-fleet](../operations/judge-fleet.md)）——fleet 判定、發布說明、徽標、生產部署。
- **參考**（[CLI reference](../reference/cli.md)）——全指令一覽表。

## 關於本頁

**英文是唯一權威文件**；本頁是摘要。已翻譯的深入頁面：
[建置疑難排解](./build-troubleshooting.md) ·
[提交訊息規範](./commit-message-convention.md) ·
[圖表政策](./diagram-policy.md)。

## 授權條款

採用 [Synthetic Source License (SySL), Version 1.0](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE) 授權。
