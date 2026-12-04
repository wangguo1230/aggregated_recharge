# 手机接码 API

所有业务接口以 `/api/sms` 为前缀。客户请求和返回均使用 JSON；业务失败返回 `{"ok": false, "message": "..."}`。请求体校验失败为 HTTP 422，管理鉴权失败为 HTTP 401，未配置管理口令时为 HTTP 503。

## 客户接口

| 方法 | 路径 | 请求体或返回 |
| --- | --- | --- |
| GET | `/api/sms/health` | `{"ok": true, "service": "sms"}` |
| POST | `/api/sms/card/verify` | 请求 `{"cardCode": "SM-XXXXX-XXXXX"}`；成功返回 `card: {code, phone}` |
| POST | `/api/sms/fetch` | 请求 `{"cardCode": "SM-XXXXX-XXXXX"}`；成功返回 `phone, hasSms, code, content` |

兑换码查找忽略大小写与分隔符，仅 `active` 状态可查询。校验接口只检查本地映射，不校验供应商的有效期或可用性。短信查询接口也可直接携带有效兑换码调用。

`fetch` 由后端解密资源中的 URL 并请求供应商。短信不在本地数据库留存。页面采用串行轮询：上一次查询结束后等待 4 秒，再进行下一次查询；收到未见过的短信后停止本轮监听，整轮 120 秒结束，可再次开始。停止、切卡或离开页面会取消请求，迟到的旧响应不再写入页面。

供应商必须返回成功的纯文本响应。HTML/JSON、HTTP 错误、过期、鉴权失败和无法识别的正文均返回 `ok: false`，不会当作短信。供应商错误包含稳定的 `errorCode`：

| errorCode | 含义 |
| --- | --- |
| `SUPPLIER_EXPIRED` | 号码已过期，包括等待文案中的到期时间已过 |
| `SUPPLIER_INVALID` | 查询凭证或地址失效 |
| `SUPPLIER_UNAUTHORIZED` | 上游 HTTP 401/403 |
| `SUPPLIER_UNAVAILABLE` | 网络异常、限流、上游服务器错误 |
| `SUPPLIER_BAD_RESPONSE` | 非短信格式、响应类型错误或正文过长 |

等待文案返回 `hasSms: false, code: "", content: ""`。验证码按明确标签提取，优先于订单号等其他数字；支持 4～8 位数字及含数字的字母数字验证码。带短信签名或时间戳的普通短信可返回 `hasSms: true, code: ""`。无法识别的无签名纯文本按错误处理。重试总预算最多 25 秒，网络错误不向客户或日志透传带 token 的查询 URL。

返回短信前会重新检查兑换码状态；出站期间如果兑换码被重发、停用或删除，则不再返回短信。供应商未提供消息 ID 或真实接收时间，无法区分首次读到的历史短信与刚到达的短信，页面只对本次访问已展示的内容去重。

## 管理接口

以下请求均需 `Authorization: Bearer <ASKWHY_ADMIN_TOKEN>`。

| 方法 | 路径 | 参数或行为 |
| --- | --- | --- |
| POST | `/api/sms/admin/session` | 校验管理员口令，请求体 `{}` |
| POST | `/api/sms/admin/mappings/import` | `{"realCards": ["手机号----查询URL"], "note": "可选备注"}`，最多 500 条 |
| GET | `/api/sms/admin/mappings` | `q` 搜索兑换码或手机号；`limit` 默认 500，最大 2000；`offset` 默认 0；返回本页 `count` 和完整 `total` |
| GET | `/api/sms/admin/mappings/export` | `q` 可选筛选；下载完整匹配结果的双码 CSV，不受列表分页限制 |
| POST | `/api/sms/admin/mappings/lookup` | `{"externalCodes": ["SM-..."]}`，最多 500 条；返回原始卡密 |
| PATCH | `/api/sms/admin/mappings/{id}` | `{"status": "active"}` 或 `{"status": "disabled"}` |
| POST | `/api/sms/admin/mappings/{id}/reissue` | 旧码置为 `reissued`，创建新码并返回 `externalCode` |
| DELETE | `/api/sms/admin/mappings/{id}` | 删除映射 |
| POST | `/api/sms/admin/mappings/batch` | `{"ids": [1, 2], "action": "enable"}`，动作支持 `enable/disable/delete`，最多 1000 条 |

重发后的旧码不可再启用或停用，仍允许删除。管理端列表与反查接口包含完整原始卡密，应仅供可信管理员使用；列表的 `count` 是本次返回条数。页面按每页 100 条加载，选中记录时导出选中项，否则由后端导出完整筛选结果。CSV 包含 UTF-8 BOM。

重发、启停、删除共用数据库行锁；同一旧码并发重发只有一次成功，其他请求返回已重发失败。批量操作按 ID 顺序加锁，跳过已重发记录的启停操作。重新导入同一原始卡密时优先返回当前未重发的最新兑换码。

导入要求手机号为 5～20 位数字，可带 `+`；URL 为不带账号密码、片段的 HTTP(S) 公网地址，端口限 80/443。导入时不访问供应商，出站时检查全部 DNS 地址均为公网并固定目标 IP，禁止跟随跳转。格式错误按条返回；发生数据库异常时整批新增回滚，返回 `ok: false`，不会保留未报告的部分新增。并发导入同一规范化资源由 PostgreSQL 事务锁串行处理。

客户站 Nginx 拒绝管理 API 路径；管理站仍需 Bearer 鉴权。客户站公开 API 按 IP 限频（10 次/秒，突发 20），超限为 HTTP 429。操作日志记录变更类型与记录 ID，不记录口令和查询 URL。
