<!-- markdownlint-disable MD033 MD041 MD036 -->
<p align="center"><img src="https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/celestia.webp" alt="celestia-devtools" width="200" /></p>

<h1 align="center">Celestia Devtools</h1>

<p align="center"><strong>La disciplina mecánica para desarrollar la flota Celestia con muchos agentes de IA concurrentes</strong></p>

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
**Español** ·
[Русский](../ru/) ·
[العربية](../ar/)

</div>

`celestia-devtools` es el kit de herramientas de build y devtools compartido de la familia celestia-island — y, lo que es más importante, su **capa de disciplina**. Toda la familia la desarrollan muchas sesiones de agentes de IA que se ejecutan concurrentemente en máquinas compartidas, y casi todos los incidentes en ese mundo son incidentes de concurrencia: dos builds de debug peleándose por el mismo puerto CDP, una sesión que sobrescribe el cuerpo del PR de otra vía, una verificación «verificado» que pasa en vacío sobre la mitad de la flota. Los humanos no pueden supervisar todo eso; por eso las reglas se entregan como **herramientas** — hooks de git, controles locales, auditores, contratos de proceso con identidad verificada.

Se consume a través de justfile por `entelecheia`, `shittim-chest`, `evernight` y el resto de la familia, y funciona en dos contextos de operación:

| Edición | Quién hace cumplir la disciplina | Empieza aquí |
| --- | --- | --- |
| **Edición genérica (harness)** | El kit de herramientas en sí — más la propia disciplina del agente. Nada es gratis: instala los hooks, ejecuta los controles. | [Inicio rápido (harness genérico)](../getting-started/harness-edition.md) |
| **Edición Entelecheia** | El runtime de la plataforma ya aporta aislamiento por contenedores, límites de recursos, profundidad de seguridad y auto-iteración auditada; el kit cubre lo que el repositorio aún debe responder por sí mismo. | [Inicio rápido (entelecheia)](../getting-started/entelecheia-edition.md) |

> Aún en desarrollo; los comandos y recetas pueden cambiar en el futuro.

## Inicio rápido

```bash
# Instalar en modo editable (para desarrollo)
pip install -e .

# O instalar desde git
pip install git+https://github.com/celestia-island/celestia-devtools.git

# Ubicar las recetas justfile compartidas + instalar el hook commit-msg
celestia-devtools init

# Reproducir la lista de verificación de CI en local, en un solo comando
celestia-devtools gate
```

## Cómo se organiza la documentación

- **Por qué** ([agents at scale](../why/agents-at-scale.md)) — los modos de fallo de concurrencia que moldearon cada control, con los incidentes reales detrás.
- **Inicio rápido** ([quickstart](../getting-started/quickstart.md)) — instalación, `init`, hooks, primer control.
- **Guías** ([justfile](../guides/justfile.md)) — el uso diario: recetas justfile compartidas, entornos de gateway de desarrollo, asignación de puertos por aplicación, manejo de aplicaciones de escritorio, sandboxes e2e desechables.
- **Disciplina** ([commit governance](../discipline/commit-governance.md)) — la capa de cumplimiento: gobernanza de commits, control local, verificadores de estilo y controles de contenido (literales de cadena / registro P0 / fugas de dominio / escapes de TypeScript).
- **CI** ([workflows](../ci/workflows.md)) — workflows reutilizables, fijado de la cadena de suministro, auditorías de flota.
- **Operaciones** ([judge-fleet](../operations/judge-fleet.md)) — juicio de flota, notas de versión, logos de marca, despliegue en producción.
- **Referencia** ([CLI reference](../reference/cli.md)) — todos los comandos en una sola tabla.

## Acerca de esta página

**El inglés es la documentación canónica**; esta página es un resumen. Páginas detalladas traducidas:
[Resolución de problemas de build](./build-troubleshooting.md) ·
[Convención de mensajes de commit](./commit-message-convention.md) ·
[Política de diagramas](./diagram-policy.md).

## Licencia

Bajo la licencia [Synthetic Source License (SySL), Version 1.0](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE).
