<!-- markdownlint-disable MD033 MD041 MD036 -->
<p align="center"><img src="https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/celestia.webp" alt="celestia-devtools" width="200" /></p>

<h1 align="center">Celestia Devtools</h1>

<p align="center"><strong>並行して動く多数の AI agents のための機械的規律レイヤー</strong></p>

<div align="center">

[![License: SySL](https://img.shields.io/badge/license-SySL%201.0-blue)](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE)
[![GitHub](https://img.shields.io/badge/github-celestia--island%2Fcelestia--devtools-blue)](https://github.com/celestia-island/celestia-devtools)

</div>

<div align="center">

[English](../) ·
[简体中文](../zhs/) ·
[繁體中文](../zht/) ·
**日本語** ·
[한국어](../ko/) ·
[Français](../fr/) ·
[Español](../es/) ·
[Русский](../ru/) ·
[العربية](../ar/)

</div>

`celestia-devtools` は celestia-island ファミリーの共有ビルド・開発ツールキットであり、より重要なことに、その**規律レイヤー**です。ファミリー全体は、共有マシン上で並行して走る大量の AI agent セッションによって共同開発されており、そこでの事故はほとんどすべて並行性の事故です。2 つの debug ビルドが同じ CDP ポートを奪い合う、あるセッションが別のレーンの PR 本文を上書きする、「検証済み」チェックが fleet の半分に対して空転したまま通過する。人間はそれを見きれないため、ルールは**ツール**の形で出荷されます——git フック、ローカルゲート、監査ツール、身元検証つきのプロセス契約。

justfile 経由で `entelecheia`、`shittim-chest`、`evernight` などのリポジトリから利用され、2 つの動作環境で機能します：

| エディション | 規律は誰が保証するか | まずはこちら |
| --- | --- | --- |
| **汎用 harness エディション** | ツール自体 + agent の自律——ただで手に入るものは何もありません：フックをインストールし、ゲートを実行してください | [クイックスタート（汎用 harness）](../getting-started/harness-edition.md) |
| **Entelecheia エディション** | プラットフォームランタイムにはすでにコンテナ分離・リソース制限・セキュリティの縦深・監査つきの自己反復が備わっており、ツールキットはリポジトリが依然として自ら答えるべき部分をカバーします | [クイックスタート（entelecheia）](../getting-started/entelecheia-edition.md) |

> 現在も開発中であり、コマンドや recipe は今後変更される可能性があります。

## クイックスタート

```bash
# 開発用に編集可能モードでインストール
pip install -e .

# または git からインストール
pip install git+https://github.com/celestia-island/celestia-devtools.git

# 共有 justfile recipe を stage し、commit-msg フックをインストール
celestia-devtools init

# コマンド 1 つで CI のチェックリストをローカルに再現
celestia-devtools gate
```

## ドキュメントの構成

- **なぜ**（[agents at scale](../why/agents-at-scale.md)）——各ゲートを形づくった並行性の失敗パターンと、その背後にある実際の事故。
- **クイックスタート**（[quickstart](../getting-started/quickstart.md)）——インストール、`init`、フック、最初のゲート。
- **ガイド**（[justfile](../guides/justfile.md)）——日々の操作面：共有 justfile recipe、開発ゲートウェイ環境、アプリごとのポート割り当て、デスクトップアプリの駆動、使い捨ての e2e サンドボックス。
- **規律**（[commit governance](../discipline/commit-governance.md)）——強制のレイヤー：コミットガバナンス、ローカルゲート、スタイルチェッカー、コンテンツゲート（文字列リテラル / P0 台帳 / ドメイン漏れ / TypeScript エスケープ）。
- **CI**（[workflows](../ci/workflows.md)）——再利用可能な workflow、サプライチェーンのピン留め、fleet 監査。
- **運用**（[judge-fleet](../operations/judge-fleet.md)）——fleet 判定、リリースノート、ブランドロゴ、本番デプロイ。
- **リファレンス**（[CLI reference](../reference/cli.md)）——全コマンドを 1 つの表に。

## このページについて

**英語が唯一の権威あるドキュメントです**；本ページは要約です。翻訳済みの詳細ページ：
[ビルドのトラブルシューティング](./build-troubleshooting.md) ·
[コミットメッセージ規約](./commit-message-convention.md) ·
[ダイアグラムポリシー](./diagram-policy.md)。

## ライセンス

[Synthetic Source License (SySL), Version 1.0](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE) の下でライセンスされます。
