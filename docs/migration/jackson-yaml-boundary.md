# 网关的 XML 和 JSON 依赖（2026-12-24）

本节更新 Linux 发行包的依赖结论。下方保留 10 月转换 Maven 构建时的原包记录，用于追溯当时的差异。

## JAXB 的解析条件

网关提供 Jakarta XML Binding 4.0.2。API 和运行库分别由 `jakarta.xml.bind-api` 和 `com.sun.xml.bind.jaxb-osgi` 提供。Jersey 与运行库必须能看到同一个 `jakarta.xml.bind.JAXBContext` 类。

旧版发行清单还带有 `tools.jackson.module.jackson-module-jaxb-annotations`。这个 Jackson 扩展要求 `javax.xml.bind`、`javax.xml.bind.annotation` 和 `javax.xml.bind.annotation.adapters`，三个包的版本范围均为 `[2.3,3)`。Jakarta 4 使用不同的包名。当前业务没有使用这个扩展，因此核心发行包、BOM 和兼容目标平台已移除它。增量构建也会清除原来的暂存文件。

第三方部署包如果仍要求 `javax.xml.bind`，应在该包的兼容性检查中单独处理。需要让 Jackson 读取 Jakarta 注解时，先评估 [FasterXML 为两种命名空间提供的模块](https://github.com/FasterXML/jackson-modules-base)，核实实际使用方和模块注册方式。

## Jackson 的使用方

| 使用方 | 依赖 | 维护要点 |
|---|---|---|
| JWT | `com.fasterxml.jackson` Core 和 Databind 2.23.1 | 网关 JWT Bundle 要求 `[2.19,3)`。保留共享注解但移除这两个 JAR 时，Equinox 将无法解析 JWT 对 Core 和 Databind 的必需导入。 |
| 新版 JSON 与 YAML | `tools.jackson` Core、Databind 和 YAML 3.3.1 | 两条线按 [Jackson 3 迁移指南](https://github.com/FasterXML/jackson/blob/main/jackson3/MIGRATING_TO_JACKSON_3.md) 共享 `com.fasterxml.jackson.core:jackson-annotations:2.23`。 |
| Container | 私有 Jackson 2.23.1 和注解 2.23 | docker-java 使用私有类加载器。嵌入文件名不带版本，非 clean 构建必须覆盖旧副本。 |
| YOFC OPC UA | 私有 YAML 3.3.1，从 Core 导入 SnakeYAML Engine 3.0.1 | 新 DP 需要 Jackson 3.3 和注解 2.23。先升级 Core，再升级应用 DP，验证热更新与冷启动。回退时先恢复匹配的旧应用与配置。 |

网关内嵌 [Auth0 java-jwt 4.6.2](https://github.com/auth0/java-jwt/releases/tag/4.6.2)。[官方 POM](https://repo.maven.apache.org/maven2/com/auth0/java-jwt/4.6.2/java-jwt-4.6.2.pom) 依赖 Jackson 2.22.3，网关使用兼容的 2.23.1。Maven 从 BOM 解析版本，构建时始终刷新私有的 `lib/java-jwt.jar`。兼容 P2 包单独声明同一版本。官方 JAR 没有 OSGi 导出声明。JWT 使用 Bundle 内的私有副本，避免从其他 Bundle 引入不同版本。源码目录不再跟踪二进制副本。

Equinox 中 JWT Bundle 显式导入 `javax.crypto`、`javax.crypto.spec` 和 `com.fasterxml.jackson.databind.cfg`。前两者由 JDK 提供，移除旧 JAXB 时仍需保留。Kura 的签发与验证服务继续使用 RS256。制品探针还测试内嵌库的 HS256、HS384、HS512 签发、验签和错误密钥拒绝，不改变网关接受的令牌算法。

[维护者计划在 5.0 切换到 Jackson 3](https://github.com/auth0/java-jwt/issues/730#issuecomment-7765678746)。正式版发布后，再核对 JWT 源码和清单、第三方强制与可选导入、Container 私有类路径及其他部署包。移除公共 Jackson 2 前，需以最终制品重跑 JWT 测试和下述检查。

使用 [Linux 网关解析探针](../../kura/distrib/src/test/resources/gateway-bundle-probe/README.md) 检查实际安装包。探针会报告缺失的导入，核对类加载来源，执行 XML、JSON、YAML 的读写以及 JWT RS256 和三种 HMAC 算法的签发与验签。随后检查运行中网关的 Bundle 清单与已安装的业务包。

### 旧 Eclipse PDE 源码工程

普通 Maven、IDEA 开发运行集和网关包由 `generate-resources` 生成 `target/classes/lib/java-jwt.jar`。只有从旧 Eclipse PDE 直接导入源码，按 `build.properties` 从源码目录取 `lib/` 时，才需要以下准备。先按工作空间说明安装构建父 POM、BOM 和依赖。在 Core 仓库根目录执行，切换版本后重新生成并刷新工程。

```sh
module=kura/org.eclipse.kura.core.token.jwt
mvn -Dmaven.repo.local="$HOME/.m2/repository" -f "$module/pom.xml" generate-resources &&
  mkdir -p "$module/lib" &&
  cp "$module/target/classes/lib/java-jwt.jar" "$module/lib/java-jwt.jar"
```

生成的本地副本由该模块的 `.gitignore` 排除。升级时核对 Maven BOM、兼容 P2 包和目标定义里的版本。使用 `EmbeddedJwtTest` 核实 Maven 依赖与打包输入一致。

---


## Jackson / YAML / JAXB 打包边界核对（2026-10-09）

迁移保持 Jackson 2/3 并存，不统一升级、替换或扩展业务包导出。

| 使用方 | 原有方式 | 迁移结果 |
|---|---|---|
| Kura 核心 / 既有第三方 | Jackson 2.22；Jakarta JAXB 4.0.2 | 版本、JAR 与原包一致 |
| YOFC / Vert.x | Jackson Core/Databind 3.2，annotations 2.22 | 保持原包及导入范围 |
| YOFC OPC UA YAML 配置 | 私有 `lib/jackson-dataformat-yaml-3.2.0.jar` + `lib/snakeyaml-engine-3.0.1.jar` | 两个嵌入 JAR 逐字节一致；未改成外部导入 |
| 核心发行目录的独立 YAML/JAXB 扩展 | `plugins/6/jackson-dataformat-yaml-3.2.0.jar`、`jackson-module-jaxb-annotations-3.2.0.jar` | 原样保留，不额外向公共运行集补库 |

对照源是默认 Maven 仓库中 **11:15 生成的迁移前 gateway ZIP/deb**，迁移时曾另存至工作空间外备份目录（已随迁移收尾删除）。不是以新构建反推旧行为。原包 216 个 JAR 的路径和 SHA256 与转换前记录全部一致；其中 Jackson、JAXB、SnakeYAML 的字节均未因迁移改变。

通过原发行包的 JAR 和原 Equinox 3.24.100，在隔离 framework storage 中运行真实解析器，独立的 YAML/JAXB 扩展同样分别缺少 `org.snakeyaml.engine.v2.*` / `javax.xml.bind` 公共包提供者。新 Docker 的相同诊断因此不能归因于迁移，也不代表 OPC UA 缺少 YAML 库：OPC UA 使用自己 bundle 的私有嵌入类。

这是原发行目录中额外扩展的解析状态，区别于业务功能故障。原仿真清单没有加载这两个独立扩展，全部目标 bundle 可解析。迁移保留该差异；发行验收必须单独报告这两个状态，不能声称全部发行 JAR 均已解析，也不能通过扩大导出或补公共依赖掩盖差异。

实验性新增 SnakeYAML Engine/JAXB API/Activation 公共依赖已撤回，未提交。后续若要清理重复扩展或正式启用独立扩展，应作为另外的交付边界变更评审。
