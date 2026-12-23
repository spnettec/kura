# Debian 网关的 DNS 与 DHCP 升级检查

`bind9` 提供 DNS 服务 `named.service`。Kura 的 DHCP 服务使用 `dnsmasq-base`
提供的 `/usr/sbin/dnsmasq` 和独立配置，`port=0` 关闭该进程的 DNS 功能。
未配置 DHCP 地址池时，`kura-dhcp.service` 可以处于未运行状态。

旧版 Core 和 Networking 可能另外拉入 `dnsmasq` 包。它会启用全局
`dnsmasq.service`，默认通配监听 53 端口，与 BIND 或系统解析器争用。
仅升级依赖不会移除既有包。安装脚本保留管理员的 DNS、DHCP 和 PXE 服务。

1. 备份现场配置，再升级 Core 和当前已安装的 Networking。新版 Core
   [合并原有的框架配置](../../../docs/management-core-upgrade-preservation-20261118.md#框架配置与授时)。
   升级后核对 `kura.configuration.revision.large.pids` 和现场快照策略。
   如果更早的升级已经丢失了自定义行，从备份恢复相应设置，避免覆盖整个新模板。
   核对软件包，确认没有其他软件依赖完整的 `dnsmasq`，且 `dnsmasq-base` 仍在。

   ```sh
   dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Depends}\n' 'kura-*' dnsmasq-base \
     | grep -E '^ii +(kura-core|kura-networking|dnsmasq-base) '
   dpkg-query -W -f='${Status}\n' dnsmasq
   ```

   若 `dnsmasq` 没有安装，直接执行第 5 步。若仍为 `install ok installed`，继续核对。

   ```sh
   apt-mark showauto dnsmasq
   apt-cache rdepends --installed --important dnsmasq
   systemctl cat dnsmasq.service
   sudo ss -luntp 'sport = :53'
   sudo dpkg -V dnsmasq
   ```

2. 查阅安装历史、服务覆盖项、`/etc/default/dnsmasq`、`/etc/dnsmasq.conf`、
   `/etc/dnsmasq.d/` 及其引用的配置。自动安装标记本身不足以判断服务闲置。
   若有业务依赖或归属不明，保留该包并与管理员确认监听地址和服务分工。
3. 仅当确认它由旧包自动带入且无人使用时，模拟移除。计划应只删除
   `dnsmasq`，保留 Core、Networking、`dnsmasq-base`、BIND 和系统解析器。

   ```sh
   sudo apt-get -s --no-auto-remove remove dnsmasq
   ```

4. 确认计划后，先取消全局服务的自启动，再移除服务包并保留配置文件。
   若先删除服务包，部分系统会留下失效的启动链接或 SysV 启用状态。

   ```sh
   sudo systemctl disable --now dnsmasq.service
   sudo apt-get --no-auto-remove remove dnsmasq
   systemctl show dnsmasq.service -p LoadState -p ActiveState
   ```

5. 确认 BIND 监听地址、系统解析和 DHCP 语法。用站点允许解析的域名替换
   `example.org`。若递归查询受限，改用 BIND 本地权威记录。系统的 hosts 文件
   不能保证 BIND 也提供同名记录。重启后再检查一次。

   ```sh
   sudo apt-get check
   sudo dpkg --audit
   sudo /usr/sbin/dnsmasq --test --conf-file=/etc/kura/dhcp-service/dnsmasq.conf
   systemctl --failed
   sudo ss -luntp 'sport = :53'
   getent ahostsv4 example.org
   # 已安装 dig 且 BIND 监听 127.0.0.1 时
   dig @127.0.0.1 example.org. A +notcp
   dig @127.0.0.1 example.org. A +tcp
   ```

## 53 端口正常，重启后首次递归查询却返回 SERVFAIL

先分开查系统解析器和 BIND。`getent` 可能走 systemd-resolved，成功也无法
证明 BIND 能完成递归。记录开机后的**第一次**查询，后续请求可能复用缓存。
以下示例适用于允许直接递归、监听回环地址的主机。换用站点允许的已签名域名。

```sh
cat /proc/sys/kernel/random/boot_id
ip -6 route show default
sudo journalctl -b -u named -o short-monotonic --no-pager
dig -r @127.0.0.1 example.org. A +norecurse +tries=1
dig -r @127.0.0.1 example.org. A +dnssec +nocdflag +tries=1 +time=25
dig -r @::1 example.org. AAAA +tcp +dnssec +nocdflag +tries=1 +time=25
```

冷缓存下首条 `dig` 应没有目标地址。后两条检查 `NOERROR`、地址记录、`ad` 标志及
`RRSIG`。`+time=25` 仅用于观察单次请求最终得到的应答。另行记录实际耗时，
区分客户端先超时和服务器明确返回 `SERVFAIL`。若只有本地 IPv6 路由，
检查目标权威服务器是否可达。单条 `network unreachable` 不足以确诊。
在隔离实例上用相同的根提示和空缓存对照，检查调试日志是否出现
`exceeded max queries`。BIND 9.20.24 默认每个名字允许 50 次迭代查询，
不可达的 IPv6 尝试可能在拿到答案前耗尽额度。

### 新版 Core 如何选择上游

先按[独立网关的 BIND 递归解析](../../../docs/bind-recursion.md)检查
`kura-bind-recursion.service` 的日志和根区状态。标准独立站点会自动按出口
切换上游协议并使用根区镜像。已经由服务管理的文件无需手动替换。
下列手工示例适用于没有该服务的旧版或已明确退出自动管理的独立站点。

### 仅有 IPv4 外网的站点

确认上述原因后，可在 BIND 对应的 `options` 或 `view` 中设置
`query-source-v6 none;`。这只限制向上游查询的传输，仍可监听 IPv6、
返回 AAAA 记录并执行 DNSSEC 校验。不要把它作为所有网关的安装默认值。

在 Ubuntu 26.04 的独立递归实例上，Kura 会核对 `/etc/default/named`、
`named.conf` 和 `named.conf.options` 的发行版原文。若主配置保留
`named.conf.root-hints`，且全机只有其中一个根提示区、无其他视图、
本地区或转发器，可备份该文件，再在该文件内将原有根提示区放入同一个视图。
保留原来的根提示文件路径。以下是该布局的完整示例。

```conf
view "site-recursion" IN {
    query-source-v6 none;
    zone "." {
        type hint;
        file "/usr/share/dns/root.hints";
    };
};
```

运行 `sudo named-checkconf -z`，通过后用 `sudo systemctl reload named`
加载。新视图有独立的信任锚状态，使用 `sudo rndc managed-keys status`
核对根密钥，再检查双栈客户端查询并重启验证首查。
若检查失败，恢复该文件的备份并重新校验和加载。切换至 IPv6 上游、增加区、
启用 Kura 管理的 LAN 转发或升级 BIND 前，重新核对视图与上游策略。
已有自定义区的站点要在现有配置内调整，不能单独套用上面的视图。

参见 BIND 9.20.24 的 [递归查询上限](https://bind9.readthedocs.io/en/v9.20.24/reference.html#namedconf-statement-max-recursion-queries)
和 [IPv6 查询源](https://bind9.readthedocs.io/en/v9.20.24/reference.html#namedconf-statement-query-source-v6)。

### 缩短高延迟链路上的首次递归时间

当每轮公网往返需要数百毫秒时，一个域名可能要跨多个顶级域查找权威服务器。
独立递归站点可选用 BIND 的 [根区镜像](https://bind9.readthedocs.io/en/v9.20.24/reference.html#namedconf-statement-type%20mirror)。
BIND 从公开的根区传送服务器同步数据，传送及重启加载时校验 DNSSEC。
本地文件只保存根区。业务域名的地址仍需递归解析。

此方案要求网关时钟准确、根信任锚有效、允许向批准的根区源发起 DNS 查询和
TCP 53 区传送，且 BIND 工作目录可写。先核对 `named -C` 输出中
`_default_iana_root_zone_primaries` 的地址。下面是 Ubuntu 26.04、BIND 9.20.24
上使用该清单 IPv4 地址的示例。双栈网络和不同发行版应按实际配置复核。
已由 Kura 管理的 LAN 转发器不适用本例。

1. 备份已验证的 `named.conf.root-hints`。确认工作目录没有同名业务文件。
   用下方内容**替换**上例中的视图，避免同时定义两个根区。

   ```conf
   view "site-recursion" IN {
       query-source-v6 none;
       zone "." {
           type mirror;
           file "site-root.db";
           notify no;
           allow-transfer { none; };
           primaries {
               192.0.32.132;
               192.0.47.132;
               170.247.170.2;
               192.33.4.12;
               192.5.5.241;
               192.112.36.4;
               193.0.14.129;
           };
       };
   };
   ```

2. 通过配置检查后重载。首次传送和校验完成后，确认类型为 `mirror`、
   `secure: yes`，并记录序列号、下一次刷新和到期时间。检查工作目录有
   持久化的 `site-root.db`。根区 SOA 响应应带 `ad` 和 `RRSIG`，无 `aa`。
   到达计划刷新时间后再查 `zonestatus`。即使序列号未变，也要核对到期时间是否后移。

   ```sh
   sudo named-checkconf -z && sudo systemctl reload named
   sudo rndc zonestatus . IN site-recursion
   dig -r @127.0.0.1 . SOA +dnssec +nocdflag +tries=1 +noall +comments +answer
   sudo journalctl -b -u named --no-pager | grep -E 'Transfer status|mirror zone|expired'
   ```

3. 每轮重启后按上文先做非递归检查，再对同一个已签名域名只发一次递归请求。
   对照相同的域名、记录类型和 UDP/TCP。用 `Query time` 计算延迟，同时检查
   日志确认本轮已从磁盘加载镜像。不要把首次下载安装或系统启动时间混入查询耗时。

根区副本缺失或过期且刷新失败时，BIND 会回到正常递归，耗时可能上升。
排查上游可达性、时钟、磁盘权限和信任锚，保留 DNSSEC。需撤回时恢复备份，
用 `sudo named-checkconf -z && sudo systemctl reload named` 加载，再验证首查。
参见 [RFC 8806 的根区刷新与失效处理](https://www.rfc-editor.org/rfc/rfc8806.html#section-3)。
