# 手机接码 API

所有业务接口以 `/api/sms` 为前缀。客户请求和返回均使用 JSON；业务失败返回 `{"ok": false, "message": "..."}`。请求体校验失败为 HTTP 422，管理鉴权失败为 HTTP 401，未配置管理口令时为 HTTP 503。

## 客户接口

| 方法 | 路径 | 请求体或返回 |
| --- | --- | --- |
| GET | `/api/sms/health` | `{"ok": true, "service": "sms"}` |
| POST | `/api/sms/card/verify` | 请求 `{"cardCode": "SM-XXXXX-XXXXX"}`；成功返回 `card: {code, phone}` |
| POST | `/api/sms/fetch` | 请求 `{"cardCode": "SM-XXXXX-XXXXX", "roundId": "UUID"}`；成功返回 `phone, hasSms, code, content, isNew, roundOutcome` |
| POST | `/api/sms/round/finish` | 请求 `{"cardCode": "SM-...", "roundId": "UUID", "reason": "cancelled"}`；原因支持 `cancelled/timeout` |

兑换码查找忽略大小写与分隔符，仅 `active` 状态可查询。校验接口只检查本地映射，不校验供应商的有效期或可用性。短信查询接口也可直接携带有效兑换码调用。

`fetch` 由后端解密资源中的 URL 并请求供应商。短信不在本地数据库留存。页面采用串行轮询：上一次查询结束后等待 4 秒，再进行下一次查询；收到新的验证码后停止本轮监听，普通短信仅展示并继续等待，整轮 120 秒结束，可再次开始。停止、切卡或离开页面会取消请求；刷新、关页和浏览器历史切换通过 `pagehide` + keepalive 尽力上报取消（浏览器崩溃、强制退出或断网时仍可能送达失败），迟到的旧响应不再写入页面。

常规供应商必须返回成功的纯文本响应；仅 `https://api.sms8.net/api/record` 启用下述 JSON 适配。其他 JSON、HTML、HTTP 错误、过期、鉴权失败和无法识别的正文均返回 `ok: false`，不会当作短信。查询失败包含稳定的 `errorCode`：

| errorCode | 含义 |
| --- | --- |
| `SUPPLIER_EXPIRED` | 号码已过期，包括等待文案中的到期时间已过 |
| `SUPPLIER_INVALID` | 查询凭证或地址失效 |
| `SUPPLIER_UNAUTHORIZED` | 上游 HTTP 401/403 |
| `SUPPLIER_UNAVAILABLE` | 网络异常、限流、上游服务器错误 |
| `SUPPLIER_BAD_RESPONSE` | 非短信格式、响应类型错误或正文过长 |
| `SMS_CLIENT_ERROR` | 服务内部参数或运行异常，立即返回，不按供应商断网重试 |

等待文案返回 `hasSms: false, code: "", content: ""`。验证码按明确标签提取，优先于订单号等其他数字；支持 4～8 位数字及含数字的字母数字验证码。带短信签名或时间戳的普通短信可返回 `hasSms: true, code: ""`。无法识别的无签名纯文本按错误处理。重试总预算最多 25 秒，网络错误不向客户或日志透传带 token 的查询 URL。

返回短信前会重新检查兑换码状态；出站期间如果兑换码被重发、停用或删除，则不再返回短信。`roundId` 在每轮监听开始时生成，轮内所有查询复用，下一轮必须更换；未传该字段的旧客户端仍兼容，但只累计查询观测，不计算监听成功率。首次请求在服务端建立最长 120 秒的轮次，重复请求不会建立多个轮次。一个轮次只能绑定一个兑换码。

同一号码的完整短信内容按 HMAC 指纹去重。`isNew: false` 表示内容之前已记录，不会重复累计接码成功，页面将其标为历史短信并继续监听。相同轮次的成功结果重试可返回 `isNew: true` 以便重放，仍只统计一次成功。供应商没有消息 ID，首次观测不等于短信刚刚送达，完全相同内容的新短信也无法区分。

停止、切卡或离开页面用 `keepalive` 尽力通知 `round/finish`；服务端校验轮次和兑换码绑定关系。取消通知先于第一条查询抵达时也会留下取消事实，阻止迟到查询新建有效轮次。客户端不能上报成功，也不能提前把未到期轮次标为超时；到期由服务端时钟判断。终态取消不能覆盖已经记录的成功。管理员停用、重发或删除卡密会在同一事务中取消未到期的监听，不改写已结束轮次。

## sms8 JSON 供应商

仅精确 HTTPS 主机 `api.sms8.net`、443 端口、路径 `/api/record` 使用此协议。该接口允许 `application/json` 或 `text/plain` 响应头，但正文必须为 JSON 对象。其他域名与路径仍拒绝 JSON。

成功响应要求外层 `code` 为整数 `0`、`msg` 为字符串、`data` 为对象，并含字符串 `data.code` 和 `data.expired_date`。仅 `data.code` 参与短信解析；外层状态码、`msg` 中的数字、有效期和 `code_time` 均不能成为验证码或短信正文。

- `data.code` 为空时继续等待；4～8 位数字或含数字的字母数字验证码可直接识别，完整短信按现有标签规则提取验证码。
- 结构有效的 sms8 普通短信可显示并继续等待验证码；HTML、嵌套 JSON 和已知错误文案不当作短信。
- `expired_date` 支持 ISO 日期时间；无时区按北京时间解释，显式时区按其偏移解释。过期返回 `SUPPLIER_EXPIRED`，格式缺失或异常返回 `SUPPLIER_BAD_RESPONSE`。
- `code_time` 作为元数据忽略，时间或有效期变化不导致同一条短信重复计数；仍按号码和短信正文去重。
- 明确的凭证失效、过期和供应商故障分别归类，响应格式异常单列。客户及日志不回显供应商 `msg` 中的 token 或查询地址。

## 管理接口

以下请求均需 `Authorization: Bearer <ASKWHY_ADMIN_TOKEN>`。

| 方法 | 路径 | 参数或行为 |
| --- | --- | --- |
| POST | `/api/sms/admin/session` | 校验管理员口令，请求体 `{}` |
| GET | `/api/sms/admin/statistics` | 累计号码总览、成功率排行、关注清单及分页明细，参数见下文 |
| POST | `/api/sms/admin/mappings/import` | `{"realCards": ["手机号----查询URL"], "note": "可选备注"}`，最多 500 条号码；支持 `号码|查询URL` 及含说明行的文件全文 |
| GET | `/api/sms/admin/mappings` | `q` 搜索兑换码或手机号；`limit` 默认 500，最大 2000；`offset` 默认 0；返回本页 `count` 和完整 `total` |
| GET | `/api/sms/admin/mappings/export` | `q` 可选筛选；下载完整匹配结果的双码 CSV，不受列表分页限制 |
| POST | `/api/sms/admin/mappings/lookup` | `{"externalCodes": ["SM-..."]}`，最多 500 条；返回原始卡密 |
| PATCH | `/api/sms/admin/mappings/{id}` | `{"status": "active"}` 或 `{"status": "disabled"}` |
| POST | `/api/sms/admin/mappings/{id}/reissue` | 旧码置为 `reissued`，创建新码并返回 `externalCode` |
| DELETE | `/api/sms/admin/mappings/{id}` | 删除映射 |
| POST | `/api/sms/admin/mappings/batch` | `{"ids": [1, 2], "action": "enable"}`，动作支持 `enable/disable/delete`，最多 1000 条 |

重发后的旧码不可再启用或停用，仍允许删除。管理端列表与反查接口包含完整原始卡密，应仅供可信管理员使用；列表的 `count` 是本次返回条数。页面按每页 100 条加载，选中记录时导出选中项，否则由后端导出完整筛选结果。CSV 包含 UTF-8 BOM。

重发、启停、删除共用数据库行锁；同一旧码并发重发只有一次成功，其他请求返回已重发失败。批量操作按 ID 顺序加锁，跳过已重发记录的启停操作。重新导入同一原始卡密时优先返回当前未重发的最新兑换码。

后台可选择最大 2 MB 的 UTF-8 TXT 文件，也可粘贴全文。`realCards` 支持逐行数组或单项完整文本（最多 1000 个输入项、500 条号码）；`国家区号：+1` 为后续无 `+` 的号码补区号，已有 `+1` 或以 `1` 开头的北美 11 位号码不重复补齐。`本组万能链接：https://...` 仅视为说明，不作为号码导入，也不发起请求。其他无法识别的行仍返回逐条错误；超出号码数限制整批拒绝。响应中的 `total` 为资源行数，额外的 `ignoredLines` 为被跳过的已知说明行数。

导入会清除行首 BOM、首尾空白（含不换行空格）、行尾粘贴反斜杠，并恢复 `https\://`、`https:\/\/` 等协议分隔符转义。清洗后再验证、加密和去重；URL 内部的反斜杠、空白及内网目标仍拒绝。导入要求手机号为 5～20 位数字，可带 `+`；URL 为不带账号密码、片段的 HTTP(S) 公网地址，端口限 80/443。导入时不访问供应商，出站时检查全部 DNS 地址均为公网并固定目标 IP，禁止跟随跳转。格式错误按条返回；发生数据库异常时整批新增回滚，返回 `ok: false`，不会保留未报告的部分新增。并发导入同一规范化资源由 PostgreSQL 事务锁串行处理。

客户站 Nginx 拒绝管理 API 路径；管理站仍需 Bearer 鉴权。客户站公开 API 按 IP 限频（10 次/秒，突发 20），超限为 HTTP 429。操作日志记录变更类型与记录 ID，不记录口令和查询 URL。

## 号码统计参数与口径

`GET /api/sms/admin/statistics` 需管理员鉴权。支持：

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `q` | 空 | 手机号包含匹配，最多 40 字符 |
| `bucket` | `all` | `all/received/no_code/low/untested/errors` |
| `period` | `all` | `all/7d/30d`，全部累计或滚动近 7 天、30 天 |
| `sort` | `rate` | `rate/codes/misses/recent` |
| `minimumSamples` | 3 | 排名最低有效轮次数，1～100 |
| `offset` | 0 | 明细偏移 |
| `limit` | 50 | 每页数量，1～200 |

返回 `summary`（所选周期的全局统计）、`leaders`（样本达标的成功率前五）、`attention`（最多五个关注号码）、`items`、`total`、`generatedAt`、`period`、`windowStart`、`windowEnd`。搜索和分类只过滤明细，不改变全局总览及排行。

- `successRate` 为成功轮次 / 有效轮次 × 100，保留一位小数；没有有效样本返回 `null`。
- `evaluatedRounds` 只包含 `code`、`sms` 和 `timeout`。普通短信不会提前结束监听；服务端到期仍未提取到新验证码的 `sms` 单列，属于有效但未接到码的轮次。
- `errorRounds`、`cancelledRounds`、`pendingRounds` 不进入成功率分母；每 4 秒的轮询次数仅累加 `queryCount`。
- `uniqueCodeCount` / `uniqueSmsCount` 是去重后的验证码短信 / 全部短信观测数，不是供应商实际发送条数。
- `receivedNumbers` 为观测到过验证码的号码；`noCodeNumbers` 为已取得查询结果但尚无验证码观测的号码，包含上游异常号码，明细会显示异常状态，不把它们直接判为低成功率。
- `lowRateNumbers` 要求有效样本达到 `minimumSamples`，且成功率低于 30%；`untestedNumbers` 没有查询或监听记录；`unobservedNumbers` 曾有查询意图但首条查询尚无结果（可能进行中或已经停止）。
- 轮次和观测按手机号累计，不依赖卡密外键，因此重发、停用和删除卡密不会清除已产生的统计。

新增两张表由现有启动建表流程自动创建，不改已有卡密表。统计只覆盖功能启用后的实际查询，不补造历史记录；不保存短信正文、验证码或查询 URL。旧版客户端的 `legacyQueries` 仅累计观测，不计入轮次成功率。

近期统计按轮次开始时间、短信首次观测时间分别筛选；历史号码和当前库存仍全部展示，本期没有记录的号码显示“本期无记录”。排行榜、总览、异常分类和明细共用周期与数据库快照。`trackingSince` 始终表示全局最早监听记录。

`summary` 和号码明细包含 `errorRecords`、`errorBreakdown`。分类为 `expired`（号码过期）、`invalid`（凭证失效，含未授权）、`unavailable`（供应商不可用）、`bad_response`（格式异常）、`other`。每条监听或旧版查询记录按最后错误码归类一次；`queryErrors` 仍为异常查询总次数。只保存最后错误码，因此分类条数不代表各原因的历史查询次数。启动时会为已有轮次表在线补建 `created_at` 索引（PostgreSQL 使用 CONCURRENTLY），不改动历史数据。
