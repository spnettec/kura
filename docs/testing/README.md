# docs/testing — 2026-10 上游测试恢复证据集（已结束）

本目录是 2026-10-09～10-11 “Kura Maven/IDEA 迁移后的上游测试恢复”任务的**已结束证据集**，
共 121 个文件（67 个 `.md`，含本页；54 个 `.json` 回执）。任务状态：知识库
`tasks/Kura-Maven-IDEA上游测试恢复-2026-10-11续接`（2026-10-11 concluded，2026-10-25 复核确认）。

## 怎么用这个目录

- **不要把这里的测试计数、待验收条数、“尚未/正在”当作当前状态。** 它们描述的是 2026-10-10/11
  当时的仓库；之后的变更（分支统一、上游合并、管理体系改造）以知识库 `Session Summaries.md` 为准。
- **不要删除或改写。** 知识库的 10-10/10-11 交接笔记按路径引用本目录的 JSON 回执（如
  `upstream-test-inventory.json`、`upstream-test-resume-audit-20261011.json`、
  `camel-vertx-upgrade-validation-20261011.json`、`current-workspace-ci-validation-20261011.json`）作为
  冷读复核依据，文件之间也互相引用。
- 仍然有效的约束类结论（用户决定）：
  - `triton-validation-scope-decision-20261011.md` — 用户排除后续 Triton 测试，不追加、不记为通过。
- 仍在被代码或其他文档引用、属于“现行说明”的文件：
  - `idea-test-setup.md` — IDEA 测试/调试环境搭建（`tools/ide/setup-idea.sh` 与知识库引用）。
  - `idea-junit-acceptance.md`、`linux-idea-application-acceptance.md` — IDEA JUnit / Linux GUI 应用验收记录
    （根 `README.md`、`docs/migration/README.md` 引用）。
  - `configuration-runtime-test-restoration.md` — `kura-osgi-tests` 的配置场景说明（其 README 引用）。
  - `system-tamper-endpoint-test-restoration.md` — `kura-endpoint-tests` 的 tamper 场景说明（其 README 引用）。
  - `debian-data-retention.md` — `kura-core` 移除时的数据保留行为（2026-11-22，现行代码约束）。
- 其余 `*-restoration.md` / `*-validation-*.json` / `*-audit*` / `*-fix.md` 是逐模块的恢复记录与回执，
  入口是 `upstream-test-restoration.md`（总表）与 `upstream-test-inventory.json`（清单）。
- 各 sibling 仓库的 `docs/testing/upstream-restoration.md` 是同一任务在对应仓库的记录，性质相同。
