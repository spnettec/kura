# Kura 千资产网关的启动性能

## 时间边界

从发起 `systemctl start kura` 计时，停止旧进程的时间单独排除。使用同一份快照、同一组模拟驱动、同一堆上限，顺序测三轮并取中位数。以下三个终点分别计时。

1. 静态入口 `/console/` 返回完整入口页。
2. 登录后能读目录、包含版本和布局编辑能力的 Wires 拓扑、第一台资产的通道分页。
3. 通过四个 HTTPS 会话对每台资产读取一个通道，全部响应 SUCCESS。就绪后 26 秒再读一轮。

定位阶段时对齐日志的时间戳和网关本地启动时间。关注 `Loading init configurations`、`Snapshot replay`、REST 激活、脚本提供器注册、第一个资产、WireGraph 激活与更新完成、HTTP 服务及 Console 激活。两个标记之间可能包含其他服务和并行操作。

`Snapshot replay` 的三个时长按单调时钟计量。load 包含快照选择和读取，prepare 包含属性准备和已存在工厂配置的查找，apply 包含配置推送。配置条数是输入条数，包含策略允许跳过的项目。逐实例创建、注册和资产加载日志调整到 DEBUG，诊断时可为对应类临时开启。警告、审计和错误级别保持原状。

## Equinox CM

在组件注册期间，Felix SCR 为单例 PID 和工厂 PID 查询配置。原 Equinox 为每个候选项复制完整属性再匹配。千资产下，同一份包含大量通道属性的配置会被复制很多次。

`kura/org.eclipse.equinox.cm.yofc` 从 Equinox CM 1.6.400 的 Maven sources 制品编译，保留 EPL 头、about.html、资源和原有 OSGi 服务契约，使用独立 Maven 坐标和 bundle 版本。首次离线构建前应缓存对应的普通与 sources 两个 JAR。构建时在 ConfigurationStore 释放存储锁后插入一次候选预筛，源代码上下文不匹配时构建失败。升级上游时需核对 MANIFEST、补丁位置、上游源码引用和身份字段的不可变语义。

- 仅处理精确 `service.pid` 或 `service.factoryPid`，以及同字段的简单 OR。其他查询，包括转义、通配符及嵌套条件，保留原路径。
- 仍按原顺序遍历引用，用不可变 PID 剔除无关项。无长期缓存，无失效窗口。候选项仍由 Equinox 复核完整属性、删除状态和权限。
- 发布包、开发运行集和本仓库 Equinox 容器测试使用同一 CM。开发运行集沿用原目标文件名，避免升级时安装两个同名服务。`1.6.400.yofc01` 引入 PID 预筛，`1.6.400.yofc02` 增加首次写入优化。
- CM 的 `.cfg` 文件与 Kura 的 XML、增量快照分开管理。两种存储的写入和恢复需要分别验证。

## 配置持久化和 Wires

同一份图的两类写入走不同路径。恢复连线时，WireAdmin 为每条连线创建一份 CM 配置。保存布局时，Kura 将图写入配置服务，再把全网关已确认的配置和当前更新合并成快照。这两条路径的改动都在 Core，无需更换 Wires 包。

- Equinox 成功新建私有 store 目录，并为新配置独占创建了空的 `.cfg` 标记，才可直接发布第一代 `.cfg.1`。沿用 ReliableFile 的临时文件、校验和、刷盘和关闭步骤，避免为每个新文件再列出整个目录。现存目录及后续代次沿用原有扫描、轮换和回退。写入失败清理本次创建的标记及临时文件，不覆盖同名已有代次。
- 从 `1.6.400.yofc03` 起，新建 CM 存储目录时同步其父目录。`FirstGeneration.write` 通过 `closeIntermediateFile(true)` 要求临时文件同步成功，用同目录 `Files.move` 发布 `.cfg.1` 并同步目录，之后才返回成功。保留拒绝覆盖已有代次的行为。文件同步失败则中止，发布后目录同步失败会上报异常并保留原标记，后续更新继续使用同一标记。普通更新沿用上游策略。
- Linux 的验证需在独立文件系统上检查成功返回后的原始磁盘映像、注入同步错误和未完成序列化。Windows Java 文件通道不支持打开目录，跳过目录同步。文件系统、存储控制器和掉电保护会影响恢复结果，最终设备仍须单独验证。
- 批量采集时按 `kura.service.pid` 一次整理服务引用，本次读取结束后释放索引。仍通过原提供者读取实时值、校验类型、释放服务并遵守读取超时。缺失、失效或已改 PID 的注册使用原单项查询。未提交新密文的配置直接在独立副本上解码，省去额外的属性表复制。
- 快照仍覆盖未由本次编辑直接修改的配置。保持原 XML、累积增量、保留策略和同步写入边界。没有引入后台异步落盘或延迟提交。

可分别在 `kura/org.eclipse.equinox.cm.yofc` 和 `kura/org.eclipse.kura.core.configuration` 运行 Maven 测试。新测试 `FirstGenerationTest` 覆盖原始格式重读、更新、删除、写入失败与代次冲突，`BulkProviderLookupTest` 覆盖多次全量读取、引用释放、缺失和过期注册。

## 安装空间与双核参数

脚本 bundle 的内嵌 JAR 使用 STORE，避免 clean 启动重复解压外层 ZIP。2026-12-19 ARM64 实测安装空间增加约 113.5 MiB。空间优先的构建可在构建脚本提供器时传入 `-Dkura.script.bundle.compression=DEFLATE`，随后重新打 Core 包。27 个内嵌 JAR 的内容和类路径不变。

双核参数默认关闭，适用于经过实测的低并发小型 HotSpot 网关。后台启动脚本在没有显式 JVM 参数文件、没有已封存的 NM 参数时，识别 root 拥有的空标记。它启用 `-XX:+UseSerialGC` 和 `-XX:CompileThresholdScaling=3.0`，保留分层编译与 C2。标记的内容不会作为参数执行。前台及 debug 启动器保持原行为。Serial GC 的停顿和延迟编译对持续高吞吐、堆更大的系统需要另行评估。

以 root 在未启用该选项的测试机上执行。已有启动目录需保留其原有文件，检查目录为真实目录、属主 root:root 且模式 0755。

```sh
set -eu
d=/etc/kura-startup
test ! -L "$d"
if [ ! -e "$d" ]; then install -d -o root -g root -m 0755 "$d"; fi
test "$(stat -c '%u:%g:%a' "$d")" = 0:0:755
test ! -e "$d/compact-jvm" && test ! -L "$d/compact-jvm" || exit 1
install -o root -g root -m 0644 /dev/null "$d/compact-jvm"
systemctl restart kura
```

检查运行中的 JVM 参数。启动器切换为 Java 后再执行。

```sh
p=$(systemctl show kura -p MainPID --value)
tr '\0' '\n' <"/proc/$p/cmdline" | grep -E '^-Xms|^-Xmx|^-XX:[+]UseSerialGC|^-XX:CompileThresholdScaling'
grep -E '^(Threads|VmRSS|VmHWM):' "/proc/$p/status"
grep 'Snapshot replay:' /var/log/kura.log | tail -1
```

如需恢复默认 JVM，在确认空标记仍归本次试验所有后删除该文件，保留整个目录和其他 NM 文件。

```sh
rm /etc/kura-startup/compact-jvm
systemctl restart kura
```

## Java 21 资产初始化、脚本发现与 Web 服务

- 千资产启动会并发创建 WireAsset 配置。原来这些虚拟线程会分别打开同一个 Equinox ZIP 条目，读取只声明普通资产的 XML。在双核 Java 21 环境中观察到两个载体线程都在等待同一个 Bundle 文件锁，HTTP 页面已打开但通道一直为空。当前实现仅在 Core 自己的 WireAssetOCD 且只有已知的普通资产描述文件时跳过解析，沿用逐实例创建的 WireAsset 默认字段和本地化。额外的元数据资源和扩展类仍走原发现逻辑。修改普通资产 XML 的 Designate 时同时检查 WireAssetMetadataTest 的前提。
- Maven 模块 `kura/org.apache.aries.spifly.yofc` 使用独立的 org.eclipse.kura 坐标。首次离线构建前需要 Apache Aries SPI Fly Dynamic Bundle 1.3.7 的二进制和 sources。保留原始许可证、NOTICE、服务声明和其余类，按固定源码位置重新编译 ProviderBundleTrackerCustomizer。升级依赖时检查该位置以及 Equinox URL 的协议和资源来源。
- 仅当脚本提供者只声明 javax.script.ScriptEngineFactory、无附加 fragment，且三个本地描述符完整时才走按名称查找。保留原有的 SPI 注册、服务属性及生命周期。其他布局仍走原来的扫描。安装后检查运行日志中的 Python、Wasm、JavaScript 和 Groovy 四个工厂各注册一次。不要同时安装上游和定制的同名 SPI Fly Bundle。
- Jetty 在一次启动内共用同一 KeystoreService 返回的 KeyStore，按算法复用成功加载的 KeyManager 并向每个连接器返回独立的数组。各端口继续独立创建 SSLContext、配置双向认证和证书吊销检查。启动完成或失败时清除临时引用。后续重新加载和下一次启动重新向服务读取。没有更改密码、证书、信任策略或 HTTP 端口。
- 替换配置服务后，重新构建 `kura/tools/kura-offline-recovery` 再打包。独立恢复程序和运行时必须使用同一构建的配置库。保留安装包的配对校验。

双核试跑只保留 C1 编译时，全资产首读明显变慢。改变分层编译阈值和年轻代大小未取得稳定的启动优势。此版本保持原有的可选 compact-jvm 配置、Equinox clean 启动和两套 Web 入口。对比时同时记录登录、可编辑拓扑、通道分页和测点读通时间，避免在端口刚开始监听时就宣布启动完成。

## 可选的只读 Equinox 缓存

适用于已完成安装和配对、Bundle 集合稳定、使用 compact-jvm 的 Debian 网关。后台启动器仅在 systemd 私有配置目录和普通 compact-jvm 路径下尝试使用本机缓存。显式参数文件、封存的 NM 参数、前台调试和受控恢复保持原流程。安装新包不会自动训练或下载缓存。

每次启动仍执行原有的配对检查、安装状态查询、Bundle 列表生成和 API 版本校验。启动输入指纹包含实际配置、安装状态与版本、注册顺序、JDK、启动器和 Bundle 文件的真实路径与文件元数据。校验只读目录及文件属主、权限、类型、链接数和清单，按 SHA-256 核对缓存文件。失败后使用原始配置和正常的 JVM 参数。缓存发布依赖可信的管理员和训练现场，输入指纹不能代替软件包验签。不要跨机器复制或从不可信设备导入。

只读父目录仅保存框架索引、文件表和内嵌 JAR。保持 osgi.clean=true，每次重新创建子目录。不要把 org.eclipse.osgi 下的 data、CM 持久化配置、原生库或 config.ini 复制到父目录。无条件关闭 clean 可能将旧的运行状态带入本次启动。普通发布只读父目录的维护步骤如下。

1. 选择维护窗口，保存现场，在无其他软件安装、快照导入或恢复任务时执行。确认 Java 21、用户 kurad、服务 kura 和 compact-jvm 标记。已有缓存要停服务并移出后再训练。旧缓存和临时目录均须确认归属，下面的示例拒绝覆盖已有目录。
2. 以 root 进行一次干净启动，完成登录、拓扑、通道和实际读点检查后正常停止。框架索引可能在退出时才写出。不要从被强制终止的进程收集数据。

```sh
set -eu
cd /var/cache
test ! -e kura-startup-v1
test ! -e kura-startup-v1.new
test ! -e kura-main-framework/candidate
test -f /etc/kura-startup/compact-jvm
systemctl restart kura
```

3. 验证运行状态后执行以下命令。收集程序用服务账号运行。确认训练期间没有动态安装、更新或卸载 Bundle。仅在可信安装和可信服务账号的前提下，由管理员按独立副本发布。

```sh
set -eu
cd /var/cache
systemctl stop kura
trap 'systemctl start kura' EXIT
test "$(systemctl show kura -p ActiveState --value)" = inactive
test ! -e kura-startup-v1
test ! -e kura-startup-v1.new
runuser -u kurad -- python3 -I -B /opt/eclipse/kura/bin/kura_startup_cache.py prepare
cp -a --no-preserve=ownership kura-main-framework/candidate kura-startup-v1.new
test -z "$(find kura-startup-v1.new ! -type d ! -type f -print -quit)"
chown -hR root:kurad kura-startup-v1.new
chmod -R u=rwX,g=rX,o= kura-startup-v1.new
mv -T kura-startup-v1.new kura-startup-v1
sync
systemctl start kura
trap - EXIT
```

4. 检查命中。预期 clean 和 cascaded 均为 true，运行参数中有只读父目录。加载脚本引擎后，可从文件描述符看到父目录的 JAR。再次验证网关工作台和所有资产，再清理本次产生且不再使用的 candidate 副本。新软件包、JDK 或加载顺序变化后应重新训练。

```sh
p=$(systemctl show kura -p MainPID --value)
grep -E '^osgi\.(clean|configuration.cascaded)=' /var/cache/kura-main-framework/configuration/config.ini
tr '\0' '\n' <"/proc/$p/cmdline" | grep -E '^-Dosgi.sharedConfiguration.area=|^-XX:SharedArchiveFile='
ls -l "/proc/$p/fd" | grep '/var/cache/kura-startup-v1/'
du -sh /var/cache/kura-startup-v1 /var/cache/kura-main-framework/configuration/org.eclipse.osgi
```

5. 取消复用时停止服务，将本次缓存移到一个未占用的私有备份路径，再启动并确认配置文件恢复为 cascaded=false。若 JVM、框架或应用在校验通过后仍然无法正常运行，也可用这组命令回退。

```sh
set -eu
backup=$(mktemp -d /var/cache/kura-saved.XXXXXXXX)
systemctl stop kura
trap 'systemctl start kura' EXIT
mv /var/cache/kura-startup-v1 "$backup/"
systemctl start kura
trap - EXIT
```

### AppCDS 评估

网关已有 JDK 自带的基础类归档。动态归档可用 HotSpot 的 -XX:ArchiveClassesAtExit 在正常退出时训练，会延长这一次停机。需要试验时，使用独立临时参数文件保留 -XX:+UseSerialGC 和 -XX:CompileThresholdScaling=3.0，追加 -XX:ArchiveClassesAtExit=/var/cache/kura-main-framework/training.jsa。通过普通 KURA_JVM_ARGS_FILE 启用一次，正常停止后撤销临时设置。确认生成的文件属于本次可信训练，再将上文 prepare 改为 prepare --appcds。启动器会使用固定路径和 -Xshare:auto。查看 JVM 日志和 /proc 下进程的 maps，确认真实映射。不要从已封存的 NM 环境或受控恢复流程注入这些参数。

单独记录 JVM 启动前置阶段、工作台就绪和全量读点时间。对照组保持相同电源模式、堆上限、编译参数、历史和业务数据。动态归档与只读父目录叠加后可能没有额外收益，须按设备验证后再选用。
