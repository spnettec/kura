# Debian 网关的 DNS 与 DHCP 升级检查

`bind9` 提供 DNS 服务 `named.service`。Kura 的 DHCP 服务使用 `dnsmasq-base`
提供的 `/usr/sbin/dnsmasq` 和独立配置，`port=0` 关闭该进程的 DNS 功能。
未配置 DHCP 地址池时，`kura-dhcp.service` 可以处于未运行状态。

旧版 Core 和 Networking 可能另外拉入 `dnsmasq` 包。它会启用全局
`dnsmasq.service`，默认通配监听 53 端口，与 BIND 或系统解析器争用。
仅升级依赖不会移除既有包。安装脚本保留管理员的 DNS、DHCP 和 PXE 服务。

1. 升级 Core 和当前已安装的 Networking。核对下列输出，确认没有其他软件依赖
   完整的 `dnsmasq`，且 `dnsmasq-base` 仍在。

   ```sh
   dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Depends}\n' 'kura-*' dnsmasq-base | grep -E '^ii +((kura-core|kura-networking|dnsmasq-base) )'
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

4. 确认计划后执行以下命令，保留配置文件。复查 53 端口归属和实际域名解析。

   ```sh
   sudo apt-get --no-auto-remove remove dnsmasq
   sudo apt-get check
   sudo /usr/sbin/dnsmasq --test --conf-file=/etc/kura/dhcp-service/dnsmasq.conf
   systemctl --failed
   sudo ss -luntp 'sport = :53'
   getent hosts "$(hostname)"
   # 若已安装 dig，再验证 BIND 的 UDP 和 TCP 响应
   dig @127.0.0.1 localhost A +short
   dig @127.0.0.1 localhost A +tcp +short
   ```
