# 2026-12-28 支付回调迁移修复记录

## 故障与已确认原因

用户报告支付宝已收款，但 Openlink 订单 `sub2_20261226CQ1TBS2F`（ID 11）未增加余额。数据库订单状态为 CANCELLED，有下单时取得的平台交易号；这不代表成功付款，也不能因为订单取消就认定付款无效。

2026-12-26 20:33:55 创建订单，20:46:38 有用户取消记录。此前对这笔订单“没有交易号”“过期后不能处理”的判断不准确：代码允许已取消、已过期订单在收到有效且验证通过的支付通知后恢复履约，并保留幂等保护。

排查确认：

1. 迁移后支付渠道 notifyUrl、returnUrl 和站点 frontend_url 仍指向旧的 `qmb3568-openlink.cpolar.cn`。
2. 旧域名隧道在清理时被停用，未同步迁移这些支付配置；历史订单在支付平台保存的通知地址不会随当前站点配置自动改变。
3. 该订单付款窗口内主动查单连续失败，错误为 `easypay query failed: upstream_rejected_request`；适配器诊断显示备用查询接口返回 201 / invalid_order。因此查询没有起到兜底作用。
4. 正式站运行的是原 0.2.29 镜像，未运行旧板卡已有的易支付回调兼容补丁镜像。不能把“URL 已修正”当成全部修复完成。

## 已执行修复

- 暂停新充值（payment_enabled=false），保留站点其他功能。
- notifyUrl 改为 `https://openlink.cpolar.cn/api/v1/payment/webhook/easypay`。
- returnUrl 改为 `https://openlink.cpolar.cn/payment/result`。
- frontend_url 改为 `https://openlink.cpolar.cn`。
- 配置更改前保存公开字段的回退记录，未导出商户密钥。
- 将旧板卡保留的 0.2.29 支付兼容镜像迁入新板卡，并固定到 Compose app 覆盖配置。源码 revision 同为 `b0d97176144fddc6e860a011bb43e10397650165`，未升级版本。
- 新旧设备导入前后应用二进制 SHA256 一致：`d219aea115d4a36cfb8e8961ccb9e25f014076d212e72e1794f76efe6e65460b`。
- 新板卡补丁镜像 ID：`sha256:cfe7e6d3381520256dc4d1ca4c005648708f0d67fc3e06231d8caa0890c8a13c`。原镜像保留以便回退。
- 临时启动旧域名兼容隧道接收历史订单通知；仍 disabled，不随重启自动启动。历史对账完成后应再次停用，停用前检查在途订单的通知地址。
- 主域名和旧域名健康路由均返回 200；主回调路由拒绝无效签名（400），订单未因此入账。

补丁仅针对本机 127.0.0.1:18089 适配器，允许已经过支付平台通知验签的成功通知继续交由原生订单处理逻辑；不是把查询失败当成支付成功。仍验证商户、订单、金额与签名并由原生履约逻辑保证幂等。不改变主动查单失败的事实。

## 尚未完成的财务验收

截至修复时，订单 11 尚未收到有效支付成功通知，不能宣称已经补账。需要支付平台针对原订单重新发送原始签名通知；若平台停止自动重试，需在商户后台执行补发通知。不得自制成功通知、篡改签名、直接修改余额或以未签名的“交易成功”字段替代支付凭证。

验收应确认：有效回调返回 success、订单进入 COMPLETED、余额按该订单配置增加一次，重复有效回调不重复入账。完成前新充值维持关闭。数据库恢复验证不代表支付验收通过。

## 后续迁移必查

在停用任何旧域名前，执行只读检查：

```powershell
python deploy/openlink/audit-payment-origin.py --host luozhang@192.168.0.170 --origin https://openlink.cpolar.cn
```

检查内容为支付回调、返回页和 frontend_url；不会读取或打印支付凭据。URL 一致不代表历史订单、上游查单或实际入账一定成功，仍需处理在途订单并做支付验收。
## 第二次实付测试：订单 15 仍未完成（2026-12-28）

用户要求重新开启充值入口后，创建并支付了订单 `sub2_20261228oQ9xnN1S`（ID 15，平台号 `Y2026122810321214960`，1 CNY）。创建时间为北京时间 10:32:11，用户付款截图约 10:34；排查时数据库仍为 PENDING，paid_at/completed_at 均为空，审计只有 ORDER_CREATED。

- 从该订单创建后开始的应用日志中，没有收到支付平台的回调请求；早先两条 400 为 10:31 的无签名接口探测，不是此次实际支付通知。
- 使用公开文档的 /api/findorder，分别以商户订单号/type=1 和平台订单号/type=2，用表单和 JSON 请求，均返回 code=201、“此订单号不是有效订单号”。不能把这个结果转换为未支付或已支付。
- 二维码不等于此前成功订单的二维码。只读检查付款链接，确认其中包含当前商户订单号，未输出完整付款 URL、收款标识或签名。
- 二维码入口页面会启动支付宝扫码付款，并在业务字段 m 中携带当前订单号。需要支付平台核对收款识别与该订单的关联；支付宝收款成功本身不能证明支付平台订单已变为成功。
- 尚未从商户后台核实订单支付状态、通知地址、发送状态/响应码、收款识别状态。当前不能断言只是 cpolar 网络故障或宣布支付修复成功。

下一步须在支付平台商户后台检查该订单：若平台已支付，核对并补发原签名通知；若仍未支付，先处理平台对收款的识别或关联。不能让用户继续花钱复测、伪造回调或仅修改 Openlink 余额。查询接口与商户后台实际状态需要平台说明后再做适配。
## 2026-12-28 查单兼容修复与实付对比

实际验证发现 `/api/findorder` 的 type 与公开文档相反：用本地商户订单号 `sub2_...` 时必须传 `type=2`，平台 `Y...` 订单号使用 `type=1`。两个方向均实测返回 200，替代此前“订单无效”的结论。适配器已修正备用接口的订单号类型，不向该接口传商户密钥。

通过本机适配器查询历史已入账订单 6 返回 status=1，查询本次订单 15 返回 status=0；这说明新订单仍未在平台侧变成已支付，而不是无法查单。历史成功订单二维码 price 为 1.06，本次为 1.00，二维码服务、路径与收款账号相同。金额差异需支付平台解释，不能自行认定识别机制或修改金额/余额。

已修复迁移遗留的旧回调域名、恢复同版本支付补丁镜像。新订单在平台后台仍未支付，不能宣称支付验收成功。需检查平台收款通道的识别记录与运行状态；若平台已确认付款，再由平台补发有效签名通知。不要让用户继续花钱复测。
## 2026-12-28 11:18 历史已支付订单恢复结果

继续全量对账时，平台订单 11、12、13 返回 status=1，而本地均为 CANCELLED。先保存数据库加密快照并通过隔离数据库恢复验证，再逐笔复查平台订单号、平台交易号、金额、无退款且本地没有 paid_at/completed_at 的条件。仅将这三笔订单重新排入 PENDING，并延长十分钟查单窗口、写入 ORDER_RECONCILE_REQUEUED 审计；维护程序没有修改 users、余额、充值码或支付完成时间。

由运行中的原生 PaymentOrderExpiry 定时服务重新查询支付平台并校验、执行履约：

| 订单 | 用户 ID | 原生结果（北京时间） |
| --- | --- | --- |
| 11 | 1 | 2026-12-28 11:18:35，COMPLETED，ORDER_PAID + RECHARGE_SUCCESS |
| 12 | 1 | 2026-12-28 11:18:36，COMPLETED，ORDER_PAID + RECHARGE_SUCCESS |
| 13 | 4 | 2026-12-28 11:18:37，COMPLETED，ORDER_PAID + RECHARGE_SUCCESS |

原生服务报告 reconciled paid orders count=3。每笔业务充值额度为 1，按各自订单原配置履约。这是三笔历史款已恢复的证据，不代表订单 15 或所有新收款都已验收。

订单 15 的平台查询仍为 status=0，不能使用上述恢复方法补账。商户浏览器窗口最小化，当前 UI 工具无法读取；尚未检查收款通道识别状态和平台的本次收款关联记录。下一步需恢复显示已登录的商户后台窗口，再查通道与订单详情。

## 2026-12-28 Mapay gateway connectivity repair

After the provider was changed to `https://pay.mapay.cn/xpay/epay/`, orders 16-19 failed during creation. The application log reported `easypay create: Post ...: EOF`; the desktop QR message was a generic frontend translation of PAYMENT_GATEWAY_ERROR.

An unsigned empty POST from the app container reproduced the TLS EOF using its default proxy. The identical request with proxy bypass returned HTTP 200. Added only `pay.mapay.cn` to both NO_PROXY/no_proxy in the private deployment override, preserving existing exclusions and proxy settings. Validated Compose configuration and recreated only app. The previous override was saved privately on the board; deployment files and credentials are not committed.

Verification: the default container request now reaches the gateway and receives JSON code 502 with a missing-merchant-ID message (expected for an empty request). Local/public Openlink health endpoints return 200. This verifies connectivity only; authenticated order creation, QR display, payment callbacks and balance crediting still require verification. No paid test or balance change was performed. The legacy qmb3568 tunnel remains disabled.


### 二维码恢复确认

用户在直连修复后确认“有二维码了”。这补充验证了真实订单二维码展示，不代表新网关的付款回调和余额入账已经验收。中文原因分析、复现命令、配置合并规则、重建与回滚步骤见 [二维码生成故障排查与修复](PAYMENT-QR-TROUBLESHOOTING.md)。
