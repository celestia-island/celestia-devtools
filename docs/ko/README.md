<!-- markdownlint-disable MD033 MD041 MD036 -->
<p align="center"><img src="https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/celestia.webp" alt="celestia-devtools" width="200" /></p>

<h1 align="center">Celestia Devtools</h1>

<p align="center"><strong>동시에 돌아가는 수많은 AI agents를 위한 기계적 규율 레이어</strong></p>

<div align="center">

[![License: SySL](https://img.shields.io/badge/license-SySL%201.0-blue)](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE)
[![GitHub](https://img.shields.io/badge/github-celestia--island%2Fcelestia--devtools-blue)](https://github.com/celestia-island/celestia-devtools)

</div>

<div align="center">

[English](../) ·
[简体中文](../zhs/) ·
[繁體中文](../zht/) ·
[日本語](../ja/) ·
**한국어** ·
[Français](../fr/) ·
[Español](../es/) ·
[Русский](../ru/) ·
[العربية](../ar/)

</div>

`celestia-devtools`는 celestia-island 패밀리의 공유 빌드·개발 도구 키트이자, 더 중요하게는 그 **규율 레이어**입니다. 패밀리 전체는 공유 머신 위에서 동시에 돌아가는 수많은 AI agent 세션이 함께 개발하며, 이 세계의 사고는 거의 모두 동시성 사고입니다: 두 debug 빌드가 같은 CDP 포트를 두고 다투고, 한 세션이 다른 레인의 PR 본문을 덮어쓰고, 하나의 '검증됨' 체크가 fleet의 절반에 대해 공회전한 채 통과합니다. 사람이 다 지켜볼 수는 없습니다. 그래서 규칙은 **도구**의 형태로 출하됩니다 — git 훅, 로컬 게이트, 감사기, 신원 검증이 붙은 프로세스 계약.

justfile을 통해 `entelecheia`, `shittim-chest`, `evernight` 등의 저장소가 소비하며, 두 가지 운영 환경에서 동작합니다:

| 에디션 | 규율은 누가 보장하나 | 시작하기 |
| --- | --- | --- |
| **범용 harness 에디션** | 도구 자체 + agent의 자기 규율 — 공짜는 없습니다: 훅을 설치하고 게이트를 실행하세요 | [빠른 시작(범용 harness)](../getting-started/harness-edition.md) |
| **Entelecheia 에디션** | 플랫폼 런타임이 이미 컨테이너 격리, 자원 제한, 보안 종심, 감사된 자기 반복을 제공하며, 툴킷은 저장소가 여전히 스스로 답해야 하는 부분을 다룹니다 | [빠른 시작(entelecheia)](../getting-started/entelecheia-edition.md) |

> 여전히 개발 중이며, 명령과 recipe는 향후 변경될 수 있습니다.

## 빠른 시작

```bash
# 개발용으로 편집 가능 모드 설치
pip install -e .

# 또는 git에서 설치
pip install git+https://github.com/celestia-island/celestia-devtools.git

# 공유 justfile recipe stage + commit-msg 훅 설치
celestia-devtools init

# 명령 하나로 CI 체크리스트를 로컬에서 재현
celestia-devtools gate
```

## 문서 구성

- **왜**([agents at scale](../why/agents-at-scale.md)) — 모든 게이트를 만든 동시성 실패 양상과 그 뒤의 실제 사고.
- **빠른 시작**([quickstart](../getting-started/quickstart.md)) — 설치, `init`, 훅, 첫 게이트.
- **가이드**([justfile](../guides/justfile.md)) — 일상적인 사용면: 공유 justfile recipe, 개발 게이트웨이 환경, 앱별 포트 할당, 데스크톱 앱 구동, 일회용 e2e 샌드박스.
- **규율**([commit governance](../discipline/commit-governance.md)) — 강제 계층: 커밋 거버넌스, 로컬 게이트, 스타일 검사기, 콘텐츠 게이트(문자열 리터럴 / P0 대장 / 도메인 누출 / TypeScript 탈출).
- **CI**([workflows](../ci/workflows.md)) — 재사용 가능한 workflow, 공급망 버전 고정, fleet 감사.
- **운영**([judge-fleet](../operations/judge-fleet.md)) — fleet 판정, 릴리스 노트, 브랜드 로고, 프로덕션 배포.
- **레퍼런스**([CLI reference](../reference/cli.md)) — 모든 명령을 한 표로.

## 이 페이지에 대하여

**영어가 유일한 권위 문서입니다**; 이 페이지는 요약입니다. 번역된 심화 페이지:
[빌드 문제 해결](./build-troubleshooting.md) ·
[커밋 메시지 규약](./commit-message-convention.md) ·
[다이어그램 정책](./diagram-policy.md).

## 라이선스

[Synthetic Source License (SySL), Version 1.0](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE)에 따라 라이선스됩니다.
