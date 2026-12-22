# Debian 网关的 DNS 与 DHCP 升级检查

`bind9` 提供 DNS 服务 `named.service`。Kura 的 DHCP 服务使用 `dnsmasq-base`
提供的 `/usr/sbin/dnsmasq` 和独立配置，`port=0` 关闭该进程的 DNS 功能。
未配置 DHCP 地址池时，`kura-dhcp.service` 可以处于未运行状态。

旧版 Core 和 Networking 可能另外拉入 `dnsmasq` 包。它会启用全局
`dnsmasq.service`，默认通配监听 53 端口，与 BIND 或系统解析器争用。
仅升级依赖不会移除既有包。安装脚本保留管理员的 DNS、DHCP 和 PXE 服务。

1. 备份现场配置，再升级 Core 和当前已安装的 Networking。若测试机在
   `framework/config.ini` 启用了大资产编辑，升级后核对并按需恢复
   `kura.configuration.revision.large.pids`。不要用旧文件覆盖整个新模板。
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
