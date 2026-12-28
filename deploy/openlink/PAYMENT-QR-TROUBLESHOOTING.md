# 更换易支付后，支付宝二维码无法生成的排查与修复

记录日期：2026-12-28。适用现场：`luozhang@192.168.0.170`，部署目录 `~/Openlink`，Compose 项目 `relaykit-openlink`。

## 现象与原因

将易支付切换到 `https://pay.mapay.cn/xpay/epay/` 后，电脑端创建充值订单提示：

> 当前支付宝桌面支付未成功生成二维码。电脑端支付宝应展示扫码单，请刷新后重试，或确认浏览器未拦截当前支付页。

该提示是前端对 `PAYMENT_GATEWAY_ERROR` 等错误的通用说明，不能据此判断浏览器拦截。后台订单 16–19 创建失败，日志包含 `easypay create: Post ...: EOF`。错误发生在服务器请求支付网关时，尚未取得二维码。

应用容器的 HTTP_PROXY、HTTPS_PROXY 指向板卡 `127.0.0.1:7890`。对同一个网关接口发送不带商户凭据的空 POST，默认代理路径出现 TLS EOF，绕过代理则返回 HTTP 200。因此，本次直接原因是经当前代理访问新网关失败；尚未确定代理节点或其上游为何中断连接。

## 第一步：确认故障发生在哪一段

通过 SSH 登录板卡后执行以下命令。空参数请求只检查接口连通性，不创建有效支付订单，不扣款，也不需要商户密钥。

```bash
# 使用容器默认代理环境
docker exec relaykit-openlink-app-1 curl -sS --connect-timeout 8 --max-time 15 --data "" -o /dev/null -w "HTTP=%{http_code}\n" https://pay.mapay.cn/xpay/epay/mapi.php

# 同一容器、同一接口，绕过代理
docker exec relaykit-openlink-app-1 curl -sS --noproxy "*" --connect-timeout 8 --max-time 15 --data "" -o /dev/null -w "HTTP=%{http_code}\n" https://pay.mapay.cn/xpay/epay/mapi.php
```

本次修复前，第一条返回 curl 错误 35、HTTP 000、TLS unexpected EOF；第二条返回 HTTP 200。只有复现这种差异，才能将故障定位到代理路径。HTTP 200 仅表示收到 HTTP 响应，不代表商户参数正确或支付成功。

## 第二步：只为支付网关增加直连例外

本次修改文件：`/home/luozhang/Openlink/docker-compose.override.yml`。先在板卡上保存原文件，备份含有私有配置，不上传 Git。

```bash
cd ~/Openlink
cp -p docker-compose.override.yml "docker-compose.override.yml.before-payment-direct-$(date +%Y%m%d-%H%M%S)"
```

编辑已有 `services.app.environment`，保留已有代理设置及所有其他字段。将 `pay.mapay.cn` 追加到原有 NO_PROXY 列表，并设置内容相同的小写 no_proxy。不要添加重复的 environment 节点。下面只是合并规则示意，不能把占位文本原样写入：

```yaml
services:
  app:
    environment:
      NO_PROXY: "原有全部例外,pay.mapay.cn"
      no_proxy: "原有全部例外,pay.mapay.cn"
```

如果原文件使用列表形式，则保留列表形式，并修改对应的 `- NO_PROXY=...`、`- no_proxy=...`。本次实际操作保留了运行中容器的原 NO_PROXY 全部条目，只追加这个域名。没有关闭全局代理、修改支付密钥或改动数据库余额。换其他网关时，应先诊断，再使用实际接口的主机名；不要填写 URL 路径。

## 第三步：验证配置并重新创建应用容器

环境变量需要重新创建容器才能生效，仅执行 docker restart 不会加载新的 Compose 环境变量。以下命令必须依次执行；第一条失败就停止并检查 YAML。

```bash
docker compose -p relaykit-openlink -f /home/luozhang/Openlink/docker-compose.yml -f /home/luozhang/Openlink/docker-compose.override.yml config --quiet

docker compose -p relaykit-openlink -f /home/luozhang/Openlink/docker-compose.yml -f /home/luozhang/Openlink/docker-compose.override.yml up -d --no-deps app
```

这会短暂重建应用服务；数据库、Redis 及隧道无需重建。不要删掉 override 中原有的镜像固定、挂载等配置。

## 第四步：验证连接及二维码

重新执行第一步的默认请求，应不再出现 TLS EOF。再执行：

```bash
curl -sS --max-time 15 http://127.0.0.1:8081/health
curl -sS --max-time 15 https://openlink.cpolar.cn/health
```

本次两个健康接口均返回 HTTP 200；容器默认请求收到网关 JSON，业务 code=502、message=必填商户ID。这是空参数探测的预期拒绝，说明接口可达，不是有效支付订单成功。

随后关闭旧充值弹窗、刷新页面，再创建一笔新订单。用户已确认“有二维码了”，因此本次已验证到真实订单的二维码展示环节。

## 验收范围与后续迁移

- 已验证：代理故障可复现；直连配置持久化；默认容器请求恢复；本地和公网健康检查正常；用户确认二维码已显示。
- 待验证：新网关实际付款、签名回调、订单完成，以及余额按配置增加且只增加一次。二维码显示不代表充值到账验收完成。
- `qmb3568-openlink` 旧隧道保持停止、禁止开机自启；它与本次新网关请求的 TLS EOF 是不同环节。
- 以后迁移时，将私有 Compose override 纳入加密部署备份，恢复时保留 NO_PROXY/no_proxy。Git 文档不包含实际私有配置。
- 若需回滚，先核对本次备份文件，再恢复原 override，验证 Compose 并按上述命令重新创建 app。回滚会撤销直连例外，也可能使本次代理故障重新出现。

更多历史订单恢复记录见 [支付恢复记录](PAYMENT-RECOVERY-20261228.md)。
