<!-- markdownlint-disable MD033 MD041 MD036 -->
<p align="center"><img src="https://raw.githubusercontent.com/celestia-island/celestia-island.github.io/main/res/logos/celestia.webp" alt="celestia-devtools" width="200" /></p>

<h1 align="center">Celestia Devtools</h1>

<p align="center"><strong>طبقة انضباط ميكانيكية لتطوير أسطول Celestia بواسطة عدد كبير من وكلاء AI المتزامنين</strong></p>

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
[Русский](../ru/) ·
**العربية**

</div>

`celestia-devtools` هي مجموعة أدوات البناء والتطوير المشتركة لعائلة celestia-island — والأهم من ذلك، أنها **طبقة الانضباط** الخاصة بها. تُطوَّر العائلة بأكملها بواسطة جلسات وكيل AI كثيرة تعمل بالتزامن على أجهزة مشتركة، ومعظم الحوادث في هذا العالم هي حوادث تزامن: بناءان debug يتنازعان منفذ CDP نفسه، وجلسة تغطي على نص PR الخاص بمسار آخر، وفحص «تم التحقق» يمرّ فارغًا على نصف الأسطول. لا يمكن للبشر مراقبة ذلك كله، لذا تُشحَن القواعد على شكل **أدوات** — خطّافات git، وبوابات محلية، ومدقّقون، وعقود عمليات بهوية مُتحقَّق منها.

تُستهلَك عبر justfile من قِبل `entelecheia` و`shittim-chest` و`evernight` وبقية العائلة، وتعمل في سياقَي تشغيل:

| الإصدار | من يضمن الانضباط | ابدأ من هنا |
| --- | --- | --- |
| **الإصدار العام (harness)** | الأدوات نفسها + انضباط الوكيل الذاتي — لا شيء مجاني: ثبّت الخطّافات وشغّل البوابات | [البداية السريعة (harness عام)](../getting-started/harness-edition.md) |
| **إصدار Entelecheia** | بيئة تشغيل المنصة توفّر مسبقًا عزل الحاويات وحدود الموارد وعمق الأمان والتكرار الذاتي المدقَّق؛ وتغطي مجموعة الأدوات ما ما زال على المستودع أن يجيب عنه بنفسه | [البداية السريعة (entelecheia)](../getting-started/entelecheia-edition.md) |

> لا تزال قيد التطوير؛ قد تتغير الأوامر والوصفات مستقبلًا.

## البداية السريعة

```bash
# تثبيت في وضع قابل للتحرير (للتطوير)
pip install -e .

# أو التثبيت من git
pip install git+https://github.com/celestia-island/celestia-devtools.git

# تجهيز وصفات justfile المشتركة + تثبيت خطّاف commit-msg
celestia-devtools init

# إعادة إنتاج قائمة فحوص CI محليًا في أمر واحد
celestia-devtools gate
```

## تنظيم الوثائق

- **لماذا** ([agents at scale](../why/agents-at-scale.md)) — أنماط إخفاق التزامن التي شكّلت كل بوابة، والحوادث الحقيقية وراءها.
- **البداية السريعة** ([quickstart](../getting-started/quickstart.md)) — التثبيت و`init` والخطّافات وأول بوابة.
- **الأدلة** ([justfile](../guides/justfile.md)) — واجهة العمل اليومية: وصفات justfile مشتركة، وبيئات بوابة التطوير، وتخصيص منافذ لكل تطبيق، وقيادة تطبيقات سطح المكتب، وصناديق e2e مخصصة للاستخدام الواحد.
- **الانضباط** ([commit governance](../discipline/commit-governance.md)) — طبقة الإلزام: إدارة commits، والبوابة المحلية، وفاحصات الأسلوب، وبوابات المحتوى (السلاسل النصية الحرفية / سجل P0 / تسلل المجالات / هروبات TypeScript).
- **CI** ([workflows](../ci/workflows.md)) — workflows قابلة لإعادة الاستخدام، وتثبيت سلسلة التوريد، وتدقيق الأسطول.
- **العمليات** ([judge-fleet](../operations/judge-fleet.md)) — أحكام الأسطول، وملاحظات الإصدار، وشعارات العلامة، والنشر الإنتاجي.
- **المرجع** ([CLI reference](../reference/cli.md)) — كل الأوامر في جدول واحد.

## عن هذه الصفحة

**الإنجليزية هي الوثيقة المرجعية الوحيدة**؛ وهذه الصفحة ملخص. الصفحات المعمقة المترجمة:
[تشخيص البناء وإصلاحه](./build-troubleshooting.md) ·
[اتفاقية رسائل commit](./commit-message-convention.md) ·
[سياسة المخططات](./diagram-policy.md).

## الترخيص

مرخص بموجب [Synthetic Source License (SySL), Version 1.0](https://github.com/celestia-island/celestia-devtools/blob/master/LICENSE).
