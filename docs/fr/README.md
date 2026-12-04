<!-- markdownlint-disable MD033 MD041 MD036 -->
<p align="center"><img src="https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/celestia.webp" alt="celestia-devtools" width="200" /></p>

<h1 align="center">Celestia Devtools</h1>

<p align="center"><strong>La discipline mécanique pour développer la flotte Celestia avec de nombreux agents IA concurrents</strong></p>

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
**Français** ·
[Español](../es/) ·
[Русский](../ru/) ·
[العربية](../ar/)

</div>

`celestia-devtools` est la boîte à outils de build et de devtools partagée de la famille celestia-island — et, plus important encore, sa **couche de discipline**. Toute la famille est développée par de nombreuses sessions d'agents IA qui s'exécutent en parallèle sur des machines partagées, et la plupart des incidents dans ce monde sont des incidents de concurrence : deux builds de debug se disputant le même port CDP, une session écrasant le corps de PR d'une autre voie, une vérification « vérifié » passant à vide sur la moitié de la flotte. Personne ne peut superviser tout cela ; les règles sont donc livrées sous forme d'**outils** — hooks git, barrières locales, auditeurs, contrats de processus à identité vérifiée.

Elle est consommée via justfile par `entelecheia`, `shittim-chest`, `evernight` et le reste de la famille, et fonctionne dans deux contextes d'exécution :

| Édition | Qui fait respecter la discipline | Commencer ici |
| --- | --- | --- |
| **Édition générique (harness)** | La boîte à outils elle-même — plus la discipline propre de l'agent. Rien n'est gratuit : installez les hooks, exécutez les barrières. | [Démarrage rapide (harness générique)](../getting-started/harness-edition.md) |
| **Édition Entelecheia** | Le runtime de la plateforme fournit déjà l'isolation par conteneurs, les limites de ressources, la défense en profondeur et l'auto-itération auditée ; la boîte à outils couvre ce à quoi le dépôt doit encore répondre lui-même. | [Démarrage rapide (entelecheia)](../getting-started/entelecheia-edition.md) |

> Toujours en développement ; les commandes et recettes peuvent changer à l'avenir.

## Démarrage rapide

```bash
# Installation en mode éditable (pour le développement)
pip install -e .

# Ou installation depuis git
pip install git+https://github.com/celestia-island/celestia-devtools.git

# Mettre en place les recettes justfile partagées + installer le hook commit-msg
celestia-devtools init

# Reproduire localement la liste de vérifications CI, en une seule commande
celestia-devtools gate
```

## Comment la documentation est organisée

- **Pourquoi** ([agents at scale](../why/agents-at-scale.md)) — les modes de défaillance liés à la concurrence qui ont façonné chaque barrière, avec les incidents réels derrière elles.
- **Démarrage rapide** ([quickstart](../getting-started/quickstart.md)) — installation, `init`, hooks, première barrière.
- **Guides** ([justfile](../guides/justfile.md)) — le quotidien : recettes justfile partagées, environnements de passerelle de dev, allocation des ports par application, pilotage des applications de bureau, sandbox e2e jetables.
- **Discipline** ([commit governance](../discipline/commit-governance.md)) — la couche d'application des règles : gouvernance des commits, barrière locale, vérificateurs de style et barrières de contenu (littéraux de chaînes / registre P0 / fuites de domaine / échappements TypeScript).
- **CI** ([workflows](../ci/workflows.md)) — workflows réutilisables, épinglage de la chaîne d'approvisionnement, audits de flotte.
- **Opérations** ([judge-fleet](../operations/judge-fleet.md)) — jugement de flotte, notes de version, logos de marque, déploiement en production.
- **Référence** ([CLI reference](../reference/cli.md)) — toutes les commandes dans un seul tableau.

## À propos de cette page

**L'anglais est la documentation canonique** ; cette page est un résumé. Pages détaillées traduites :
[Diagnostic des builds](./build-troubleshooting.md) ·
[Convention des messages de commit](./commit-message-convention.md) ·
[Politique des diagrammes](./diagram-policy.md).

## Licence

Sous licence [Synthetic Source License (SySL), Version 1.0](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE).
