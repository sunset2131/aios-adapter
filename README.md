# aios-adapter（`11-aios-adapter`）

纳管材料预审平台 GOC 分支 R3 第六阶段的 AIOS 适配服务：平台后端是唯一业务调用方，本服务是唯一持有现场 AIOS SDK 凭据与出站连接的组件。

- 规范来源：平台仓库 `../1-Regulatory_review` 的[设计计划第 4 节 · AIOS 适配契约](../1-Regulatory_review/docs/superpowers/specs/2026-12-14-goc-r3-design.md)与[第六阶段执行与验收方案](../1-Regulatory_review/docs/superpowers/plans/2026-12-14-goc-phase6.md)；对照参考客户端 system-management-capabilities `217b5be` 的 `backend/services/aios_client.py` 逐项修正（修正清单见平台方案第六节）。
- 基线：平台 `GOC@2733217` 为 R3 记录的历史基线；阶段前平台功能代码止于 `818e45f`，平台测试提交至 `7cab3dc`。本仓库独立提交，不包含平台代码，无生产凭据。
- 状态：契约测试先行、实现随后落库（本文对应 `f29cf67`、`8b732ed`、`b43d6f9`，后者新增 `tests/test_identifiers.py`，修正会话标识归一与嵌套事件核对）。主负责人已复跑当前证据（详见「测试」「镜像」节）：本机与 Linux 断网只读容器 24/24、镜像内容与平台类型兼容校验、21 个请求号七用途日志冒烟、额外合成测试（非正式单测）均通过。第六阶段已获独立二次复核（`b43d6f9`，无阻断，24/24 通过），主负责人已本地放行；首发标签 `aios-adapter:1.0.0` 已在 Linux 贴至同一已验证镜像（ID 见「测试」节隔离镜像验收，贴标未覆盖既有标签）。现场验收仍未进行，现场真实联调是上线条件；第七阶段开发自检（模拟栈）独立记录，模拟栈测试文件与生产镜像隔离，运行方式与已执行结果见文末「第七阶段开发自检（模拟栈）」节。首次运行测试失败的原因是当时 `app/` 尚未创建，实现补齐后通过。

## 边界

- 无数据库、无平台用户、无会话历史；一个实例一个工作进程（`uvicorn --workers 1`），票据缓存与并发上限均按本进程计算。
- 每次调用先建会话再 chat，严格一对一；会话不可跨用户、材料、检查项或重试复用。换票可共享，会话不可共享。
- 不启用上游工具：不发送 `permission_mode`（参考实现的 `yolo` 不照搬）；现场须验证助手无工具、无自动执行、无跨会话记忆。
- 响应只含最终文本：不透传上游正文、推理过程或会话 ID，不伪造 token 用量。
- 日志只记请求 ID、状态码、错误码三项，不打印用途、阶段、耗时；不含认证头、请求正文、原始 SSE 事件、完整上游响应、票据与材料。

## 配置

| 变量 | 必填 | 规则 |
| --- | --- | --- |
| `AIOS_HOST` | 是 | 仅 HTTPS 源地址：scheme 必须 `https`，禁止凭据、路径、查询串、片段、空白与非法端口。换环境更换整套配置并重建容器，清空内存票据 |
| `AIOS_CLIENT_KEY` | 是 | 64 位小写十六进制，部署以 `secrets.token_hex(32)` 生成；常量时间比对；不得与 SDK 密钥相同 |
| `AIOS_SDK_API_KEY` | 是 | 可见 ASCII（1–16384 字符），仅出现在换票请求的 `X-API-Key` |
| `AIOS_ASSISTANT_ID` | 是 | 非空、可见字符、无首尾空白；禁止自动选择助手 |
| `AIOS_EXTERNAL_USER_ID` | 是 | 非空、可见字符、无首尾空白；服务调用身份 |
| `AIOS_TOKEN_TTL_SECONDS` | 否 | 默认 3600，正整数 |
| `AIOS_TIMEOUT_SECONDS` | 否 | 默认 120，正整数 |
| `AIOS_MAX_CONCURRENCY` | 否 | 默认 1，正整数；与平台后端共用同一部署参数 |
| `AIOS_CA_FILE` | 否 | 私有 CA 文件（只读挂载）；不可读即不就绪 |

任一项缺省或非法：`/health/live` 仍 200，`/health/ready` 与业务调用 503 `CONFIG_NOT_READY`，探针零出站。

## HTTP 接口

平台固定访问 `http://aios-adapter:8000`；HTTP 仅限同机隔离容器网。所有响应带服务端生成的 `X-Request-ID`（不回显调用方传入值）与 `Cache-Control: no-store`。

- `GET /health/live`：仅查进程，零出站。
- `GET /health/ready`：仅查本地配置，零出站，不换票、不推理。
- `POST /v1/chat/completions`：
  - 头：单一 `Authorization: Bearer <AIOS_CLIENT_KEY>`（重复或错误 401 `INTERNAL_AUTH`，常量时间比对）；单值 `Content-Type: application/json`；单值 `X-AI-Purpose`，限 `classification`、`extract`、`scoring`、`asset_summary`、`milestone_summary`、`handover_prefill`、`probe`；单值正整数 `X-Timeout-Ms`（剩余毫秒）；带 `Content-Encoding`、查询串或重复头即 400。
  - 体：≤ 2 MiB（按已收字节计，超出 413）；严格 JSON（重复键、非对象顶层、坏转义、NaN/Infinity 均拒绝）；只接受 `model="aios"`、`stream=false`、非空 `messages`，消息限 `system/user/assistant` 的 `{"role","content"}` 纯文本；地址、SDK 参数、工具、会话 ID、用户 ID 等其余字段一律拒绝。无效入站零出站。
  - 序列化：前置固定指令声明材料仅为待审数据、禁止调用工具，消息按顺序以 JSON 数组封装为单条 `content`，逐条保留 `role` 与 `content`，边界由 JSON 转义承担。
  - 响应：单个非流式 `chat.completion`，`choices[0]` 为 `index=0`、`finish_reason="stop"`、嵌套 `message.role="assistant"` 与 `message.content`；无 `usage` 字段。

错误码（错误信封统一 `{"detail":{"code":"..."}}`）：

| 状态 | code | 场景 |
| --- | --- | --- |
| 400 | `INVALID_REQUEST` | 入站头/体非法（含重复头、非 `application/json`、`Content-Encoding`、查询串、多余字段、非 JSON） |
| 401 | `INTERNAL_AUTH` | Bearer 缺失、重复或常量时间比对失败 |
| 413 | `REQUEST_TOO_LARGE` | 请求体 > 2 MiB |
| 429 | `ADAPTER_BUSY` | 本进程在途调用已达 `AIOS_MAX_CONCURRENCY`，不排队立即拒绝 |
| 429 | `AIOS_RATE_LIMITED` | 上游限流 429 透传 |
| 502 | `AIOS_ACCESS_DENIED` | 换票或上游 401/403；chat 已发出后的 401 不重放 |
| 502 | `AIOS_UNAVAILABLE` | 换票或上游网络失败 / 5xx / DNS / 证书错误 / 拒连；不重试 |
| 502 | `AIOS_BAD_RESPONSE` | 建会话业务拒绝、会话 ID 全缺/矛盾或非法（类型不符、纯空白）、助手/会话冲突（含嵌套对象与列表）、上游 3xx 不跟随、非 SSE、非 identity 编码、事件损坏或超限、缺独立 done、`reason`≠`completed`、空文本、`expires_in` 非法 |
| 503 | `CONFIG_NOT_READY` | 配置缺项/非法、CA 不可读；探针零出站 |
| 504 | `BUDGET_EXHAUSTED` | 预算耗尽（含读体、等锁、SSE 全程） |
| 499 | `CLIENT_DISCONNECTED` | 客户端断开（响应不可达，日志同样仅记请求 ID、状态码、错误码） |
| 500 | `INTERNAL_ERROR` | 未知内部异常，细节不外泄，仅记请求 ID |

## 上游纪律（适配器 → 现场 AIOS）

每个上游 HTTP 请求新建 `httpx.AsyncClient`（换票、建会话、chat 互不共用连接池）：TLS 校验始终开启（`AIOS_CA_FILE` 可选私有 CA）、`trust_env=False`、`follow_redirects=False`、请求间与请求内均不传递 Cookie、仅接受 identity 编码、`Accept` 按步骤区分。不设客户端级超时，超时由预算的单调时钟统一控制。

1. 换票 `POST {AIOS_HOST}/api/sdk/exchange`：头 `X-API-Key`；体 `external_user_id`、`assistant_id`、`ttl_seconds` 全部取自配置，禁止取自请求。要求 HTTP 成功且 `success=true` 且 `data.sdk_token`。换票失败不重试。
2. 建会话 `POST /api/sdk/conversations`：头 `X-Sdk-Token`；体 `{"assistant": "<AIOS_ASSISTANT_ID>"}`。要求 HTTP 成功且无业务拒绝（带 ID 时 `success=false` 也不得发起 chat）；会话 ID 取 `data.id` 与 `data.session_id`：缺失、null、空串视为未提供，全缺即失败，有一个有效即可；非空值必须一致，类型非法、纯空白或矛盾即失败；顶层 `session_id` 仅在非空时核对，不作为会话 ID 来源。助手列表仅用于现场诊断。
3. chat `POST /api/sdk/chat`：头 `X-Sdk-Token`、`Accept: text/event-stream`；体仅 `session_id`、`content`，省略 `permission_mode`。

## 票据与并发

- 单飞换票：持锁换取，并发只产生一次换票出站；等待方共享当前换票的失败结果，不各自补发；持有方被取消时释放单飞，后续请求可重新换票。
- 票据对象身份：缓存以票据对象为单位；401 只作废对应对象。仅建会话首次 HTTP 401 且 chat 未发出时，作废所持对象、单飞重换、重试建会话一次，整次调用最多一次换票重试；再失败 502 `AIOS_ACCESS_DENIED`。迟到的旧 401 不得作废新票据，重试直接复用当前票据。
- chat 已发出后 401/超时/断流：不重放；chat 401 按对象身份作废缓存供后续调用重新换票，本次返回 502 `AIOS_ACCESS_DENIED`。
- 有效期：单调时钟从换票请求发出时刻计，提前 60 秒刷新；上限为上游有效 `expires_in` 与 `AIOS_TOKEN_TTL_SECONDS` 较小值；缺 `expires_in` 或剩余 ≤ 60 秒仅本次使用、不缓存；非正整数或类型不符判换票失败。
- 并发：达 `AIOS_MAX_CONCURRENCY` 立即 429 `ADAPTER_BUSY`，不做内部排队；换票单飞锁的等待计入预算。

## 预算与取消

- 截止时间 = 请求进入时刻 + min(`AIOS_TIMEOUT_SECONDS`, `X-Timeout-Ms`/1000)，单调时钟；覆盖读取请求体、等待换票单飞锁、上游调用与 SSE 读取全程。
- 预算耗尽返回 504 `BUDGET_EXHAUSTED`；`finally` 中终止在建上游请求、关闭流、释放并发名额与连接。
- 客户端断开：取消上游、关流、释放名额，返回 499（响应不可达，日志同样仅记请求 ID、状态码、错误码）。
- 无入队后用户取消、无 `cancelled` 状态、无自动重试；上游是否停止计费须现场验证，不承诺。

## SSE 纪律

- 有界读取：单事件 256 KiB、累计响应 4 MiB、换票/建会话 JSON 响应体 256 KiB；逐块计数，超限立即失败，禁止截断当成功。
- 解析覆盖分块 UTF-8（中文跨块）、`\r\n`、多行 data、心跳注释行；损坏事件、无冒号字段、未知字段判失败。
- 仅拼接 `message.stream` 中 `type=text` 的 `data.text`；`metadata` 事件不产出文本，只做一致性核对。
- 成功终点是完整 `done` 事件：以空行终结、`reason=completed`、输出非空；到达即返回并关闭流，不等对端关流。上游事件内的 `done` 类型只是内部标记，不算终点。
- 一致性核对：结构化字段核对递归覆盖嵌套对象与列表，不解析模型文本中的 JSON；`session_id` 出现（含 null）即必须与本次一致，缺失不判失败；`assistant_id` 缺失、null、空串允许，非空必须与配置一致（空值绑定有效性须现场验证后才可生产启用）。流中助手或会话冲突时，chat 已恰好发出一次，立即关流，不向下游交付任何文本。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

宿主机前提：Python ≥ 3.11，且已按 `requirements.txt` 安装匹配依赖（锁定版本，如 `httpx`、`fastapi`、`pydantic`）；与隔离镜像测试分开，容器内测试不依赖宿主机 Python 与依赖。

- `tests/support.py`：合成配置、模拟传输、调用计数与可控时钟注入。
- `tests/test_contract.py`：路由与 404/405、头与体字段、无效入站零出站、错误信封、请求 ID 与 `no-store`、日志脱敏。
- `tests/test_sdk.py`：换票与状态码映射、业务拒绝、单飞共享失败与恢复、迟到旧 401 防误清、建会话 401 一次重试、chat 401 后续重换、可控时钟验证提前刷新与过短 TTL、并发会话不共用。
- `tests/test_identifiers.py`：建会话标识归一（`data.id`/`data.session_id` 缺失、null、空串视为未提供，一个有效即可，非空一致，顶层 `session_id` 仅非空核对）与非法、纯空白、冲突全拒；流内嵌套对象/列表一致性与工具检查，模型文本中的 JSON 保持原文。新增时先对旧实现复现 13 个失败子场景，随 `b43d6f9` 修复后全部通过。
- `tests/test_sse.py`：中文跨块、心跳、metadata 空助手、拒绝矩阵、总超时 504、并发 429 与名额释放。
- `tests/test_limits.py`：请求体 2 MiB 边界、done 到达即返回、内部 done 后不完整流失败、上游仅接受 identity 编码。
- `tests/test_cancellation.py`：预算覆盖读体与等锁、断开 499 与关流、持有方取消可恢复、失败细节不外泄。
- 平台类型验证（已执行通过）：平台 `ChatCompletion.model_validate` 校验单独在平台测试环境执行；本仓库只提供合成样本生成脚本 `tests/check_platform.py`（把适配器对合成请求的原始响应经管道交给平台解释器校验）；适配镜像不安装 openai、不依赖平台代码。复现命令见平台方案第九节；`goc-platform-tests:local` 为平台测试镜像、非交付物。
- 隔离镜像验收（主负责人已复跑，适配器 `b43d6f9`）：`docker build --network none --platform linux/amd64 -t aios-adapter:phase6 .` 以全量离线 wheels + `python:3.12-slim-bookworm` 构建成功，测试镜像 ID `sha256:f1fbbb42b70312ab537c0f79a7fe8a21ccaecc0b4c192159d13b7a77950f031d`；镜像内容核对通过：代码字节与工作区一致，非 root UID 10001、应用代码镜像内已置只读（根文件系统只读仅由 `docker run --read-only` 参数提供，默认运行未设只读），不含 openai 与 `tests/mock`；`docker run --rm --network none --read-only -v "$PWD/tests:/tests:ro" aios-adapter:phase6 python -m unittest discover -s /tests` 24/24 通过。
- 额外合成测试（主负责人已实测，非正式单测、不计入上述 24 项）：SSE 解析覆盖 300 种 UTF-8 跨块/CR/LF/CRLF 组合；两轮 50 路并发换票（先共享 1 次失败的 exchange、后共享 1 次成功的，合计仅 2 次出站）；1000 组会话 ID 场景与模型 JSON 文本合成校验（标识按归一规则判定、模型文本中的 JSON 保持原文），全部通过。
- 实际容器断网回环 HTTP 冒烟（复跑通过）：live/ready 探针、七用途、401/400/模拟不可达 502、21 个不同请求号、非空日志脱敏。
- 旧镜像 `sha256:0b07025b0af18d427ede276e28bddf7d5c8e38359124a94844dbcdaf8b25bf54` 及其配套证据（此前 21 项单测、同镜像 wheels 离线依赖校验）不再作为当前证据。
- 完整命令与平台兼容校验复现命令：见平台方案第九节。

## 镜像

- 基础 `python:3.12-slim-bookworm`；`.dockerignore` 默认全排除，仅放行 `requirements.txt`、`app/*.py`、`wheels/*.whl`；镜像不含测试、mock、示例凭据与构建缓存（mock 属第七阶段、独立记录，模拟栈测试文件与生产镜像隔离）。
- `requirements.txt` 全量哈希锁定；`wheels/` 为本地离线缓存（git 忽略），仅当 `wheels/` 内存在 `.whl` 时 Dockerfile 才启用 `PIP_NO_INDEX=1` 离线安装，缓存缺项（依赖不齐）构建即失败。
- 非 root（`USER 10001:10001`）、`uvicorn --workers 1 --no-access-log --no-proxy-headers`、`HEALTHCHECK` 打本机 `/health/ready`。`Dockerfile` 的 `chmod -R a-w /srv/app` 仅把应用代码置为只读；根文件系统只读仅在 `docker run --read-only` 参数下生效，默认运行不设只读；实测均以 `--read-only` 运行（UID 10001）。本轮实测镜像标签 `aios-adapter:phase6`；首发标签 `aios-adapter:1.0.0` 已在 Linux 贴至同一已验证镜像（ID 见「测试」节），首发后禁止覆盖同名标签。

## 离线构建准备（开发）

本仓库独立于平台仓库，以下命令在适配器仓库根目录执行。现场构建机离线时，先在联网的 Linux amd64 构建机准备 wheels 与基础镜像：

```bash
docker pull python:3.12-slim-bookworm
docker run --rm -v "$PWD:/src" -w /src python:3.12-slim-bookworm python -m pip download --only-binary=:all: --require-hashes -r requirements.txt -d wheels
docker save python:3.12-slim-bookworm -o python-3.12-slim-bookworm.tar
```

把源码（含 `requirements.txt`）与 `wheels/`、基础镜像 tar 带到离线构建机后 `docker load -i python-3.12-slim-bookworm.tar`，再按「测试」节命令构建。`PIP_NO_INDEX=1` 仅在 `wheels/` 内存在 `.whl` 时由 Dockerfile 启用，缓存缺项会在构建时失败；依赖全部以 `--only-binary=:all:` 下载为 `.whl`，现场最终安装无需源码构建。

## 未决项与状态

- 现场待确认：真实字段名与成功标记、`expires_in` 语义、空 `assistant_id` 样例绑定有效性、权限模式最小可用值、助手无工具与无跨会话记忆、上游限流与计费停止行为、401 语义。按设计第 7 节核对后才能生产启用。
- 阈值均为拟定值，现场实测后调整：2 MiB / 256 KiB / 4 MiB、TTL 3600、超时 120、并发 1、提前刷新 60 秒。
- 已实测（主负责人复跑，详见「测试」节）：离线 Docker 构建与隔离镜像验收（容器内 24/24、镜像内容核对）、平台类型兼容校验、实际容器断网回环 HTTP 冒烟（21 个请求号七用途日志）、额外合成测试（非正式单测）。
- 未做：现场真实联调（最终上线条件）。
- 阶段 6 复核与本地放行、首发贴标已完成（见顶部「状态」）；现场验收仍未进行，本地与镜像实测通过不替代现场验收。

## 第七阶段开发自检（模拟栈）

本节只记录开发自检（本机模拟栈）的运行方式与结果，不构成第七阶段放行结论：真实接口联调待现场，独立复核另行记录。

- 前提（Linux amd64 本机）：Docker 和支持 `up --wait` 的 Compose 插件（实测 v5.6.0）；宿主 Python 3.12（脚本仅标准库，勿加 `-O` 运行，脚本要求断言开启）；`openssl` 命令行；已预装本地镜像 `aios-adapter:1.0.0`（脚本核对 `linux/amd64`，镜像 ID 经 `--expected-id` 时比对，`mock-aios`/`checks` 容器同样以该镜像为基，全程无需拉取任何镜像）。
- 无需真实密钥：三把 `TEST_*` 密钥每轮随机生成，TLS 证书由脚本用 OpenSSL 临时签发（1 天有效期，容器仅挂载单个证书文件，CA 私钥留在宿主临时目录）；compose 使用空 env-file，不读仓库 `.env`。
- 隔离：三个容器只接 internal 网络、不发布端口、根文件系统只读；项目名随机 `aios-check-<hex>`，证书置于临时目录。
- 运行（适配器仓库根）：

```bash
python3 tests/run_mock.py
```

- 参数可选：`--rounds` 仅接受 `1` 或 `2`（缺省 1 轮）；`--expected-id sha256:…` 与本地镜像 ID 比对（ID 由 `docker image inspect` 现场读取，脚本不硬编码）。未知参数、镜像 ID 不符、断言被关闭（如 `python -O`）均拒绝并以非零退出。
- 先行自检：每次执行先运行一次 `tests/mock_contract.py`（以生产镜像启动一次性断网只读容器，进程内 ASGI 直连 mock 应用，不建网络连接，不随轮次重复），核查 mock 自身信任边界：SDK 密钥冒用控制密钥或 API+控制密钥同发 `/control` 一律 403，错误 API 密钥换票 401、无效 SDK 票据建会话 401，票据 B 访问票据 A 的会话返回 400，A 仍可使用该会话（正确会话 chat 恰一次，`consumed == 1`，重复 chat 400），两次换票票据必不同；输出 `PASS isolated mock credential and session checks`。
- 正常输出：`RUN <用例>` 与 `Recreating adapter for <场景>` 过程行；每个场景一行 `PASS <场景> expected=(…) actual=(…) status=<三位响应码>`，括号内三元组顺序固定为 换票→建会话→chat，是该场景相对上一状态的增量（冷启动单次 1,1,1、票据有效时 0,1,1；并发单飞 1,N,N；建会话 401 重试 1,2,1；chat 401 不重放 0,1,1；业务拒绝 0,1,0；换票 503 1,0,0；DNS/证书/拒连 0,0,0），`status=` 为该场景末次请求的响应码；每个用例末行 `PASS <用例> matched request logs <业务条数> plus 2 probes`（2 条为该用例开头的 live/ready 健康探针）；每轮末尾依次 `PASS matched 71 unique request IDs including probes`、`PASS cleanup: containers networks volumes images`、`PASS temporary stack and certificates removed, production image unchanged <镜像ID>`，退出码 0。
- 实测（`e225eac` 和加固后的 `115cfc5` 各验证两轮，加固版在宿主设置 `COMPOSE_PROFILES=test` 后运行）：`python3 tests/run_mock.py --rounds 2 --expected-id sha256:f1fbbb42b70312ab537c0f79a7fe8a21ccaecc0b4c192159d13b7a77950f031d` 连跑两轮全部通过；每轮 57 条业务请求按 ID 一一对应——矩阵 48、mock 重启 2、并发限额 3、证书/DNS/拒连/恢复各 1，矩阵覆盖全部七种 `X-AI-Purpose`（classification、extract、scoring、asset_summary、milestone_summary、handover_prefill、probe）；另有健康探针 14 条（每用例开头 live/ready 各 1，7 用例合计），每轮共 71 个唯一日志 ID；每个 ID 在适配器日志恰好出现一次（`id=… status=… code=…`）且与断言的状态码/错误码一致；两轮临时资源均清理成功、镜像 ID 前后不变。
- `partial` 返回 502 `AIOS_BAD_RESPONSE`。HTTP 传输正常结束，但事件流缺少独立的 `done`。
- `broken` 返回 502 `AIOS_UNAVAILABLE`。模拟服务在 HTTP 分块传输结束前主动断开，`mock-aios` 日志应出现 `intentional test stream interruption`，`adapter` 日志不得出现 `Traceback`。两种场景都必须只发一次 chat，不交付部分文本。
- 固定镜像与临时资源：compose 固定 `image: aios-adapter:1.0.0`、`pull_policy: never`；每轮结束清理执行 `down --volumes --rmi local --remove-orphans --timeout 3`，并断言按项目标签无残留容器/网络/卷/镜像、镜像 ID 与运行前一致、临时目录已删除；失败打印 `FAIL cleanup or image check <项目名> <缺失项>` 并以非零退出。
- 故障排查：镜像缺失或平台不符——`docker image inspect --format '{{.Os}}/{{.Architecture}} {{.Id}}' aios-adapter:1.0.0`，确认 `linux/amd64`，否则先按「测试」节构建并贴标；缺 `docker compose` 插件或宿主 `openssl`/`python3`——补齐；`up --wait` 35 秒超时——查容器状态与日志（注意脱敏）；检查失败只报 `mock_checks.py` 行号，按行号看对应断言。
- 脱敏反馈只提供场景名、计数、状态码与失败行号。不要外发配置、密钥、票据或原始日志。
- 负例验证：曾以临时副本把 health 场景的上游期望从 0 故意改为 1，另在临时副本中移除 `tool` 场景。两次都以非零状态退出并完成清理。`115cfc5` 会核对场景名及出现次数、每组请求数和每个请求 ID 的唯一性。每个场景结束后再观察 150 毫秒，确认上游计数保持稳定。
- 边界：模拟栈文件（`tests/run_mock.py`、`tests/mock_checks.py`、`tests/mock_contract.py`、`compose.mock.yaml`、`mock_aios/`）不进交付镜像；24 项正式单测另计（「测试」节）；独立复核另行记录；真实接口联调未进行（现场联调是上线条件），mock 上游与真实 AIOS 的字段一致性待现场验证。

### 自动清理失败时

若出现 `FAIL cleanup or image check aios-check-…`，在适配器仓库根目录用 Bash 查询报错中的完整项目名。只检查这一轮测试。

```bash
project='替换为报错中的完整项目名'
label="label=com.docker.compose.project=$project"
docker container ls -aq --filter "$label"
docker network ls -q --filter "$label"
docker volume ls -q --filter "$label"
```

若三项均无输出，检查镜像 ID 是否与运行前一致。若确认存在本次测试的残留资源，在同一个 Bash 会话运行以下命令，再重复上面的三项检查。临时占位值只供 Compose 解析配置，清理无需找回原密钥和证书。

```bash
(
  set -eu
  [[ "$project" =~ ^aios-check-[0-9a-f]{12}$ ]] || exit 1
  tmp=$(mktemp -d)
  trap 'rm -f "$tmp/empty.env"; rmdir "$tmp"' EXIT
  : > "$tmp/empty.env"
  TEST_CLIENT=unused TEST_CONTROL=unused TEST_SDK=unused TEST_PKI="$tmp" \
    TEST_ORIGIN=https://mock-aios:8443 TEST_LIMIT=1 \
    docker compose -p "$project" --env-file "$tmp/empty.env" -f compose.mock.yaml \
    --profile test down --volumes --rmi local --remove-orphans
)
```
