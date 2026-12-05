# P3：Provider 适配器与 DreamActor 接入设计
日期：2026-12-04
状态：已于 2026-12-04 获批准，按 P3A→P3F 分批实施；P3A、P3B、P3C、P3D 已实现。P3C 六平台 CI 全绿；P3D 六平台 CI 全绿（Ubuntu/macOS 各 175 passed；Windows 各 173 passed、2 skipped）。P3E 的真实 TOS SDK、预算审批、CLI 与离线测试已提交，最终验收以最新 CI 为准。真实 API 与真实 TOS 仍未启用。

## 1. 本阶段目标

在不改变现有模板、单机 SQLite 调度器、FFmpeg 渲染和崩溃恢复原则的前提下：
1. 让 Workflow 能通过统一 Provider 契约调用 FakeProvider 或一个真实 Provider。
2. 首个真实 Provider 采用 BytePlus Vision AI DreamActor M2.0。
3. 通过 Asset 模块为供应商准备公网可读的短期素材 URL。
4. 对提交不确定、任务过期、结果 URL 过期、取消和费用进行可恢复处理。
5. CI 只使用 FakeProvider 与合成 HTTP 响应，不调用真实模型、不需要密钥、不产生费用。

本阶段不做第二个真实 Provider、不做自动跨供应商切换、不做通用模型市场、不做复杂插件系统，也不重写模板/渲染引擎。

## 2. 已确认基线与当前缺口

基线分支 feat/clean-slate-engine，P2 代码提交 d063fa6，P2 验收文档提交 a65d0b3。GitHub Actions Run #10 六平台全部成功，每个平台 81 passed；Run #11 文档提交的 CI 也全部成功。

当前实现不是可直接替换 Provider 的结构：
- model.py 只有 FakeProvider。
- Workflow.__init__ 使用 isinstance(FakeProvider) 拒绝所有真实 Provider。
- jobs.mock 有 CHECK(mock=1)，数据库明确只允许模拟任务。
- Workflow 的 _local 直接调用 fixture 生成 mock.mp4。
- enqueue 接收单张人物图；trio_clone 把同一张照片复制成三栏。
- Template 的 approved_model 是可选项，若提供则目前绑定 BytePlus DreamActor 固定接口版本与区域。
- Asset 已做本地构图和媒体预检，但没有远程上传。
- download.py 已提供 HTTPS、精确主机 allowlist、拒绝重定向、流式大小/时间受限下载；真实 CDN 主机尚未确认。

因此，不能只新增一个 BytePlus submit/poll 函数。必须先调整工作流的 mock 边界、数据库约束和真实结果下载路径。

## 3. Provider 选择

首选：BytePlus Vision AI DreamActor M2.0。
- 这是项目原先已选定的动作迁移模型。
- 官方接口提供同步转异步提交与查询。
- 支持一张图中包含多个角色；有官方 Multi-character Driving 能力说明。
- 官方标价 0.05 USD/输出秒，1 并发。
- 需使用 Vision AI AK/SK 签名，不使用 ModelArk 的 Seedance API Key/接口；两套服务不能混用。

备选：Replicate 的 bytedance/dreamactor-m2.0，仅作为人工切换渠道。它仍是同一模型，不是另一种算法。提交结果不明时禁止自动 failover。

## 4. 最小 Provider 契约

不建注册中心、插件总线或任意能力 DSL。保留一个简单 Python Protocol/少量 dataclass，Provider 只负责远端模型交互，不拥有任务状态机、模板、预算或文件生命周期。

请求输入：
- model_id、api_version、region：从已冻结模板快照读取。
- image_asset：Asset 层已准备好的单张人物合成图，含本地 SHA-256、MIME、大小、尺寸及供应商可读 URI。
- dance_asset：模板舞蹈视频，含 SHA-256、MIME、大小、时长及供应商可读 URI。
- options：只允许该模型公开支持的参数；首版只有 cut_result_first_second_switch。不得透传 seed、prompt、duration_ms 等 CapCut 私有字段。

Provider 方法：
- validate(request) -> 本地校验结果；不得发网络请求。
- submit(request) -> Accepted(remote_id, provider_request_id) / Rejected(code, message, retryable) / Unknown(reason)。
- poll(remote_id) -> Pending(raw_status, retry_after) / Ready(result_uri, expires_at, metadata) / Failed(code, message) / Cancelled / Unavailable / Unknown(raw_status)。
- cancel(remote_id) -> Cancelled / Pending / Rejected / Unsupported；首版 BytePlus 的取消能力先标记为未验证，不能假定可取消。
- capabilities 为静态、明确、有限的声明：支持的输入格式/限制、模型参数、是否支持取消、任务/结果保留期、标价和并发限制。未知值保持 unknown，不填猜测值。

异常语义必须严格：
- Accepted：已拿到远端 task_id，先持久化再进入 polling。
- Rejected：有明确响应证明提交未被接受，才可按错误策略重试。
- Unknown：请求可能已到达供应商，但客户端未能确认结果；进入 submission_unknown，保留预算，不自动再次提交。
- 查询是只读操作，网络错误可退避重试；未知状态不等于失败。
- Ready 只表示得到临时视频 URL，不代表本地下载和媒体校验已完成。
- Failed、Cancelled、Unavailable、Unknown 不能混为一类。

FakeProvider 必须实现同一契约，继续作为默认测试 Provider；真实 Provider 由显式配置启用。

## 5. 工作流与 SQLite 改造

### 5.1 状态主线

queued → preparing → submitting → polling → downloading → rendering → succeeded。

异常分支：
- 明确提交拒绝：failed 或按明确可重试错误建立新 attempt。
- 提交结果不明：submission_unknown；不自动重新提交、不释放预算、不自动切换渠道。
- 远端明确失败：failed；新生成是新 attempt，需预算授权。
- 远端 expired/not_found：result_unavailable；保留历史 task_id 与费用预留，等待人工决策。
- 取消：先设置 cancel_requested。只有供应商确认远端终态才标 cancelled 并释放远端在途预算；若不能取消，继续查询并优先下载已付费结果。不能把本地取消视为远端已取消。
- 下载失败：保留已知远端任务和临时结果 URL（受保护），只重试本地下载，不再次生成。
- 渲染失败：只允许本地重试，不重新调用模型。

轮询建议初始间隔 10–15 秒，逐步退避到 60 秒；这是结合官方 RTF≈18 的本地初始策略，不是供应商承诺。并发先限制为 1，与官方列出的并发能力一致。

### 5.2 数据库迁移

jobs.mock 需从 CHECK(mock=1) 改为可区分真实/模拟任务的布尔字段；SQLite 需通过受控表重建迁移，不能直接假定 ALTER 能删除旧 CHECK。迁移要保留现有 jobs、attempts、artifacts 和外键关系，并有旧库备份/迁移测试。

attempts 已有 provider、model、account_scope、remote_id、state、next_poll_at、reserved_units。P3 最少补充：
- provider_status、provider_request_id、error_code/error_category；
- 结果 URL 与 expires_at（URL 视为临时 bearer 凭证；只在本地受保护存储，日志/CLI/UI 一律脱敏，下载成功后清除）；
- 预估成本、币种和成本状态；使用整数微美元或精确十进制，不用浮点金额。API 未返回真实账单时 actual_cost 保持 NULL/unknown，不能把估算写成实际费用。

不增加独立数据库或任务队列。仍由 Workflow 作为唯一状态写入者。

### 5.3 提交不确定的恢复

BytePlus DreamActor 文档没有公开 idempotency key，也没有按本地 job_id 查询提交的接口。进程可能在远端已接受、但本地 task_id 尚未持久化时退出。此时只能进入 submission_unknown，不能声称 exactly-once，也不能自动重发。只有供应商提供明确证据证明未受理，或用户接受重复费用风险并明确批准新 attempt，才能重新生成。

## 6. Asset：供应商可读素材

BytePlus 要求 video_url 可从公网读取；图片可以 image_urls 或 base64。首版统一用 Asset 层准备 URL，避免模型层自己上传文件。

建议 TOS 私有 Bucket：
1. 模板舞蹈视频按 SHA-256 上传并缓存远端对象。
2. 每个任务的人物合成图单独上传；任务结束按策略清理。
3. 为两个对象生成只读 GET 预签名 URL。URL 不写模板 JSON、不打印日志、不发送给前端。
4. TTL 要覆盖供应商读取输入的排队时间；TOS 支持 1 分钟至 7 天。建议首轮按供应商最长任务窗口设计并在账户/区域验证后冻结，不能默认用永久公开读。
5. 预签名 URL 失效后不自动重新创建一个不同输入的任务；原任务仍使用原始远端 task_id。

供应商返回视频 URL 后，调用现有 download_to_file：
- 只接受 HTTPS；
- 使用实际验证过的精确 CDN host allowlist；
- 拒绝重定向、限制字节数和超时；
- 下载到 raw 临时文件，验证完整后原子发布并计算 SHA-256；
- URL 有效约 1 小时，必须在 Ready 后尽快下载；
- 下载失败只重试下载，不重新付费生成。

TOS 的确切区域、端点、SDK、签名 URL 的供应商可读性和实际 CDN host，均需账户验证后确定。P3C 的 FakeTOS 使用本地文件、SQLite 元数据和 HMAC 签名模拟对象存储，不代表真实 TOS 签名或公网可读性；本地测试默认 URL TTL 为 3600 秒，不作为生产配置结论。

## 7. 多人模板验证

当前 trio_clone 是同一张人物照片复制成三栏，不是三张不同人物照片。该输入会被构造成一张图片，符合 DreamActor 一张图输入的接口形态。

官方资料确认模型能驱动单张图里的多个角色；官方资料对驱动视频人数给出两种建议。因此首轮对照：
A. trio_clone 合成图 + 单人舞蹈参考视频。
B. trio_clone 合成图 + 三人舞蹈参考视频（素材需有合法授权）。

记录三人是否始终为三人、是否合并/串位、动作同步、人物外貌与服装稳定、手脚完整、遮挡/穿模、首秒过渡及音乐相位。模型是否能让三个复制人物自然同步，必须看真实输出，不能由官方 Multi-character 宣传直接推定。

另外，当前 reference_image 输出 720×1280；官方图片分辨率文字范围与竖屏比例之间有待核实。真实调用前先确认或调整到服务明确接受的输入规格，不把模拟构图测试当成 API 兼容证明。

## 8. 费用与人工授权

官方标价 0.05 USD/输出秒，列出 1 并发。实际账单舍入、失败任务计费、取消后是否计费、账号优惠和税费均未知。

首轮计划（不代表已授权执行）：
- 单人 5 秒 1 次；
- 单人 10 秒 1 次；
- 三人合成图 + 单人参考视频 5 秒 1 次；
- 三人合成图 + 三人参考视频 5 秒 1 次；
- 对效果较好的多人路线重复 5 秒 1 次；
- 对 5 秒样本比较 cut_result_first_second_switch 开/关，再 5 秒 1 次。

若输出秒数与输入时长相同，计划约 35 输出秒，按标价估算约 1.75 USD。输出时长和计费舍入未验证，所以这不是保证的总费用上限。真实提交前必须由用户核对账号报价并批准每次测试的费用上限；没有密钥或未设置明确付费开关时，程序必须拒绝真实提交。

## 9. 测试要求

离线 CI：
- FakeProvider 通过统一契约测试。
- BytePlus submit/get-result 的请求体、Action/Version、字段映射和状态解析使用合成响应测试，不发网络。
- 覆盖 code!=10000 时忽略 data、done 缺 video_url、resp_data JSON 损坏、expired/not_found/canceled、未知 status、限流、服务端错误。
- 覆盖 submit timeout、响应后进程退出、task_id 已持久化后进程退出；任何未知提交都不能触发第二次 submit。
- 覆盖查询退避、结果 URL 到期、下载失败本地重试、下载成功后 URL 清除、host allowlist、重定向、大小/超时。
- 覆盖取消请求与远端状态竞争、预算保留/释放、DB schema migration 和旧数据保留。
- 覆盖 TOS 预签名 URL 过期和临时对象清理；CI 使用 fake TOS，不访问真实存储。
- 继续 Ubuntu/Windows/macOS × Python 3.12/3.13 六平台。

真实模型质量验收（独立于 CI）：
- 用用户授权素材执行上述首轮样本；
- ffprobe 检查编码、尺寸、帧率、时长、音视频流；
- 人工逐段检查身份保持、动作复刻、人物数量、同步、肢体完整性和首秒偏移；
- 记录每条尝试成本、耗时、失败原因及合格与否。合格成片成本按全部尝试费用/合格数量计算。

## 10. 实施批次

P3A：先实现 Provider 类型、FakeProvider 契约测试和状态映射；不联网。
P3B：SQLite schema migration、Workflow 去除 FakeProvider 硬编码；仍只用 FakeProvider。
P3C：TOS Asset 上传、预签名 URL、临时对象生命周期和安全下载集成；用 FakeTOS/合成 HTTP 响应测试。已实现：AssetStore Protocol、按 SHA-256 缓存舞蹈视频、按任务隔离人物合成图、终态清理与 orphan reconcile、HTTPS allowlist 下载和过期结果 URL 同任务刷新。未接真实 TOS。
P3D：已实现 BytePlus DreamActor 适配器、官方 Vision AI SDK（byteplus-sdk 1.0.63）、专用环境变量凭据加载、请求/响应映射、状态与错误码分类；CI 使用合成响应，不发送真实 API。图片竖屏分辨率的精确解释、返回视频 URL 的实际协议/域名仍待账户验证。
P3E：实现真实 TOS AssetStore（私有 Bucket、PUT/HEAD/DELETE/LIST、短期 GET 预签名 URL）和显式 paid mode/每任务预算审批；默认关闭。成本审批是本地估算门槛，不冒充供应商硬性费用上限。通过账户/地区/URL 规格检查后再进行用户批准的最小真实测试。
P3F：单人与 trio_clone 质量对照，完成报告后再决定是否接 Replicate 作为第二渠道。

每个批次先复核文档与代码，再实现、测试、独立检查；本阶段不合并 main。

## 11. 验收与明确不做

P3 离线验收完成的条件：
- FakeProvider 与真实 Provider 使用同一契约；
- 旧 SQLite 数据可安全迁移；
- 不确定提交绝不自动重发；
- 远端已成功任务能及时下载并通过 FFmpeg 校验；
- CI 六平台全绿，且没有真实模型请求；
- 密钥、人物素材和签名 URL 不进入 Git、日志或前端。

真实模型验收完成的条件另计：单人质量通过、trio_clone 多人同步质量通过、费用与输出规格有真实证据。不能用离线 CI 通过代替模型质量通过。

本方案已获用户批准。P3A、P3B、P3C、P3D 已实现并通过六平台 CI。没有调用付费 API、没有连接真实 TOS、没有上传用户素材、没有合并 main。P3E 已实现真实 TOS 适配与默认关闭的付费闸门，详见 docs/implementation/2026-12-04-p3e-paid-mode.md；P3F 的真实模型质量验收必须等用户申请并配置 API 权限后进行。
