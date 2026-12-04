<!-- markdownlint-disable MD033 MD041 MD036 -->
<p align="center"><img src="https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/celestia.webp" alt="celestia-devtools" width="200" /></p>

<h1 align="center">Celestia Devtools</h1>

<p align="center"><strong>Механическая дисциплина для разработки флотилии Celestia множеством параллельных AI-агентов</strong></p>

<div align="center">

[![License: SySL](https://img.shields.io/badge/license-SySL%201.0-blue)](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE)
[![GitHub](https://img.shields.io/badge/github-celestia--island%2Fcelestia--devtools-blue)](https://github.com/celestia-island/celestia-devtools)

</div>

<div align="center">

[English](../) ·
[简体中文](../zhs/) ·
[繁體中文](../zht/) ·
[日本語](../ja/) ·
[한국어](../ko/) ·
[Français](../fr/) ·
[Español](../es/) ·
**Русский** ·
[العربية](../ar/)

</div>

`celestia-devtools` — общий набор инструментов сборки и разработки семьи celestia-island и, что важнее, её **слой дисциплины**. Вся семья разрабатывается множеством параллельно работающих на общих машинах сессий AI-агентов, и почти все инциденты в этом мире — инциденты конкурентности: две debug-сборки сражаются за один CDP-порт, одна сессия перезаписывает тело PR другой линии, проверка «проверено» проходит вхолостую на половине флотилии. Люди за всем не уследят, поэтому правила поставляются в виде **инструментов** — git-хуки, локальные контроли, аудиторы, контракты процессов с проверкой личности.

Он используется через justfile репозиториями `entelecheia`, `shittim-chest`, `evernight` и остальными членами семьи и работает в двух режимах работы:

| Версия | Кто обеспечивает дисциплину | С чего начать |
| --- | --- | --- |
| **Универсальная harness-версия** | Сам набор инструментов — плюс самодисциплина агента. Ничего не даётся даром: установите хуки, запускайте контроли. | [Быстрый старт (generic harness)](../getting-started/harness-edition.md) |
| **Версия Entelecheia** | Среда исполнения платформы уже предоставляет контейнерную изоляцию, лимиты ресурсов, эшелонированную защиту и аудируемую самоитерацию; набор инструментов покрывает то, за что репозиторий всё ещё должен отвечать сам. | [Быстрый старт (entelecheia)](../getting-started/entelecheia-edition.md) |

> Всё ещё в разработке; команды и рецепты могут изменяться в будущем.

## Быстрый старт

```bash
# Установка в редактируемом режиме (для разработки)
pip install -e .

# Или установка из git
pip install git+https://github.com/celestia-island/celestia-devtools.git

# Разместить общие рецепты justfile + установить хук commit-msg
celestia-devtools init

# Воспроизвести чек-лист CI локально, одной командой
celestia-devtools gate
```

## Как устроена документация

- **Зачем** ([agents at scale](../why/agents-at-scale.md)) — режимы отказов из-за конкурентности, под которые заточен каждый контроль, и реальные инциденты за ними.
- **Быстрый старт** ([quickstart](../getting-started/quickstart.md)) — установка, `init`, хуки, первый контроль.
- **Руководства** ([justfile](../guides/justfile.md)) — повседневная поверхность: общие рецепты justfile, окружения dev-шлюза, выделение портов по приложениям, управление десктопными приложениями, одноразовые e2e-песочницы.
- **Дисциплина** ([commit governance](../discipline/commit-governance.md)) — слой принуждения: управление коммитами, локальный контроль, проверки стиля и содержательные контроли (строковые литералы / P0-реестр / утечки домена / эскейпы TypeScript).
- **CI** ([workflows](../ci/workflows.md)) — переиспользуемые workflow, фиксация версий в цепочке поставок, аудиты флотилии.
- **Эксплуатация** ([judge-fleet](../operations/judge-fleet.md)) — вынесение вердиктов флотилией, release notes, брендовые логотипы, production-деплой.
- **Справочник** ([CLI reference](../reference/cli.md)) — все команды в одной таблице.

## Об этой странице

**Каноническая документация — английская**; эта страница — сводка. Переведённые подробные страницы:
[Диагностика сборки](./build-troubleshooting.md) ·
[Конвенция сообщений коммитов](./commit-message-convention.md) ·
[Политика диаграмм](./diagram-policy.md).

## Лицензия

Распространяется по лицензии [Synthetic Source License (SySL), Version 1.0](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE).
