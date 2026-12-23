# 独立网关的 BIND 递归解析

`kura-core` 首次安装、原地升级或重新启动 `named.service` 时检查上游路由。启动后约 25 秒复查，随后每 90 秒复查一次，允许 5 秒调度误差。配置相同时不会重写文件或通知 BIND。安装 Core 不会自动启动或启用已停用的 DNS 服务。系统解析器、客户端监听、AAAA 请求和 DNSSEC 策略均保留。

## 生效条件

适用于 Debian 或 Ubuntu 的标准 `bind9` 包。服务检查 dpkg 登记的主文件、启动选项、全局选项及本地区域文件，识别 `named.conf.root-hints` 或带本机区域的 `named.conf.default-zones`。另兼容 2026-12-22 两份已验证的站点视图。已修改的文件、自定义单元、转发策略或 Kura BIND 操作记录会阻止自动接管。缺少工具、版本不支持候选语法或没有可用上游路由时保留现场。

对 BIND 用户使用 `ip route get` 查询两个方向的公网根服务器路由，考虑策略路由和首选源地址。不发送探测包。IPv6 只有链路本地或 ULA 源地址时不视为公网出口。链路本地下一跳搭配公网源地址可以使用。路由检查不能证明防火墙放行或公网可达，使用 ULA 和 NAT66 的站点应按需自行配置。

| 可用上游 | 出站递归 | 根区传送 |
|---|---|---|
| 仅 IPv4 | `query-source-v6 none` | 仅 IPv4 |
| 仅公网 IPv6 | `query-source none` | 仅 IPv6 |
| 双栈 | 保留 BIND 的两种协议 | BIND 内置列表 |
| 暂时都不可用 | 保留现有配置 | 等待后续复查 |

表中单栈语法适用于 BIND 9.20。Ubuntu 24.04 的 BIND 9.18 不接受查询源 `none`。仅当已核验的 `named-checkconf -z` 明确报告该地址族不接受 `none` 时，安装器才改用 [BIND 9.18 的远端服务器规则](https://bind9.readthedocs.io/en/v9.18.39/reference.html#namedconf-statement-bogus)，并重新验证完整配置。仅 IPv4 时排除 `::/0` 上的上游，仅 IPv6 时排除 `0.0.0.0/0` 上的上游。两种写法都保留本机正反向区、客户端双栈监听和 AAAA 查询。路由和策略不变时不反复迁移语法。未通过校验时保留原文件。

本地根区镜像使用 `site-recursion` 视图和 `/var/cache/bind/site-root.db`，禁止向客户端转送整区。首次传送和按期刷新要求允许出站 TCP 53。BIND 负责校验根区并处理镜像不可用时的递归。镜像仅保存根区，其他查询仍可能经历多轮外网委派。5 秒是现场实测目标，不能作为网络延迟上限。参见 [BIND 根区镜像](https://bind9.readthedocs.io/en/v9.20.24/reference.html#namedconf-statement-type%20mirror) 和 [IPv6 查询源](https://bind9.readthedocs.io/en/v9.20.24/reference.html#namedconf-statement-query-source-v6)。

## 核验与恢复

DNSSEC 依赖正确的网关时间。原地升级和保留数据重装时，安装器保留现场选择的系统授时服务，不会重新关闭 chrony、systemd-timesyncd 或调用 `timedatectl set-ntp false`。首次安装仍采用原有 Kura 时钟策略。若旧环境已经停用了系统授时，升级不会擅自开启。请按现场配置选择一个授时来源，并在虚拟机长时间挂起后核对实际 UTC 时间和授时源偏差。

```sh
sudo systemctl status kura-bind-recursion.timer named --no-pager
sudo journalctl -u kura-bind-recursion -b --no-pager
sudo ip -6 route get 2001:7fd::1 uid "$(id -u bind)"
sudo named-checkconf -z
sudo rndc zonestatus . IN site-recursion
dig @127.0.0.1 example.org. A +dnssec +tries=1 +time=25
dig @127.0.0.1 example.org. AAAA +dnssec +tcp +tries=1 +time=25
```

镜像使用后检查根区序列号、`secure: yes` 和有效期。直接向网关地址查询，核对 `NOERROR`、`ad` 和签名。要测冷缓存，在重启后的第一笔递归之前用 `+norecurse` 检查目标还没有地址记录。勿在生产时为了测速清空缓存。

首次修改前，服务将原文件原样保存到 `/var/lib/kura-bind-recursion/`，先校验完整候选配置，再原子替换根区文件。只有运行中的 BIND 会收到 `rndc reconfig`。失败时尝试恢复原内容。请在引入自定义区域、转发器或交给 Networking 管理前执行以下命令，复查原配置后再改动。

```sh
sudo touch /etc/kura/bind-recursion.disabled
sudo systemctl start kura-bind-recursion.service
sudo journalctl -u kura-bind-recursion -n 10 --no-pager
sudo named-checkconf -z
```

移除标记并再次启动检查服务可以恢复自动管理。卸载 Core 时也会尝试恢复接管前的原文件。原有手工优化的网关会回到之前的手工版本。若文件已被管理员修改或出现未决记录，自动恢复会跳过，请保存现场并对照备份。不要直接删除 BIND 的密钥、状态或缓存目录。
