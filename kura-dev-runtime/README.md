# 独立 Equinox 开发运行目录

此模块提供完整 workspace 的独立开发运行目录。`runtime.json` 固定现有桌面仿真的 bundle、Maven 坐标和启动级别，Maven 只从仓库收集明确列出的 JAR。它不读取 Eclipse、PDE workspace 或 `.target`。`workspace` profile 聚合约定的所有 sibling 与 YOFC；缺少仓库时 Maven 明确失败。

要求 JDK 21、Maven 3.10（公共入口兼容 3.9）、Python 3.9+。`.run` 沿用 IDEA 当前项目的 Maven 设置；使用隔离仓库时，在 Maven 设置中指定 Local repository，CLI 对应设置 `KURA_MAVEN_REPO`。

```sh
mvn -f build-support/pom.xml install
mvn -Pworkspace -pl :kura-workspace,:kura-dev-runtime -am install -DskipTests -DskipITs
kura-dev-runtime/run.sh --no-build
```

指定隔离缓存时，先将公共 parent/BOM 和所需产物安装到该缓存；然后：

```sh
KURA_MAVEN_REPO=/absolute/path/to/repository kura-dev-runtime/run.sh
```

## 在 IntelliJ IDEA 调试

1. 从仓库根 POM 导入项目，在 Maven 面板启用 `workspace`，把项目和 Maven 的 JDK 都设为 21。
2. 在 Run/Debug Configurations 中选择下表的共享配置，点击 Debug。两套配置都保留 YOFC 运行库和业务 Bundle。IDEA 的运行前 Maven 任务会按选择组装运行集，组装失败会停止启动。
3. 等待 Jetty 和 REST 会话服务就绪，从下表打开控制台。使用该开发目录的网关账号登录。可在「OSGi 清单」中检查 Bundle，或在组件激活、业务方法处设置断点。
4. 切换配置前先停止当前实例。两个配置共用 `target/runtime`、端口和 `~/.kura-dev/macos`。实际端口取自当前快照，主端口见 `target/runtime/launch.json`。

| IDEA 调试配置 | 运行时加载 | 默认入口 |
| --- | --- | --- |
| [Kura macOS](../.run/Kura%20macOS.run.xml) | React | [React](https://localhost:8443/console/)。旧 Web2 书签跳转到 React。 |
| [Kura macOS Dual](../.run/Kura%20macOS%20Dual.run.xml) | React 和 Web2（GWT） | [React](https://localhost:8443/console/) 和 [Web2 登录](https://localhost:8443/admin/auth)，登录后进入 [Web2 控制台](https://localhost:8443/admin/console)。 |

Web2 按运行集选装。选择 Dual 时，`web2-compat` 构建旧前端，`-Dkura.dev.ui=dual` 将 Web2 和 CSV 依赖加入运行集。切回默认配置会重新组装纯 React 运行集。可在 `target/runtime/profile.json` 查看本次启动的 `ui` 值。

首次准备空数据目录时，JDK 的 `keytool` 为本机生成有效期为一年的自签名 HTTPS 证书，适用于 `localhost`、`127.0.0.1` 和 `::1`。开发机默认不信任这张证书，先核对本机证书。原有快照和密钥库会保留。若有密钥库却缺少对应快照，恢复配套快照或另选一个空的 `KURA_DEV_HOME`。

### 按快照选择登录入口

`org.eclipse.kura.http.server.manager.HttpService` 决定监听哪些端口。`org.eclipse.kura.internal.rest.provider.RestService` 决定哪些端口可用 REST 会话。两个控制台的会话配置相互独立。

| 快照中的监听项 | 示例 | React 行为 |
| --- | --- | --- |
| `http.ports` | [8080](http://localhost:8080/console/) | 可加载页面和主题。只有 `allowed.ports` 明确列出 8080 且启用会话及密码认证，才显示密码表单。HTTP 会明文传输密码和管理请求。 |
| `https.ports` | [8443](https://localhost:8443/console/) | 常用密码登录入口。若证书登录可用，绿色登录按钮下方有“前往证书登录端口”链接。 |
| `https.client.auth.ports` | [8444](https://localhost:8444/console/) | 浏览器须先出示受信的客户端证书。点击“使用客户端证书登录”，证书主题的 CN 须对应网关账号。 |

例如，监听 8080、8443、8444 且 REST 只放行 8443、8444 时，访问 8080 会提示“当前端口未开放登录”。清空 REST 端口列表也不会授权 HTTP 会话。HTTPS 沿用原有空列表规则。主密钥操作仅使用 HTTPS。代理应通过 TLS 连接网关的 HTTPS 端口，转发头不能替代网关连接上的 TLS。

可在普通 HTTPS 入口查看 [登录方式](https://localhost:8443/services/session/v1/authenticationInfo)。若证书链接缺失，检查 `session.management.enabled`、`auth.certificate.enabled`、客户端证书监听端口和 REST 允许端口。启用密码登录还需要 `auth.password.enabled`。刚启动时若 REST 尚未就绪，等待服务注册后重新读取。

旧开发快照若缺少 REST 允许端口或沿用设备的 `443,4443`，且两类 HTTPS 各有一个监听端口，组装时会新增一份编号快照，将 REST 端口对齐到这两个 HTTPS 端口。原快照和自定义限制会保留。工具不会自动加入 HTTP 端口。仅基础发行时在仓库根目录运行 `KURA_BUILD_SCOPE=base BUILD_DOCKER=0 ./build-all.sh`，该模式跳过业务模块和 IDEA 运行集。

共享应用启动配置同时传入 `-DskipTests -DskipITs`：Surefire 和 Failsafe 3.6 分别使用
这两个开关。即使 Maven 面板同时选中了 `osgi-it`，启动前仍只做增量打包。
测试验收另外执行 `mvn -Posgi-it verify` 或 `RUN_TESTS=1 RUN_IT=1 ./build-all.sh`。

## 本机控制台模式

工作空间、IDEA 默认收集的运行集和 `run.sh` 都使用纯 React。兼容版同时提供 React 和 Web2。需要旧 GWT 页面、RPC 或原站点定制时显式选择 `dual`。可在构建时指定 `KURA_UI_MODE`，启动脚本的 `--ui` 优先。

```sh
# 仓库根目录，先停止使用同一开发目录的旧进程
KURA_MAVEN_REPO="$HOME/.m2/repository" kura-dev-runtime/run.sh
# 兼容版
KURA_MAVEN_REPO="$HOME/.m2/repository" kura-dev-runtime/run.sh --ui dual
# 复用上一次组装的双入口运行集
kura-dev-runtime/run.sh --no-build --ui dual
```

| 模式 | Maven 根 POM 选择参数 | 入口 |
| --- | --- | --- |
| 默认 `react` | `-Pworkspace` | `/console/`。旧登录与控制台书签跳转到 React。 |
| 兼容 `dual` | `-Pworkspace,web2-compat -Dkura.dev.ui=dual` | `/console/` 和 `/admin/auth` |
| 历史 `web2` | `-Pworkspace -Dkura.ui.reactOnly=false -Dkura.dev.ui=web2` | 仅 Web2，无需 React 源码或 Node.js。 |

将对应参数用于本文开头的 `-pl :kura-workspace,:kura-dev-runtime -am install` 命令。带 React 的模式在同一轮 Maven 构建中组装页面资源。使用相邻的 `kura-management-console/frontend/react` 和 Node.js 24.15.0、npm，或提供 `KURA_EMBEDDED_ZIP` 绝对路径和可信的 `KURA_EMBEDDED_SHA256`。IDEA 构建前任务也需要能访问这些输入。

复用运行集时把 `--no-build` 放在首位并选对版本。运行集清单与目标模式不一致时先重新组装。不要清理正在运行的 `target/runtime`。

完整构建和回退说明见工作空间的 `kura-management-ui/docs/react-console-20261220/deployment.md`。

## 独立 agent 的 Netplan 网络配置

> 2026-11-05 起 Netplan 不再是默认方向（保留 NetworkManager 为系统网络后端，见工作空间根 `AGENTS.md`）；本变体作为显式开发运行集保留，代码未删除。

默认 `none` 继续使用现有仿真运行集。显式选择 `netplan` 时，在相同核心、sibling 和 YOFC
清单上加入 `org.eclipse.kura.management.bridge` 与 `org.eclipse.kura.netplan`，启动前固定
`kura.networking.provider=netplan` 和原网络配置 PID 的外部归属。旧 NM、linux.net、防火墙、
threat manager 不允许同时进入该变体（NM 内含 ModemManager/GNSS 实现）；清单冲突直接失败。
`network-providers.json` 是此选择的来源，Maven 收集两个变体明确列出的 artifact，默认不激活新 provider。

Netplan 运行集位于 `target/runtime-netplan/`，默认数据目录为 `~/.kura-dev/<profile>-netplan`，
与原 `target/runtime/` 及数据目录分开。联调建议指定新的隔离数据目录：

```sh
KURA_DEV_HOME=/absolute/isolated/kura-home \
KURA_MANAGEMENT_SOCKET=/run/kura-management-agent/control.sock \
KURA_MANAGEMENT_AGENT_USER=root \
  mvn -f kura-dev-runtime/pom.xml package \
  -Dmaven.repo.local=/absolute/cache -Dkura.dev.profile=linux -Dkura.dev.network-provider=netplan

KURA_DEV_HOME=/absolute/isolated/kura-home KURA_DEV_NETWORK_PROVIDER=netplan \
  kura-dev-runtime/run.sh --no-build
```

macOS 使用 `-Dkura.dev.profile=macos`，并指定实际 agent socket 和 OS 用户。
`KURA_HTTP_PORT`、`KURA_HTTPS_PORT` 和 `KURA_CLIENT_AUTH_PORT` 同原机制；构建、prepare/run 时
须传入相同环境。`run.sh --network-provider netplan` 也会让前置 Maven 和启动器选择相同变体。
Maven clean 会检查两个运行目录，任一 JVM 运行或暂停时均拒绝清理。

本机桥接默认验证 agent 的 OS 用户 `root`，不使用 Kura Web 账号。agent 侧仍须登记实际 Kura UID；
未配置 `AGENT_KURA_NETWORK_INTERFACES` 时拒绝网络委托，显式空值仅供观测，非空值仅能是已受管接口子集。
启用此 Kura profile 不会修改 Netplan、授予接口管理权或自动停用 NM/cloud-init。
这是明确的开发运行变体；正式 deb 选择、包生命周期及实际发行矩阵另行验收。

`target/runtime/` 内包含 launcher、framework、plugins、生成配置与 `inventory.json`（坐标、bundle 版本、SHA256）。可直接比对清单确认加载来源。停止 Run/Debug 后再执行 package/clean；即使 JVM 暂停在 Jetty 启动之前，工具也拒绝替换正在使用的目录。

用户数据默认保存在 `~/.kura-dev/macos` 或 `~/.kura-dev/linux`，可以设置 `KURA_DEV_HOME`；不允许放在本模块的 target 内。已有 snapshot/密钥不会因初始化或 Maven clean 被覆盖。日志位于数据目录的 `logs/`。

IDEA 应用配置中的环境变量只传给启动的 JVM；`Before launch` 的 `Run Maven Goal`
不会继承其中的 `KURA_DEV_HOME`。使用非默认数据目录时，先在终端显式传入
`KURA_DEV_HOME` 执行上面的 Maven 组装命令，并核对 `target/runtime/jvm.args`
中的 `kura.home`、`kura.data` 和 `kura.snapshots`，然后在个人复制的本地
IDEA 配置中移除运行前 Maven 步骤再启动。不要在应用运行时重组装同一个
`target/runtime`。
隔离的 Mac IDEA 启动与重启验收记录见
[2026-10-10 验收证据](../docs/testing/mac-idea-application-restart-validation-20261010.json)。

新建开发目录默认使用 8080、8443、8444。已有快照按端口数组启动，数组为空时该类监听关闭，`launch.json` 对应值为 `null`。多个端口都会检查占用情况，首个端口写入启动描述。显式设置 `KURA_HTTP_PORT`、`KURA_HTTPS_PORT`、`KURA_CLIENT_AUTH_PORT` 会覆盖对应数组的首个端口或向空数组加入首个端口，变更写入新编号的快照。初始模板禁止自动连接外部 MQTT，并禁用桌面不具备的时钟、看门狗和 GPS。

更换 `KURA_DEV_HOME` 后先重新组装，避免旧 Equinox 缓存带入另一套账号和端口策略。缓存归属不一致时 `--no-build` 会停止并提示重新组装。IDEA 的运行前任务已包含这一步。

CLI 调试可以运行 `python3 kura-dev-runtime/tools/runtime.py run --debug-port 5005`，仅监听本机，等待调试器连接。正常停止使用 Ctrl-C；Gogo `close` 只停框架，旧组件线程可能仍存活。

显式导入旧仿真数据时，先停止旧运行进程。支持包含 `user/snapshots` 的标准 Kura 数据目录，以及 Eclipse 仿真器的 `snapshots/`、`user/security/`、`camel/` 布局。目标必须为空；只复制 user/data、快照及 Camel 路由和脚本，不复制框架缓存、旧 bundle 或 PDE 元数据。旧目录保留不动。快照须为可读 XML；加密快照须先用原环境导出。快照和 Camel 文本中的绝对路径按原数据根目录重定位；从另一台电脑拷贝的目录可额外指定 `--old-home /原电脑/数据目录`。

```sh
KURA_DEV_HOME=/new/isolated/data python3 kura-dev-runtime/tools/runtime.py import-data \
  --source /old/kura-data --old-home /previous/machine/kura-data
```

导入是显式操作，不会在正常构建中自动读取旧 Eclipse 数据。导入后保留原业务配置，启动前请核对连接目标；自动测试和默认全新 profile 使用本地模拟端点。

导入到默认 profile 前，先把已有 `~/.kura-dev/macos` 整体改名备份，再以该路径为目标导入。导入后的布局为：

| 内容 | macOS 默认路径 |
|---|---|
| 配置快照、账户和 Wires 配置 | `~/.kura-dev/macos/user/snapshots/` |
| HTTPS / SSL 密钥库 | `~/.kura-dev/macos/user/security/` |
| Camel 路由和初始化脚本 | `~/.kura-dev/macos/camel/` |
| 数据库及其他运行数据 | `~/.kura-dev/macos/data/` |
| 日志 | `~/.kura-dev/macos/logs/` |

共享的 `Kura macOS` IDEA 配置默认读取此目录，无需修改 `.run`。旧配置若使用 443/4443，可在首次 prepare 时显式映射到开发端口；会生成新快照，不覆盖导入的原快照：

```sh
KURA_HTTP_PORT=8080 KURA_HTTPS_PORT=8443 KURA_CLIENT_AUTH_PORT=8444 \
  python3 kura-dev-runtime/tools/runtime.py prepare --profile macos
```
