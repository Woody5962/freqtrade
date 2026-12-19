# OCI V9_7 实盘运维

按仓库 AGENTS.md 的顺序发布。部署前逐项核对 Git 提交、实际挂载的策略与配置文件，以及运行中的镜像。此目录只用于现货实盘。

- Dockerfile 基于当前实盘镜像的本地快照。用已核对的 OCI Git 提交导出 `freqtrade/exchange/exchange_ws.py` 和 `ops/v97/Dockerfile` 到临时构建目录，把完整提交号写入该目录的 `freqtrade_commit`。构建参数 `BASE_IMAGE` 指向快照标签，`REVISION` 使用完整提交号。仅用于此单模块更新，其他核心文件和依赖沿用基线镜像。验证新旧镜像中其余 Python 文件一致后再切换标签。
- 将 compose.yml 安装为运行目录的 docker-compose.yml。保持挂载目录和数据库不变。仅重建 freqtrade 服务。保留旧镜像和配置用于回退，回退时仍限制管理端口绑定本机。
- 通过 `ssh -NT -L 127.0.0.1:18080:127.0.0.1:8080 oci` 访问管理端，在本机打开 http://127.0.0.1:18080 。不要向公网发布管理端口。
- 将 watchdog.py 安装到 /opt/freqtrade-v97/，两个 systemd 单元安装到 /etc/systemd/system/。运行 `systemctl daemon-reload` 和 `systemctl enable --now freqtrade-v97-watch.timer`。宿主机每 15 秒检查心跳和最近一次 4 小时收盘判定，状态写入 /var/lib/freqtrade-v97-watch/status.json。超过 150 秒无心跳或收盘 60 秒后仍缺判时告警。慢判记录保留到下一轮判定。异常先写入系统日志，再通过已有 Telegram 配置通知。投递失败每 5 分钟重试，状态变化立即更新。使用 `journalctl -u freqtrade-v97-watch.service` 查阅。监控不会自动交易或重启服务，宿主机本身离线时需要外部监控。
- 手动只读检查用 `python3 -I /opt/freqtrade-v97/watchdog.py /home/ubuntu/quant/ft_userdata/user_data`。省略状态文件时不会发送通知。交易对白名单或策略日志格式改变时，同步检查监控规则。
