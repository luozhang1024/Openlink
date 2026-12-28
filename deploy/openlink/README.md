# Openlink 定制与灾难恢复

整理日期：2026-12-25。此目录保存从 RelayKit 整理的 Openlink 定制和异机备份工具。

**这里的源码不等于当前板卡运行镜像的准确构建源码。恢复旧站应先使用备份镜像和数据库，不要直接构建本仓库最新代码并连接旧数据库。** 本次没有升级或重新部署线上应用。

## 当前部署基线

- 来源：RK3588、Ubuntu 22.04、ARM64，部署目录 `~/Openlink`。
- Compose 项目：`relaykit-openlink`；应用、PostgreSQL、Redis 均绑定本机地址。
- 应用端口 `8081`，PostgreSQL `15432`，Redis `16379`。
- 数据库版本：PostgreSQL 17.12。
- 应用镜像 ID：`sha256:d4d1686fc4dcf1b6267fa6af69ebdded6b42ee15f7b081b3acaf25379a6852ff`。
- 当前应用容器 `docker diff` 为空。EDS 前端覆盖持久化在 `Openlink/data/public/assets`，不依赖容器可写层。
- 入口通过独立 cpolar 与 FRP 用户服务转发。两条入口仍依赖同一块板卡。
- EDS 当前账号功能使用固定 Openlink HTTPS 域名。迁移时优先保留入口；改变域名需要同步修改 EDS、客户端和支付回调。

## 本目录保存的内容

| 文件 | 用途与边界 |
| --- | --- |
| `backup.py` | 数据库逻辑备份、隔离恢复验证、部署文件与镜像加密导出；在线执行，不停止应用 |
| `compose.example.yml` | RelayKit 部署模板；不是当前设备的私有 Compose 配置，不用于直接覆盖旧站 |
| `openlink-eds-import.py` / `openlink-eds-link.js` | 已有版本前端的受保护覆盖脚本，升级后需重新检查资源结构；当前脚本内含原部署路径 |
| `openlink-ezfpy-bridge.py` / `.service` | 易支付本机适配器，监听本机端口；服务模板依赖用户的 `~/Openlink` 路径 |
| `sub2api-ezfpy-callback-confirm.patch` | 历史支付补丁，保留以便审阅；不能据此推断运行镜像已应用，也不要未经验收直接应用 |
| `test_*.py` | 合成数据离线测试，不访问真实商户、不付款 |

定制文件来源：RelayKit 提交 `4873a8b61224b66a78d3ae4adf3a58f30c467a70`。只调整了复制后的测试导入路径。本次已通过 SHA256 确认归档中的支付适配器与这里保存的源文件一致；数据库恢复验证不等于支付端到端验收。

## 创建异机备份（Windows）

需要 Python 3.10+、`cryptography`，并已配置 SSH 密钥登录。当前脚本针对上面的容器名、路径和 PostgreSQL 端口；换部署结构时先修改并核对。

```powershell
python -m pip install cryptography
python D:\Tools\Openlink\deploy\openlink\backup.py --host luozhang@192.168.0.170 --output D:\Backups\Openlink\2026-12-26
```

每次使用一个不存在的新输出目录。脚本拒绝把数据写入 Git 工作区，不会覆盖既有备份。

备份产物：

- `database.dump.olbak`：PostgreSQL custom-format 逻辑快照；包含账号、余额、订单、密钥和站点业务数据。
- `deployment.tar.gz.olbak`：`~/Openlink`（排除运行中的数据库和 Redis 数据目录），包含 `.env`、应用数据、EDS 前端覆盖、支付与隧道配置；以及 `openlink-*` 用户服务文件、EDS 覆盖回滚资料。
- `images-arm64.tar.gz.olbak`：当前三个容器使用的 ARM64 镜像，可导入另一台 ARM64 机器。
- `manifest.json`：版本、镜像 ID、时间、明文 SHA256、加密校验结果和完成状态；不包含环境变量值。

**恢复密钥保存到当前 Windows 用户目录的 `.openlink-recovery-keys\<备份目录名>\RECOVERY-KEY.json`。** 输出目录与密钥目录只给当前 Windows 用户和 SYSTEM 授权。归档使用随机 AES-256-GCM 密钥加密并验证；密钥不在加密归档里。

必须同时保留归档和恢复密钥。建议把密钥另存到自己控制的离线介质或密码管理器，再把加密归档复制一份到其他设备。只有同一台电脑上的两处目录仍有单机丢失风险。不要把任何备份、密钥或线上配置提交 Git。

当且仅当 `manifest.json` 中 `complete` 和 `database_restore_verified` 都为 `true`，这次脚本才完整成功。失败时保留现场、检查原因，不能把不完整归档当作有效备份。

数据库验证会创建一个临时 PostgreSQL 容器，使用相同镜像、无网络、内存限制和 tmpfs，在其中实际运行 `pg_restore --exit-on-error --no-owner --no-acl`；完成后删除临时容器。不会修改生产数据库。

## 解密（不会自动覆盖或启动任何服务）

在可信电脑上操作。恢复输出必须是不存在的、位于 Git 目录之外的新目录。解密前先验证整个归档的 GCM 认证标签，密钥错误或文件损坏时拒绝输出。

```powershell
$backup = 'D:\Backups\Openlink\2026-12-25-initial'
$recoveryKey = "$env:USERPROFILE\.openlink-recovery-keys\2026-12-25-initial\RECOVERY-KEY.json"
$tool = 'D:\Tools\Openlink\deploy\openlink\backup.py'
python $tool --decrypt "$backup\database.dump.olbak" --key $recoveryKey --output D:\Restore\Openlink-db
python $tool --decrypt "$backup\deployment.tar.gz.olbak" --key $recoveryKey --output D:\Restore\Openlink-files
python $tool --decrypt "$backup\images-arm64.tar.gz.olbak" --key $recoveryKey --output D:\Restore\Openlink-images
```

解密后目录中分别是 `database.dump`、`deployment.tar.gz`、`images-arm64.tar.gz`。这些是明文敏感数据，仅在自己的可信设备中使用。恢复后按自己的保留策略处理明文，不上传 GitHub。

## 换板卡或迁云服务器

1. 新机器安装 Docker/Compose，准备足够磁盘。先隔离公网入口，不启动收款。
2. ARM64 新板卡先导入备份镜像。x86 云服务器必须准备相同应用版本的 amd64 镜像；本次 ARM64 镜像包不能当作原生 x86 镜像使用。
3. 把部署归档先解压到独立临时目录，核对目录结构、用户、权限和 Compose，禁止直接覆盖已有业务。保存原 `.env` 中的加密密钥，数据库里的加密配置可能依赖它们。
4. 先启动匹配版本的 PostgreSQL 和新的 Redis，把逻辑快照恢复到空数据库；不要把活动数据库目录复制当成一致性备份。
5. 使用备份中的旧应用镜像连接恢复后的数据库，核对登录、余额、原 API 密钥、模型调用和 EDS 导入。数据库还原成功不等于这些功能已验收。
6. 原设备还在时，切换前暂停写入和新收款，处理在途订单，重新做最终备份恢复。避免两台设备同时对外写入或接收支付回调。
7. 更新隧道、HTTPS 域名和支付回调，确认代理出口可用后切换。云服务器不要公开 PostgreSQL/Redis 端口。
8. 保留旧站和本次备份，确认新站稳定后再安排旧设备退役。

本次在线备份的数据库是一致性快照，但应用文件在其后归档，二者不是严格同一时刻。Redis 缓存没有备份，恢复后会重建，部分会话/限流状态可能重置。外部 Mihomo 节点和代理配置不在本备份内：迁移后需恢复可用的出口，或按新环境重新配置代理。

如果板卡突然丢失，只能恢复到最后一次有效备份的时间；之后新增的数据无法从 Git 找回。本次是手动备份，**尚未配置定时备份**。建议后续配置每日异机备份、保留策略和失败提醒，并定期验证恢复。

## 离线验证

```powershell
Set-Location D:\Tools\Openlink\deploy\openlink
python -m unittest discover -p 'test_*.py'
```

EDS 链接构造测试还需要 Node.js。测试只使用合成密钥。

## 支付域名迁移检查

2026-12-28 发现旧支付回调地址未随迁移更新，修复与历史订单恢复见 [支付恢复记录](PAYMENT-RECOVERY-20261228.md)。停用旧隧道前应执行 audit-payment-origin.py，并处理在途订单。后来用户更换支付网关，已修复代理连接故障并确认二维码恢复，操作步骤见 [二维码生成故障排查与修复](PAYMENT-QR-TROUBLESHOOTING.md)。新网关实际付款、回调和余额入账仍待验收；上面的部署基线是 2026-12-25 归档时的信息。
