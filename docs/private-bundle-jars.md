# Bundle 私有 JAR 的构建与复核

私有依赖的版本、分类器和目标路径以模块 POM 的 `copy-private-embedded-jars` 为准。保持手写 `META-INF/MANIFEST.MF` 的 `Bundle-ClassPath`，保留已有的根目录和 `lib/` 两套路径。Maven 在 `generate-resources` 阶段生成副本，源码目录无需提交这些 JAR。

## 修改依赖后

1. 为每个 `artifactItem` 设置 `<overWrite>true</overWrite>`。当版本变化但文件名不变时，旧文件可能比 Maven 缓存中的新版本时间戳更晚。
2. 检查 distrib 暂存阶段。`copy` 同样按条目设置覆盖，`copy-dependencies` 在对应执行中同时设置 `overWriteSnapshots` 和 `overWriteReleases`。如果移除或更名依赖，须另行清理失效的输出路径。覆盖同名文件不会删除改名前的文件。
3. 在多仓工作空间根目录运行下面的命令。第一条检查当前检出的 Core 和 sibling 的私有复制配置及 Git 索引。第二条要求指定模块已经构建，并逐字节核对生成的 JAR 与 Bundle 内的副本。

```sh
python3 -B kura/tools/testing/verify-private-jars.py
python3 -B kura/tools/testing/verify-private-jars.py --built \
  kura/kura/org.eclipse.kura.localization \
  kura/kura/org.eclipse.kura.script.provider \
  kura-camel/bundles/org.eclipse.kura.camel
```

4. 在隔离副本中先干净构建，再把私有 JAR 和 distrib 暂存 Bundle 替换为带标记的测试文件，修改时间设到未来。替换时先删除临时副本中的旧文件，避免写穿到 Maven 硬链接。第二次不执行 `clean`，核对所有目标文件与 Maven 解析结果，并检查新生成的 deb 和适用的 DP。Container 可直接运行 `python3 -B distrib/src/test/verify_incremental.py`。

## 旧 Eclipse PDE

Maven 和 IDEA 使用打包后的 Bundle。旧 PDE 工程的 `.classpath` 和 `build.properties` 有时引用模块根目录，有时引用 `lib/`。按实际需要从 `target/classes` 复制对应文件。先核对已有文件，避免覆盖个人定制库。以下示例在对应模块目录中执行，`cp -i` 会在目标已存在时提示。

```sh
# localization
mkdir -p lib
cp -i target/classes/lib/c10n-core-1.2.jar lib/

# Cloud MQTT provider，兼容根目录与 lib/ 的引用
mkdir -p lib
cp -i target/classes/protobuf-java.jar .
cp -i target/classes/protobuf-java.jar lib/
```

Camel、Artemis 和 NM 已在 `target/classes` 和 `target/classes/lib` 同时生成副本。脚本引擎和 Web2 的副本在 `target/classes`。切换版本后重新核对旧 PDE 引用的文件。不要用整个 Maven 缓存或其他模块的同名 JAR 代替当前模块生成的文件。
