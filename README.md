# 10666 手机接码

独立的手机接码与兑换码管理系统。管理员导入 `手机号----查询URL` 后生成 `SM-XXXXX-XXXXX` 兑换码，客户凭码获取手机号并查询短信。查询 URL 由后端解密并请求，正常客户响应只包含手机号、短信正文与验证码。

## 功能

- 客户站：兑换码校验、手机号展示、串行查询短信（上一次结束后等待 4 秒）、每轮最多监听 120 秒、短信去重、验证码复制、中英文切换。
- 管理站：默认进入号码统计，查看累计接码分布、成功率排行、低接码号码和分页明细；卡密管理保留批量导入、反查、启停、重发、删除和双码 CSV 导出。
- 后端：FastAPI、PostgreSQL、Fernet 加密号码资源，接码供应商通过 `curl_cffi` 请求；支持纯文本供应商及 sms8 JSON 接口。

## 目录

```text
backend/       接码 API、轮次统计、配置、加密、数据库模型、供应商查询
web/           客户站（Vue 3 + Element Plus）
admin/         独立管理站（Vue 3 + Element Plus）
deploy/        Docker Compose 与配置模板
docs/sms-api.md 接码接口说明
```

## 本地开发

后端：

```bash
cd backend
cp .env.example .env
# 填写 PostgreSQL 连接、固定的强随机加密密钥，以及至少 16 位的管理口令。
uv run askwhy-center
```

客户站：

```bash
cd web
npm install
npm run dev
```

默认地址为 `http://127.0.0.1:5177/sms`，根路径和未知页面路径均跳转接码页。

管理站：

```bash
cd admin
npm install
npm run dev
```

默认地址为 `http://127.0.0.1:5178/wangguodong`。入口路径可用 `VITE_ADMIN_PATH` 修改；登录口令是后端的 `ASKWHY_ADMIN_TOKEN`。

也可以运行 `./dev.sh` 自动启动本地 PostgreSQL、后端和两个前端；该脚本的客户站、管理站端口分别为 5173、5174。`./dev.sh stop` 停止应用进程，`./dev.sh logs` 查看后端日志。

## 配置与兼容性

保留 Python 包名 `askwhy_recharge`、启动命令 `askwhy-center`、`ASKWHY_` 环境变量前缀和既有镜像名称，方便现有部署更新。当前业务接口均使用 `/api/sms/*`，管理登录为 `POST /api/sms/admin/session`，健康检查为 `GET /api/sms/health`。

配置见 `backend/.env.example` 与 `deploy/.env.example`。代理、超时和重试配置作用于接码供应商请求；供应商地址来自导入卡密中的查询 URL。

已有接码数据继续使用 `sms_card_mappings` 表，必须保留原来的 `ASKWHY_SECRET_KEY`。启动时自动创建缺少的 `sms_receive_rounds`（监听轮次）和 `sms_receipts`（去重观测）两张统计表，不修改既有卡密表、不清空历史数据。已有数据库中的其他历史表不会自动删除。

## 号码统计

登录后台后默认显示“号码统计”，包括醒目的接码分布、成功率前五名、需要关注的号码和完整号码明细。可以按手机号搜索、筛选接到过码/已查询未接到码/接码偏低/尚未使用/有上游异常，并跳转管理对应卡密。页面每 30 秒刷新一次，默认至少 3 个有效轮次才参与排名，可切换为 1、5 或 10 轮。

- 按手机号跨兑换码累计，重发、停用和删除卡密不清除已产生的统计；无样本显示“—”，不会冒充 0% 成功率。
- 停用、重发或删除卡密会在同一事务中取消尚未到期的监听，避免把管理操作算作号码失败；已经结束的轮次不被改写。
- 一次“获取验证码”监听算一轮，轮内多次轮询只计一轮。成功率为接到新验证码的轮次 / 有效轮次；有效轮次包括成功、只收到普通短信、到期仍未收到新码。上游异常、主动停止和监听中单列，不进入分母。
- 同一号码的相同短信内容按 HMAC 指纹去重。重复查询不增加接码记录，也不把旧短信再次算成功；相同轮次的成功请求重试允许幂等重放。
- 客户端只提交轮次 UUID 和停止原因，成功由后端解析供应商响应决定；轮次按兑换码绑定，取消、超时与并发回包通过短事务处理，网络等待期间不持有数据库锁。
- 统计表不保存短信正文、验证码或供应商 URL，只保存号码、指纹、结果和时间。旧版未传轮次标识的查询只累计观测，不计算轮次成功率。

统计从功能启用后的实际查询开始累计，过去没有记录的接码无法补算。供应商没有消息 ID，首次观测不等于短信刚刚到达，内容完全相同的新短信也无法区分。浏览器异常退出且停止通知未送达时，有正常查询结果的轮次到期按未收到新码结算；从未获得查询结果的中断轮次不进入成功率。

## 构建与部署

```bash
(cd web && npm run build)
(cd admin && npm run build)
```

在 `deploy/` 下准备 `.env` 后使用 `docker compose pull && docker compose up -d`。后端、客户站与管理站分别部署，沿用外部 Docker 网络 `1panel-network`。本地镜像构建和推送脚本为 `scripts/build-and-push.sh`。

生产环境请配置 HTTPS、实际 CORS origin，并限制管理站访问范围。客户站 Nginx 拒绝 `/api/sms/admin/*`，管理 API 通过独立管理站调用并进行口令鉴权。客户站 API 按 IP 限制为每秒 10 个请求、突发 20 个请求，超限返回 HTTP 429。

限频使用连接到客户站 Nginx 的客户端 IP；前置 1Panel 等反向代理时，应在可信代理配置中设置真实 IP，避免把所有访客计入代理的同一个 IP。仅信任明确的前置代理地址。

导入手机号应为 5～20 位数字，可带 `+`；查询地址只接受 HTTP(S) 公网地址及 80/443 端口，不接受账号密码、URL 片段或内网字面地址。每次出站都检查 DNS 结果并固定连接到已验证的公网 IP，禁止跳转；指定代理也使用固定目标 IP 的隧道连接。由于目标需要经过本机 DNS 校验，仅能在代理侧解析的域名不支持。

导入会规范化资源格式并兼容查找旧格式记录；可直接粘贴带 `https\://`、行尾反斜杠和首尾特殊空白的卡密，清洗后再进行安全校验、加密及去重。格式错误逐条返回；数据库失败时整批新增回滚，不会出现前半批已保存却没有返回结果。PostgreSQL 事务锁防止同一资源被并发导入成多个兑换码。管理操作记录脱敏日志中的操作类型、记录 ID 和数量，不记录供应商 URL 或口令。

## 验证

```bash
(cd web && npm run build)
(cd admin && npm run build)
(cd web && npm test)
(cd admin && npm test)
uv run --no-project --with-editable ./backend --with httpx python -m unittest discover -s backend/tests -v
# 已安装 initdb、pg_ctl 时，增加真实 PostgreSQL 并发回归：
SMS_RUN_POSTGRES_TESTS=1 uv run --no-project --with-editable ./backend --with httpx python -m unittest discover -s backend/tests -v
```

后端普通回归使用隔离的内存数据库与模拟供应商；可选并发回归自动创建、关闭并清理临时 PostgreSQL，仅通过临时 Unix socket 连接，不访问业务数据库。测试以 editable 方式加载当前源码，避免复用旧版本包缓存。前端测试覆盖请求串行、切卡、取消、过期响应和校验竞态。

供应商协议要求成功的纯文本响应：HTTP 错误、HTML/JSON、过期或鉴权错误、无法识别的正文均作为查询失败；已知“暂无短信”文案作为等待。验证码优先匹配明确标签（4～8 位数字或含数字的字母数字），也接受整段 4～8 位纯数字；带短信签名或时间戳的普通短信可显示而不猜测数字。多个上游请求尝试共享最多 25 秒的预算，低于浏览器 30 秒超时。

切卡、停止、超时或离开页面会取消查询并丢弃旧轮次的响应。重发、单条启停/删除和批量操作共用 PostgreSQL 行锁，批量锁按 ID 排序。接码查询在出站期间释放数据库事务，返回前重新确认兑换码仍有效。

供应商未提供消息 ID 或接收时间，页面展示当前最新短信；已被系统观测过的内容标记为历史短信并继续等待新内容。接口说明见 [docs/sms-api.md](docs/sms-api.md)。
